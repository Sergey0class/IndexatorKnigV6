# -*- coding: utf-8 -*-
"""v6.2.0 (аудит 2026-11-15): ручное добавление книги через сайт (п.7 ТЗ).

Третий способ добавления: форма на сайте (multipart: имя/год/тип +
файлы образов) → папка книги + manifest → АВТОнарезка → доступность
для индексации → поиск. Первый (ссылка) и второй (вручную в папку)
остаются.
"""
from __future__ import annotations

import json
import time
from pathlib import Path

import pytest
from PIL import Image


@pytest.fixture()
def app_client(tmp_path, monkeypatch):
    import app.config as cfgmod

    monkeypatch.setattr(cfgmod, "CONFIG_PATH", tmp_path / "config.yaml")
    monkeypatch.setattr(cfgmod, "SECRETS_PATH", tmp_path / "secrets.yaml")
    monkeypatch.setenv("FS_BOOKS_DATA", str(tmp_path / "data"))
    import app.main as main_mod
    monkeypatch.setattr(main_mod, "DB", None)
    # изоляция v620: у прошлого теста могут остаться живые daemon-потоки
    # (автонарезка), зарегистрированные в глобальном JOBS — реестр задач
    # обнуляем, чтобы занятость чужой книги не блокировала новый тест
    monkeypatch.setattr(main_mod, "JOBS", main_mod.Jobs())
    from fastapi.testclient import TestClient
    with TestClient(main_mod.app) as tc:
        yield tc, main_mod


def _jpeg_bytes(w=1200, h=900) -> bytes:
    from io import BytesIO

    buf = BytesIO()
    Image.new("RGB", (w, h), (240, 240, 240)).save(buf, "JPEG", quality=85)
    return buf.getvalue()


def _wait_job(tc, bid: int, timeout: float = 30.0):
    t0 = time.time()
    while time.time() - t0 < timeout:
        st = tc.get("/api/state").json()
        b = next((x for x in st["books"] if x["id"] == bid), None)
        if b and not b.get("job"):
            return b
        time.sleep(0.1)
    return None


def test_upload_book_via_site(app_client):
    """Добавление через сайт: файлы → папка → автонарезка → в списке."""
    tc, main_mod = app_client

    files = [("files", ("scan-01.jpg", _jpeg_bytes(1200, 900), "image/jpeg")),
             ("files", ("scan-02.jpg", _jpeg_bytes(1200, 900), "image/jpeg"))]
    r = tc.post("/api/books/upload", data={
        "name": "Исповедки Верхний Лог", "year": "1880",
        "doc_type": "исповедка",
    }, files=files)
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["ok"] is True
    folder = body["folder"]
    assert "1880" in folder

    bd = main_mod.DB.books_dir / folder
    assert (bd / "manifest.json").exists()
    assert sorted(p.name for p in (bd / "images").glob("*")) == \
        ["0001.jpg", "0002.jpg"], "файлы не легли в images/"

    # книга сразу в списке (автонарезка фоном)
    st = tc.get("/api/state").json()
    b = next((x for x in st["books"] if x["folder"] == folder), None)
    assert b is not None, "книга не появилась в /api/state после загрузки"

    # автонарезка: развороты 1200×900 → -L/-R
    t0 = time.time()
    while time.time() - t0 < 30:
        pages = sorted(p.name for p in (bd / "pages").glob("*.jpg"))
        if len(pages) >= 4:
            break
        time.sleep(0.25)
    assert sorted(p.name for p in (bd / "pages").glob("*.jpg")) == \
        ["0001-L.jpg", "0001-R.jpg", "0002-L.jpg", "0002-R.jpg"], \
        "страницы загруженной книги не нарезаны автоматически"
    b = _wait_job(tc, b["id"])
    assert b["pages"] == 4

    # доступна для индексации: все 4 страницы видны репозиторием страниц
    # (card_ok — вычисляемое поле с LEFT JOIN cards, не колонка pages)
    rows = main_mod.DB.book_pages(b["id"])
    assert len(rows) == 4
    assert all(r.get("card_ok") is None for r in rows), \
        "страницы уже «проиндексированы»? карточек быть не должно"


def test_upload_then_index_and_search(app_client):
    """Полный конвейер: загрузка через сайт → индексация (фейк-шлюз) →
    страница находится поиском (п.7: «доступна для индексации/поиска»)."""
    tc, main_mod = app_client

    files = [("files", ("scan-01.jpg", _jpeg_bytes(1200, 900), "image/jpeg"))]
    r = tc.post("/api/books/upload", data={
        "name": "Метрики Верхний Лог", "year": "1881",
        "doc_type": "метрика",
    }, files=files)
    assert r.status_code == 200, r.text
    folder = r.json()["folder"]
    bid = next(x["id"] for x in tc.get("/api/state").json()["books"]
               if x["folder"] == folder)
    _wait_job(tc, bid)

    card = {
        "page_id": "1-L", "book": folder, "ok": True, "error": "",
        "ts": "2026-11-15T12:00:00", "model": "hybrid-4",
        "duration_s": 5.0, "schema_version": "3",
        "data": {
            "transcription": "Савельевъ Пётръ",
            "raw_lines": [{"n": 1, "text": "Савельевъ Пётръ", "conf": 0.9,
                           "bbox_norm": [0.1, 0.1, 0.8, 0.2],
                           "flag": False, "flag_reasons": []}],
            "records": [{"n": 1, "source_lines": [1],
                         "persons": [{"f": "Савельевъ", "i": "Пётръ",
                                      "source_lines": [1]}]}],
            "persons": [], "settlements": [], "years": [1881],
            "meta": {"mode": "htr+vlm"}, "review": {},
        },
    }

    class _FakeGateway:
        def health(self):
            return {"ok": True, "msg": "fake"}

        def encode_image(self, path):
            return "fake_b64"

        def ocr(self, b64, prompt, doc_type="", mode="", profile=None,
                page_id="", book=""):
            return {"card": json.loads(json.dumps(card).replace("1-L", page_id)
                                       .replace(folder, book))}

    mp = pytest.MonkeyPatch()
    mp.setattr(main_mod, "GatewayClient", lambda *a, **k: _FakeGateway())
    try:
        # шлюз-URL в конфиге (префлайт /api/index/start его требует)
        r = tc.post("/api/config/patch",
                    json={"updates": {"ai.base_url": "https://fake.tunnel"}})
        assert r.status_code == 200, r.text
        r = tc.post("/api/index/start", json={"book_ids": [bid],
                                               "mode": "new"})
        assert r.status_code == 200, r.text
        for _ in range(200):
            st = tc.get("/api/index/status").json()
            if st.get("state") in ("done", "error"):
                break
            time.sleep(0.05)
        assert st["state"] == "done", st
    finally:
        mp.undo()

    r = tc.post("/api/search", json={"q": "савельев"})
    body = r.json()
    # фейк-шлюз отдаёт одну и ту же карточку обеим половинам разворота
    # (1-L и 1-R) — обе страницы находятся; главное — страницы загруженной
    # через сайт книги реально находятся поиском
    assert body["total"] >= 1, body
    assert all(row["folder"] == folder for row in body["rows"]), body
    assert body["rows"][0]["folder"] == folder


def test_upload_validation(app_client):
    tc, main_mod = app_client

    # без названия — 400
    r = tc.post("/api/books/upload", data={"name": "", "year": "1880"},
                files=[("files", ("x.jpg", _jpeg_bytes(), "image/jpeg"))])
    assert r.status_code == 400
    # без файлов — 400
    r = tc.post("/api/books/upload", data={"name": "Книга", "year": "1880"})
    assert r.status_code == 400
    # не-картинка — 400
    r = tc.post("/api/books/upload", data={"name": "Книга", "year": "1880"},
                files=[("files", ("x.txt", b"not an image", "text/plain"))])
    assert r.status_code == 400
    # дубликат имени папки — 400
    r = tc.post("/api/books/upload", data={"name": "Книга", "year": "1880"},
                files=[("files", ("a.jpg", _jpeg_bytes(), "image/jpeg"))])
    assert r.status_code == 200
    r = tc.post("/api/books/upload", data={"name": "Книга", "year": "1880"},
                files=[("files", ("b.jpg", _jpeg_bytes(), "image/jpeg"))])
    assert r.status_code == 400
