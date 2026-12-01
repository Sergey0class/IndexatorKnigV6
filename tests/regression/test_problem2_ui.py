# -*- coding: utf-8 -*-
"""Problem 2 (кривой UI, первый живой прогон 2026-11-10): регресс-тесты.

П.2 — URL туннеля заполняется на вкладке «Книги и скачивание»:
       /api/secrets не трогает его, URL живёт в config.yaml →
       /api/state.gateway_base_url (контракт для нового поля).
П.3 — квадратики проверки: старые карточки v2.1 (CRNN-ридер) кладут
       bbox ПИКСЕЛЯМИ — /api/page обязан нормализовать их по размеру
       страницы, иначе рамки «выделяют непонятно что».
П.6 — поиск одним полем: /api/search обязан работать с телом из одного
       только q (старые поля f/i/o/... больше не присылает фронт).
"""
from __future__ import annotations

import io
import json
from pathlib import Path

import pytest


@pytest.fixture()
def app_client(tmp_path, monkeypatch):
    """Полное приложение на tmp-данных (как test_stage1_fixes)."""
    import app.config as cfgmod

    monkeypatch.setattr(cfgmod, "CONFIG_PATH", tmp_path / "config.yaml")
    monkeypatch.setattr(cfgmod, "SECRETS_PATH", tmp_path / "secrets.yaml")
    monkeypatch.setenv("FS_BOOKS_DATA", str(tmp_path / "data"))
    import app.main as main_mod
    monkeypatch.setattr(main_mod, "DB", None)
    from fastapi.testclient import TestClient
    with TestClient(main_mod.app) as tc:
        yield tc, main_mod


def _mk_book_with_page(main_mod, page_size=(1000, 2000)) -> tuple[int, Path]:
    """Книга с одной страницей pages/0001.jpg заданного размера."""
    from PIL import Image

    books = main_mod.DB.books_dir
    folder = books / "Test (1880)"
    (folder / "pages").mkdir(parents=True, exist_ok=True)
    (folder / "index").mkdir(parents=True, exist_ok=True)
    (folder / "manifest.json").write_text(json.dumps({
        "name": "Test", "year": "1880", "doc_type": "исповедка",
        "link": "", "wc": "", "cc": "", "arks": [],
        "images": {"1": {"file": "images/0001.jpg", "sha256": "",
                         "size": 1, "status": "ok"}},
    }, ensure_ascii=False), encoding="utf-8")
    img = Image.new("RGB", page_size, (250, 250, 250))
    img.save(folder / "pages" / "0001.jpg", "JPEG", quality=85)
    main_mod.DB.sync_from_disk()
    bid = main_mod.DB.query(
        "SELECT id FROM books WHERE folder='Test (1880)'")[0]["id"]
    return bid, folder


def _card_pixel_bbox() -> dict:
    """Карточка v2.1 старого CRNN-ридера: bbox в ПИКСЕЛЯХ (1000×2000)."""
    return {
        "page_id": "1", "book": "Test (1880)", "ok": True, "error": "",
        "ts": "2026-11-10T20:00:00", "model": "crnn",
        "duration_s": 5.0, "schema_version": "2.1",
        "data": {
            "transcription": "деревня Нижняя Никиткина",
            "raw_lines": [
                {"n": 1, "text": "деревня Нижняя Никиткина", "conf": 0.9,
                 "bbox": [100, 200, 800, 900], "flag": False,
                 "flag_reasons": []},
                {"n": 2, "text": "строка без bbox", "conf": 0.9,
                 "flag": False, "flag_reasons": []},
            ],
            "records": [], "persons": [], "settlements": [], "years": [],
        },
    }


def _card_norm_bbox() -> dict:
    """Карточка v3 (Surya): bbox_norm в долях — эталон."""
    card = _card_pixel_bbox()
    card["schema_version"] = "3"
    card["model"] = "hybrid-3"
    ln = card["data"]["raw_lines"][0]
    ln.pop("bbox")
    ln["bbox_norm"] = [0.1, 0.1, 0.8, 0.45]
    return card


# ════════════════════════════════════════════════════════ п.3: bbox ═══

def test_api_page_normalizes_pixel_bbox(app_client):
    """Пиксельный bbox v2.1 → /api/page отдаёт доли [0..1]."""
    tc, main_mod = app_client
    bid, _ = _mk_book_with_page(main_mod, page_size=(1000, 2000))
    main_mod.DB.upsert_card(bid, "1", _card_pixel_bbox())

    r = tc.get(f"/api/page/{bid}/1")
    assert r.status_code == 200, r.text
    lines = r.json()["lines"]
    assert lines[0]["bbox"] == [0.1, 0.1, 0.8, 0.45]
    # строка без bbox не сломалась и не получила рамку
    assert lines[1].get("bbox") is None


def test_api_page_keeps_normalized_bbox(app_client):
    """Нормализованный bbox (карточки v3) не искажается."""
    tc, main_mod = app_client
    bid, _ = _mk_book_with_page(main_mod, page_size=(1000, 2000))
    main_mod.DB.upsert_card(bid, "1", _card_norm_bbox())

    r = tc.get(f"/api/page/{bid}/1")
    assert r.status_code == 200, r.text
    lines = r.json()["lines"]
    assert lines[0]["bbox"] == [0.1, 0.1, 0.8, 0.45]


def test_api_page_pixel_bbox_unreadable_image(app_client):
    """Страница-файл битый: /api/page не падает (рамки остаются как есть)."""
    tc, main_mod = app_client
    bid, folder = _mk_book_with_page(main_mod, page_size=(1000, 2000))
    (folder / "pages" / "0001.jpg").write_bytes(b"not an image")
    main_mod.DB.upsert_card(bid, "1", _card_pixel_bbox())

    r = tc.get(f"/api/page/{bid}/1")
    assert r.status_code == 200, r.text
    lines = r.json()["lines"]
    # пиксели остались — но ответ 200, UI их просто не нарисует
    assert lines[0]["bbox"] == [100, 200, 800, 900]


# ════════════════════════════════════════ п.6: поиск одним полем ═══

def test_api_search_with_q_only(app_client):
    """/api/search с телом {q: "..."} — без старых полей f/i/o/... (п.6)."""
    tc, main_mod = app_client
    bid, _ = _mk_book_with_page(main_mod, page_size=(500, 800))
    main_mod.DB.upsert_card(bid, "1", _card_norm_bbox())

    r = tc.post("/api/search", json={"q": "никиткина"})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["total"] >= 1
    row = body["rows"][0]
    assert row["page_id"] == "1"


def test_api_search_q_matches_year_and_text(app_client):
    """Единое поле находит и год, и текст транскрипции (п.6)."""
    tc, main_mod = app_client
    bid, _ = _mk_book_with_page(main_mod, page_size=(500, 800))
    card = _card_norm_bbox()
    card["data"]["years"] = [1880]
    card["data"]["transcription"] = "Савельев Пётр\nисповѣдь 1880 года"
    card["data"]["raw_lines"][0]["text"] = "Савельев Пётр"
    main_mod.DB.upsert_card(bid, "1", card)

    for q in ("1880", "савельев", "исповѣд"):
        r = tc.post("/api/search", json={"q": q, "fuzzy": 0})
        assert r.status_code == 200, r.text
        assert r.json()["total"] >= 1, f"q={q!r} ничего не нашёл"


# ═══════════════════════════ п.2: URL туннеля в одном месте ═══

def test_state_exposes_gateway_url_and_secrets_save_keeps_it(app_client):
    """Сохранение секретов НЕ трогает URL туннеля; /api/state отдаёт его
    (поле на вкладке «Книги» читает/пишет через config)."""
    tc, main_mod = app_client
    # URL прописывается через config (как делает кнопка «Сохранить»)
    r = tc.post("/api/config/patch",
                json={"updates": {"ai.base_url":
                                  "https://abc-def.trycloudflare.com"}})
    assert r.status_code == 200, r.text

    # сохранение куки/токена/ключа не затирает URL
    r = tc.post("/api/secrets", json={"fs_cookie": "p0-xyz",
                                      "fs_token": "", "gateway_api_key": ""})
    assert r.status_code == 200, r.text

    r = tc.get("/api/state")
    assert r.status_code == 200, r.text
    st = r.json()
    assert st["gateway_base_url"] == "https://abc-def.trycloudflare.com"
    assert st["auth"]["cookie_set"] is True