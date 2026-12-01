# -*- coding: utf-8 -*-
"""v6.2.0 (аудит 2026-11-15): поиск подхватывает новое БЕЗ перезагрузки.

BUG-SRCH-2 (п.2 ТЗ): во время индексации карточки пишутся в БД сразу
(каждая страница — IndexJob._save_card → upsert_card), а поисковый
RAM-индекс помечался «грязным» ТОЛЬКО в on_finish — в конце ВСЕЙ
индексации. Повторный «Поиск» во время хода задачи отдавал устаревшие
данные; после F5 (позже завершения задачи) — свежие. Отсюда симптом
«перезагрузка помогает». Правка: индекс помечается грязным ПО КАЖДОЙ
сохранённой карточке — следующий же /api/search читает новые страницы.

Здесь же (п.8 ТЗ): счётчики/статусы в /api/state обновляются живьём во
время индексации — без reload.
"""
from __future__ import annotations

import json
import threading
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


def _mk_book(main_mod, folder="Test (1880)", pages=("1", "2")) -> int:
    """Книга с готовыми страницами pages/000N.jpg (без карточек)."""
    books = main_mod.DB.books_dir
    bd = books / folder
    (bd / "pages").mkdir(parents=True, exist_ok=True)
    (bd / "index").mkdir(parents=True, exist_ok=True)
    (bd / "manifest.json").write_text(json.dumps({
        "name": "Test", "year": "1880", "doc_type": "исповедка",
        "link": "", "wc": "", "cc": "", "arks": [],
        "images": {n: {"file": f"images/000{n}.jpg", "sha256": "",
                       "size": 1, "status": "ok"} for n in pages},
    }, ensure_ascii=False), encoding="utf-8")
    for n in pages:
        Image.new("RGB", (400, 700), (250, 250, 250)).save(
            bd / "pages" / f"000{n}.jpg", "JPEG")
    main_mod.DB.sync_from_disk()
    return main_mod.DB.query(
        "SELECT id FROM books WHERE folder=?", (folder,))[0]["id"]


def _card(page_id: str, who: str) -> dict:
    """Карточка v3 с одной персоной в записи.

    Как и боевые карточки шлюза, дублируем персону в data.persons
    (v1-таблица — по ней поиск строит «Кто найден»): в бою 34/34 карточек
    с records.persons имеют и заполненный data.persons.
    """
    return {
        "page_id": page_id, "book": "Test (1880)", "ok": True, "error": "",
        "ts": "2026-11-15T12:00:00", "model": "hybrid-4",
        "duration_s": 5.0, "schema_version": "3",
        "data": {
            "transcription": f"{who} Иванъ",
            "raw_lines": [{"n": 1, "text": f"{who} Иванъ", "conf": 0.9,
                           "bbox_norm": [0.1, 0.1, 0.8, 0.2],
                           "flag": False, "flag_reasons": []}],
            "records": [{
                "n": 1, "household_no": "1",
                "source_lines": [1],
                "persons": [{"f": who, "i": "Иванъ", "o": "",
                             "source_lines": [1]}],
            }],
            "persons": [{"f": who, "i": "Иванъ", "o": ""}],
            "settlements": [], "years": [],
            "meta": {"mode": "htr+vlm"}, "review": {},
        },
    }


class _FakeGateway:
    """Шлюз: health ок; ocr отдаёт карточку, 2-я страница ЖДЁТ релиза
    (имитирует «индексация идёт, страницы выходят по одной»)."""

    def __init__(self, main_mod):
        self.gate = threading.Event()
        self.calls: list[str] = []
        self.who = {"1": "Савельев", "2": "Никиткин"}

    def health(self):
        return {"ok": True, "msg": "fake", "version": "6.2.0-test"}

    def encode_image(self, path):
        return "fake_b64"

    def ocr(self, b64, prompt, doc_type="", mode="", profile=None,
            page_id="", book=""):
        self.calls.append(page_id)
        if page_id == "2":
            self.gate.wait(timeout=30)   # вторая страница «ещё в полёте»
        return {"card": _card(page_id, self.who.get(page_id, "X"))}


def _wait_card(main_mod, bid: int, page_id: str, timeout: float = 15.0):
    t0 = time.time()
    while time.time() - t0 < timeout:
        rows = main_mod.DB.query(
            "SELECT ok FROM cards WHERE book_id=? AND page_id=?",
            (bid, page_id))
        if rows:
            return rows[0]["ok"]
        time.sleep(0.05)
    raise AssertionError(f"карточка {page_id} не появилась за {timeout} с")


def test_search_finds_page_while_indexing(app_client):
    """П.2 ТЗ (воспроизведение бага): страница 1 УЖЕ проиндексирована,
    индексация страницы 2 ещё идёт → повторный «Поиск» (без reload, без
    ожидания конца задачи) обязан находить страницу 1."""
    tc, main_mod = app_client
    bid = _mk_book(main_mod)
    # шлюз-URL в конфиге (префлайт /api/index/start его требует)
    r = tc.post("/api/config/patch",
                json={"updates": {"ai.base_url": "https://fake.tunnel"}})
    assert r.status_code == 200, r.text

    # до индексации: пусто
    r = tc.post("/api/search", json={"q": "савельев"})
    assert r.status_code == 200
    assert r.json()["total"] == 0

    fake = _FakeGateway(main_mod)
    monkeypatch_holder = pytest.MonkeyPatch()
    monkeypatch_holder.setattr(main_mod, "GatewayClient",
                               lambda *a, **k: fake)
    try:
        # индексация двух страниц; вторая блокируется гейтом
        r = tc.post("/api/index/start", json={"book_ids": [bid],
                                               "mode": "force"})
        assert r.status_code == 200, r.text

        # страница 1 проиндексирована (карточка в БД) — задача ещё идёт
        assert _wait_card(main_mod, bid, "1") == 1

        # ВОСПРОИЗВЕДЕНИЕ БАГА: поиск без перезагрузки вкладки
        r = tc.post("/api/search", json={"q": "савельев"})
        body = r.json()
        assert body["total"] >= 1, (
            "поиск не видит уже проиндексированную страницу, пока "
            "задача не завершилась — воспроизведён BUG-SRCH-2")
        row = body["rows"][0]
        assert row["page_id"] == "1"
        assert row["persons"] and row["persons"][0]["f"] == "Савельев"

        # счётчик индексации в /api state живой (п.8 ТЗ): карточка видна
        st = tc.get("/api/state").json()
        b = next(x for x in st["books"] if x["id"] == bid)
        assert b["cards_ok"] >= 1, "счётчик cards_ok не обновляется живьём"

        # отпустить страницу 2 и дождаться конца задачи
        fake.gate.set()
        for _ in range(200):
            st = tc.get("/api/index/status").json()
            if st.get("state") in ("done", "error", "stopped"):
                break
            time.sleep(0.05)
        assert st.get("state") == "done", st

        # обе страницы находятся
        for q, page in (("савельев", "1"), ("никиткин", "2")):
            r = tc.post("/api/search", json={"q": q})
            body = r.json()
            assert body["total"] >= 1, f"q={q}: страница {page} не найдена"
            assert body["rows"][0]["page_id"] == page
    finally:
        fake.gate.set()
        monkeypatch_holder.undo()


def test_search_sees_cards_saved_outside_finished_job(app_client):
    """Единичный механизм бага: карточка, сохранённая ВНЕ индексационной
    задачи (как это делает IndexJob до on_finish), видна следующему
    поиску немедленно."""
    tc, main_mod = app_client
    bid = _mk_book(main_mod)

    # прогреть индекс (первая страница — ещё до старта)
    main_mod.DB.upsert_card(bid, "1", _card("1", "Савельев"))
    r = tc.post("/api/search", json={"q": "савельев"})
    assert r.json()["total"] == 1

    # вторая карточка — «индексация прошла дальше», задача ещё жива
    main_mod.DB.upsert_card(bid, "2", _card("2", "Никиткин"))
    r = tc.post("/api/search", json={"q": "никиткин"})
    body = r.json()
    assert body["total"] == 1, (
        "RAM-индекс не заметил карточку, сохранённую после его загрузки "
        "вне on_finish — воспроизведён BUG-SRCH-2 (механизм)")
    assert body["rows"][0]["page_id"] == "2"
