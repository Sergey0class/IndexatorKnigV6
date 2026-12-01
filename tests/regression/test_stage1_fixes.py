"""Регрессионные тесты Этапа 1 (аудит 2026-11-07).

Каждый тест привязан к багу из отчёта аудита (ID сохранён в docstring),
чтобы после правки было видно, что именно он защищает.
"""
from __future__ import annotations

import json
import shutil
import threading
import time
from pathlib import Path

import pytest
from PIL import Image

ROOT = Path(__file__).resolve().parents[2]


# ════════════════════════════════════════════════════════════════════════
# FIX-1: RamSearchIndex.dirty без сеттера -> 7×AttributeError в app/main.py
# ════════════════════════════════════════════════════════════════════════

def test_ram_index_dirty_setter():
    """FIX-1: присваивание idx.dirty = True не должно падать."""
    from fsbooks.infra.search.ram_index import RamSearchIndex

    class FakeConn:
        def query(self, *a, **k):
            return []

    idx = RamSearchIndex(FakeConn())
    idx._loaded = True
    idx._dirty = False
    idx.dirty = True          # раньше: AttributeError (property без сеттера)
    assert idx.dirty is True
    idx.dirty = False
    assert idx.dirty is False
    idx.mark_dirty()
    assert idx.dirty is True


# ════════════════════════════════════════════════════════════════════════
# FIX-5: transaction() не откатывает транзакцию при BaseException (KI)
# ════════════════════════════════════════════════════════════════════════

def test_transaction_rollback_on_keyboard_interrupt(tmp_path):
    """FIX-5: KeyboardInterrupt внутри transaction -> rollback, а не
    «хвост», который закоммитится следующим execute()."""
    from fsbooks.infra.db import SQLiteConnection

    conn = SQLiteConnection(tmp_path / "t.db")
    conn.execute("CREATE TABLE t(x INTEGER)")
    try:
        with conn.transaction():
            conn.execute("INSERT INTO t(x) VALUES(1)")
            raise KeyboardInterrupt()
    except KeyboardInterrupt:
        pass
    conn.execute("INSERT INTO t(x) VALUES(2)")
    n = conn.query("SELECT COUNT(*) c FROM t")[0]["c"]
    conn.close()
    assert n == 1, ("частичная транзакция закоммитилась следующим execute()",
                    n)


# ════════════════════════════════════════════════════════════════════════
# FIX-3/FIX-4: IndexJob — ретрай BadJSON терял параметры; run() мог умереть
# ════════════════════════════════════════════════════════════════════════
# (копии фейков из tests/integration/test_index_job.py — самодостаточность)

class FakeGateway:
    def __init__(self, ocr_response, encode_error=None):
        self._ocr_response = ocr_response
        self._encode_error = encode_error
        self.calls: list[dict] = []

    def encode_image(self, path):
        if self._encode_error:
            raise self._encode_error
        return "fake_b64"

    def ocr(self, image_b64, prompt, doc_type="", mode="",
            profile=None, page_id="", book=""):
        self.calls.append({"page_id": page_id, "mode": mode, "book": book,
                           "doc_type": doc_type, "prompt": prompt})
        if callable(self._ocr_response):
            return self._ocr_response(page_id, len(self.calls))
        if isinstance(self._ocr_response, list):
            idx = min(len(self.calls) - 1, len(self._ocr_response) - 1)
            return self._ocr_response[idx]
        return self._ocr_response

    def health(self):
        return {"ok": True}


class FakeDB:
    def __init__(self, books_dir: Path, pages_by_book: dict[int, list[dict]]):
        self.books_dir = books_dir
        self._pages = pages_by_book
        self.upserted: list[tuple[int, str, dict]] = []

    def book_pages(self, book_id: int):
        return list(self._pages.get(book_id, []))

    def upsert_card(self, book_id: int, page_id: str, card: dict):
        self.upserted.append((book_id, page_id, card))

    def book_id_by_folder(self, folder: str):
        return next(iter(self._pages), None)


def _book_dir(tmp_path: Path, folder: str) -> Path:
    bd = tmp_path / "books" / folder
    (bd / "pages").mkdir(parents=True)
    (bd / "index").mkdir(exist_ok=True)
    return bd


def _make_jpeg(bd: Path, name: str) -> None:
    Image.new("RGB", (20, 20), (128, 128, 128)).save(
        bd / "pages" / name, "JPEG")


def _cfg() -> dict:
    return {
        "indexer": {"concurrency": 1, "retries": 0, "bad_json_retries": 0,
                     "timeout_sec": 60, "max_image_side": 1800,
                     "jpeg_quality": 88},
        "ai": {"base_url": "http://fake", "api_path": "/ocr",
               "model": "a", "max_tokens": 100, "temperature": 0.0,
               "seed": 1, "mode": "htr+vlm"},
        "prompts": {"base": "P", "hints": {}},
        "profiles": {"исповедка": {"unit": "семья", "fields": ["f"]}},
    }


def _book_pages(*page_ids_with_image: tuple[str, int]) -> list[dict]:
    return [{"page_id": pid, "image_n": n, "half": None,
             "file": f"pages/{pid}.jpg", "card_ok": 0}
            for pid, n in page_ids_with_image]


@pytest.mark.char
def test_index_bad_json_retry_keeps_params(tmp_path):
    """FIX-4: повторный запрос при BadJSON должен уходить с ТЕМИ ЖЕ
    doc_type/mode/profile/page_id/book, что и первый."""
    from app.indexer import IndexJob

    bd = _book_dir(tmp_path, "B1")
    _make_jpeg(bd, "1.jpg")
    db = FakeDB(tmp_path / "books", {1: _book_pages(("1", 1))})
    responses = [{"ok": True, "text": "не json вообще"},
                 {"ok": True, "text": '{"persons": []}'}]
    client = FakeGateway(responses)
    cfg = _cfg()
    cfg["indexer"]["bad_json_retries"] = 1
    job = IndexJob(db, [{"id": 1, "folder": "B1", "doc_type": "исповедка"}],
                   client, cfg, mode="new", ranges="",
                   stop_event=threading.Event(), ai_mode="htr+vlm")
    job.start()
    job.join(10)
    assert job.status["state"] == "done"
    assert len(client.calls) == 2
    second = client.calls[1]
    assert second["mode"] == "htr+vlm", "ретрай потерял mode"
    assert second["doc_type"] == "исповедка", "ретрай потерял doc_type"
    assert second["page_id"] == "1", "ретрай потерял page_id"
    assert second["book"] == "B1", "ретрай потерял book"
    assert "ВНИМАНИЕ" in second["prompt"], "ретрай без напоминания о JSON"


@pytest.mark.char
def test_index_run_fatal_error_sets_error_state(tmp_path):
    """FIX-3: падение _save_card внутри except -> state='error', а не
    вечное 'running'; on_finish вызывается ровно один раз."""
    from app.indexer import IndexJob

    bd = _book_dir(tmp_path, "B1")
    _make_jpeg(bd, "1.jpg")

    class ExplodingDB(FakeDB):
        def upsert_card(self, *a, **k):
            raise RuntimeError("disk full")

    db = ExplodingDB(tmp_path / "books", {1: _book_pages(("1", 1))})
    client = FakeGateway({"ok": True, "card": {"ok": True,
                                                "schema_version": "2.1",
                                                "data": {}}})
    finished: list[int] = []
    job = IndexJob(db, [{"id": 1, "folder": "B1", "doc_type": "исповедка"}],
                   client, _cfg(), mode="new", ranges="",
                   stop_event=threading.Event(),
                   on_finish=lambda: finished.append(1))
    job.start()
    job.join(10)
    assert not job.is_alive()
    assert job.status["state"] == "error", (
        "run() умер без обработки: статус остался 'running'", job.status)
    assert finished == [1], "on_finish не вызван (поиск не пометится грязным)"


# ════════════════════════════════════════════════════════════════════════
# FIX-8: rebuild_db — «фантомные» книги (папка удалена с диска)
# ════════════════════════════════════════════════════════════════════════

def _repos(conn):
    from fsbooks.application.rebuild_db import RebuildRepos
    from fsbooks.infra.db.repositories import (
        SQLiteBookRepo,
        SQLiteCardRepo,
        SQLiteImageRepo,
        SQLitePageRepo,
    )
    from fsbooks.infra.db.repositories_v21 import (
        SQLiteLineRepo,
        SQLitePerson2Repo,
        SQLiteRecordRepo,
    )

    class IngestRepos:
        line = SQLiteLineRepo(conn)
        card = SQLiteCardRepo(conn)
        record = SQLiteRecordRepo(conn)
        person2 = SQLitePerson2Repo(conn)
        # v6.2.0 (UI-REM-1): review-репозиторий удалён вместе с «Проверкой»

    return RebuildRepos(book=SQLiteBookRepo(conn), image=SQLiteImageRepo(conn),
                        page=SQLitePageRepo(conn), ingest=IngestRepos())


def test_rebuild_db_deletes_ghost_books(tmp_path):
    """FIX-8: книга, чья папка исчезла с диска, удаляется из БД каскадом."""
    from fsbooks.application.rebuild_db import rebuild_db
    from fsbooks.infra.db import SQLiteConnection

    conn = SQLiteConnection(tmp_path / "db.sqlite")
    books = tmp_path / "books"
    books.mkdir()
    folder = books / "B1"
    (folder / "pages").mkdir(parents=True)
    (folder / "manifest.json").write_text(json.dumps(
        {"name": "B1", "year": "1863", "arks": ["a1"],
         "images": {"1": {"status": "ok"}}}), encoding="utf-8")

    repos = _repos(conn)
    rebuild_db(conn, books, repos)
    assert conn.query("SELECT COUNT(*) c FROM books")[0]["c"] == 1

    # линии «принадлежат» книге — должны уйти вместе с ней
    conn.execute(
        "INSERT INTO lines(book_id,page_id,line_n,text,text_n,conf)"
        " VALUES(1,'1',1,'x','x',0.9)")

    shutil.rmtree(folder)
    stats = rebuild_db(conn, books, repos)
    assert stats.get("deleted_books") == 1, stats
    assert conn.query("SELECT COUNT(*) c FROM books")[0]["c"] == 0
    assert conn.query("SELECT COUNT(*) c FROM lines")[0]["c"] == 0
    # v6.2.0 (UI-REM-1): review_queue не чистится каскадом — таблица
    # осталась в схеме как архив боевых данных (очередь не пишется)
    conn.close()


# ════════════════════════════════════════════════════════════════════════
# KAGGLE-шлюз: per-item deadline, ключ кэша, /jobs без card
# ════════════════════════════════════════════════════════════════════════

@pytest.fixture()
def gateway_mod(monkeypatch, tmp_path):
    from fsbooks_kaggle.gateway import app as gw
    work = tmp_path / "work"
    work.mkdir()
    (work / "cfg.json").write_text(json.dumps({
        "ports": {"gateway": 8000, "vlm": 9001, "reader": 9002},
        "pipeline": {"mode": "htr+vlm", "workers": 1,
                     "timeout_read_s": 5, "timeout_vlm_s": 5},
        "reader": {"conf_min": 0.6, "disag_max": 0.3},
        "out_dir": str(work / "out"),
    }), encoding="utf-8")
    (work / "api_token.txt").write_text("secret-token\n", encoding="utf-8")
    monkeypatch.setenv("GATEWAY_WORK", str(work))
    monkeypatch.setenv("GATEWAY_PROFILES", "{}")
    monkeypatch.setattr(gw, "EXEC", None)
    monkeypatch.setattr(gw, "_CACHE", None)
    monkeypatch.setattr(gw, "_JOBS", None)
    monkeypatch.setattr(gw, "_INITIALIZED", False)
    gw.STATS.clear()
    gw.STATS.update({"done": 0, "errors": 0, "in_flight": 0,
                     "last": "", "cache_hits": 0})
    gw.reset_vlm_cache()
    gw.init_env()
    yield gw
    if gw.EXEC is not None:
        gw.EXEC.shutdown(wait=False)
    if gw._JOBS is not None:
        gw._JOBS.close()


@pytest.fixture()
def client(gateway_mod):
    from fastapi.testclient import TestClient
    return TestClient(gateway_mod.app)


_AUTH = {"X-API-Key": "secret-token"}


def _fake_card(page_id: str = "0037-L") -> dict:
    return {
        "page_id": page_id, "book": "B", "ok": True,
        "schema_version": "3", "duration_s": 1.0,
        "data": {"transcription": "abc",
                 "meta": {"htr": {"n_lines": 1, "elapsed_s": 0.5}}},
    }


class _FakeTime:
    def __init__(self):
        self._now = 1000.0

    def time(self):
        self._now += 10.0
        return self._now


@pytest.mark.char
def test_batch_per_item_deadline(client, gateway_mod, monkeypatch):
    """K-BUG-1: в /ocr/batch у каждой страницы свой deadline от момента
    сабмита, а не один общий на весь батч (VLM отваливался на «хвосте»)."""
    captured: list = []

    def fake_pipeline(item, mode=None, sub="", deadline=None):
        captured.append(deadline)
        return _fake_card(item.get("page_id", "1"))

    monkeypatch.setattr(gateway_mod, "pipeline", fake_pipeline)
    monkeypatch.setattr(gateway_mod, "time", _FakeTime())
    body = {"items": [
        {"page_id": "1", "image_b64": "AAAA"},
        {"page_id": "2", "image_b64": "BBBB"},
    ]}
    r = client.post("/ocr/batch", json=body, headers=_AUTH)
    assert r.status_code == 200
    assert len(captured) == 2
    assert captured[0] != captured[1], (
        "обе страницы получили один общий deadline", captured)


@pytest.mark.char
def test_cache_key_includes_mode(client, gateway_mod, monkeypatch):
    """K-BUG-2: кэш обязан различать mode (и doc_type/profile) — иначе
    после смены режима/промпта клиент получает СТАРУЮ карточку."""
    calls = {"n": 0}

    def fake_pipeline(item, mode=None, sub="", deadline=None):
        calls["n"] += 1
        return _fake_card(item.get("page_id", "1"))

    monkeypatch.setattr(gateway_mod, "pipeline", fake_pipeline)
    client.post("/ocr", json={"image_b64": "AAAA", "page_id": "1",
                              "mode": "htr"}, headers=_AUTH)
    client.post("/ocr", json={"image_b64": "AAAA", "page_id": "1",
                              "mode": "htr+vlm"}, headers=_AUTH)
    assert calls["n"] == 2, "второй режим взял карточку из кэша первого"
    assert gateway_mod.STATS["cache_hits"] == 0


@pytest.mark.char
def test_cache_key_same_mode_hits(client, gateway_mod, monkeypatch):
    """K-BUG-2 (обратная сторона): тот же mode/doc_type/profile — кэш
    работает, pipeline не дёргается."""
    calls = {"n": 0}

    def fake_pipeline(item, mode=None, sub="", deadline=None):
        calls["n"] += 1
        return _fake_card(item.get("page_id", "1"))

    monkeypatch.setattr(gateway_mod, "pipeline", fake_pipeline)
    body = {"image_b64": "AAAA", "page_id": "1", "mode": "htr",
            "doc_type": "исповедка"}
    client.post("/ocr", json=body, headers=_AUTH)
    client.post("/ocr", json=body, headers=_AUTH)
    assert calls["n"] == 1
    assert gateway_mod.STATS["cache_hits"] == 1


@pytest.mark.char
def test_jobs_listing_strips_card(client, gateway_mod, monkeypatch):
    """K-BUG-3: GET /jobs не должен отдавать card_json (полные
    транскрипции) через публичный туннель."""
    monkeypatch.setattr(
        gateway_mod, "pipeline",
        lambda item, **kw: _fake_card(item.get("page_id", "1")))
    client.post("/ocr", json={"image_b64": "AAAA", "page_id": "1"},
                headers=_AUTH)
    js = client.get("/jobs").json()
    assert len(js["jobs"]) == 1
    assert "card" not in js["jobs"][0], "листинг /jobs отдаёт карточку целиком"


@pytest.mark.char
def test_jobs_limit_capped(client, gateway_mod, monkeypatch):
    """K-BUG-3: limit ограничен сверху (защита от дампа всей очереди)."""
    monkeypatch.setattr(
        gateway_mod, "pipeline",
        lambda item, **kw: _fake_card(item.get("page_id", "1")))
    client.post("/ocr", json={"image_b64": "AAAA", "page_id": "1"},
                headers=_AUTH)
    r = client.get("/jobs?limit=1000000")
    assert r.status_code == 200
    assert len(r.json()["jobs"]) <= 1000


@pytest.mark.char
def test_load_models_failure_sets_state(monkeypatch, tmp_path):
    """K-BUG-4: исключение в фоновом потоке загрузки reader не должно
    оставлять сервис в вечном «загружается» (runner ждал бы 30 минут)."""
    from fsbooks_kaggle.services import reader as r

    monkeypatch.setattr(r, "CFG", {"reader": {"model_dir": str(tmp_path)}})

    def boom(*a, **k):
        raise RuntimeError("network down")

    monkeypatch.setattr(r, "_ensure_crnn_weights", boom)
    r.STATE.error = ""
    r.STATE.ready = False
    r.load_models()
    assert r.STATE.ready is True, "сервис завис в «загружается»"
    assert "network down" in r.STATE.error


@pytest.mark.char
def test_min_line_h_default_is_18_at_2600():
    """v6.1: фильтр высоты 18px при подаче детекции 2600 (≡ 12.5 при 1800)
    — та же защита K-BUG-6 от шумовых полос 10–15px, но в дет-масштабе
    A1 (рецепт K1.1; приёмка 6/6 GOAL)."""
    from fsbooks_kaggle.config import DEFAULTS
    assert int(DEFAULTS["reader"]["min_line_h"]) == 18
    assert int(DEFAULTS["reader"]["det_side"]) == 2600


# ════════════════════════════════════════════════════════════════════════
# app/main.py: 500 после успешного действия, стоп нарезки, logs tail
# ════════════════════════════════════════════════════════════════════════

@pytest.fixture()
def app_client(tmp_path, monkeypatch):
    """Полное приложение на tmp-данных (config.yaml + data/ в tmp)."""
    import app.config as cfgmod

    monkeypatch.setattr(cfgmod, "CONFIG_PATH", tmp_path / "config.yaml")
    monkeypatch.setattr(cfgmod, "SECRETS_PATH", tmp_path / "secrets.yaml")
    monkeypatch.setenv("FS_BOOKS_DATA", str(tmp_path / "data"))
    import app.main as main_mod
    monkeypatch.setattr(main_mod, "DB", None)
    from fastapi.testclient import TestClient
    with TestClient(main_mod.app) as tc:
        yield tc, main_mod


def test_api_config_post_returns_ok(app_client):
    """FIX-1: POST /api/config — 200 после сохранения (было 500 из-за
    SEARCH.dirty)."""
    tc, _ = app_client
    r = tc.post("/api/config", json={"text": "web:\n  port: 8000\n"})
    assert r.status_code == 200, r.text
    assert r.json()["ok"] is True


def test_api_db_rebuild_returns_ok(app_client):
    """FIX-1: POST /api/db/rebuild — 200 после пересборки (было 500)."""
    tc, _ = app_client
    r = tc.post("/api/db/rebuild")
    assert r.status_code == 200, r.text
    assert r.json()["ok"] is True


# ───────── новый формат ссылок FamilySearch (ноябрь 2026) ──────────────

def test_api_books_add_new_link_resolves_and_saves(app_client, monkeypatch):
    """Новый формат (ark + groupId, без wc): /api/books/add резолвит
    wc/cc через бета-API и сохраняет их + ark в манифест книги."""
    tc, main_mod = app_client
    calls: list = []

    class FakeResolver:
        def resolve_ark(self, ark, cc_hint="", cat="", group_id=""):
            calls.append((ark, cc_hint))
            return {"ok": True, "wc": "QPG2-9ZH:1047421501,1047529201",
                    "cc": "1931806", "offset": 24, "results": 60,
                    "book_title": "1908 г. Рождения (Ф. 4, о. 176, д. 1384)"}

    monkeypatch.setattr(main_mod, "make_client",
                        lambda cfg: FakeResolver())
    url = ("https://www.familysearch.org/ark:/61903/3:1:3QS7-99Z9-FSYT"
           "?view=explore&lang=en&groupId=M99K-6SW")
    r = tc.post("/api/books/add", json={
        "name": "Метрики Утяшкино", "year": "1908",
        "doc_type": "метрика", "link": url})
    assert r.status_code == 200, r.text
    assert r.json()["ok"] is True
    assert calls == [("3:1:3QS7-99Z9-FSYT", "")]

    folder = r.json()["folder"]
    m = json.loads((main_mod.DB.books_dir / folder / "manifest.json")
                   .read_text(encoding="utf-8"))
    assert m["wc"] == "QPG2-9ZH:1047421501,1047529201"
    assert m["cc"] == "1931806"
    assert m["ark"] == "3:1:3QS7-99Z9-FSYT"
    assert m["fs_group_id"] == "M99K-6SW"
    assert m["fs_book_title"] == "1908 г. Рождения (Ф. 4, о. 176, д. 1384)"


def test_api_books_add_new_link_resolver_fails_400(app_client, monkeypatch):
    """Резолв не удался (каталог/koha) -> 400 с внятным сообщением,
    книга не создаётся."""
    tc, main_mod = app_client

    class FakeResolver:
        def resolve_ark(self, ark, cc_hint="", cat="", group_id=""):
            return {"ok": False,
                    "error": "образ без контекста книги (каталог koha)"}

    monkeypatch.setattr(main_mod, "make_client",
                        lambda cfg: FakeResolver())
    url = ("https://www.familysearch.org/ark:/61903/3:1:3QSQ-G99H-C725"
           "?cat=koha%3A1348159&view=explore&groupId=M9K8-ZYG")
    r = tc.post("/api/books/add", json={
        "name": "Библиотечная книга", "year": "1900",
        "doc_type": "default", "link": url})
    assert r.status_code == 400
    assert "каталог" in r.json()["detail"]
    # папка книги не создана
    folders = list(main_mod.DB.books_dir.iterdir())
    assert folders == []


def test_prepare_job_receives_stop_event(app_client, monkeypatch):
    """FIX-9 (app): кнопка «Стоп» должна останавливать нарезку — stop
    передаётся в prepare_book."""
    tc, main_mod = app_client
    books_dir = main_mod.DB.books_dir
    folder = books_dir / "B1"
    (folder / "pages").mkdir(parents=True)
    (folder / "manifest.json").write_text(json.dumps(
        {"name": "B1", "year": "1863", "arks": []}), encoding="utf-8")
    tc.post("/api/db/rebuild")
    bid = tc.get("/api/state").json()["books"][0]["id"]

    seen: dict = {}

    def fake_prepare(book_dir, cfg, force=False, stop=None):
        seen["stop"] = stop
        return {"processed": 0, "skipped": 0, "split": 0, "whole": 0,
                "broken": 0}

    monkeypatch.setattr(main_mod.prepare_mod, "prepare_book", fake_prepare)
    r = tc.post(f"/api/books/{bid}/prepare", json={"force": False})
    assert r.status_code == 200, r.text
    for _ in range(50):
        if "stop" in seen:
            break
        time.sleep(0.05)
    assert isinstance(seen.get("stop"), threading.Event), (
        "prepare_book не получил stop — «Стоп» не останавливает нарезку")


def test_logs_tail_clamps_negative_and_huge(app_client):
    """FIX-11 (app): lines=0/-5/10^9 не должен возвращать весь лог."""
    tc, main_mod = app_client
    logs = main_mod.DB.logs_dir
    logs.mkdir(parents=True, exist_ok=True)
    (logs / "app.log").write_text("\n".join(f"line{i}" for i in range(50)),
                                  encoding="utf-8")
    for bad, expect in ((0, 1), (-5, 1), (10**9, 50)):
        r = tc.get("/api/logs/tail", params={"name": "app.log", "lines": bad})
        assert r.status_code == 200
        n = len(r.json()["text"].splitlines())
        assert n == expect, (bad, n)


def test_fs_check_tolerates_broken_manifest(app_client):
    """FIX-12 (app): один битый manifest.json не должен ронять весь
    /api/fs/check."""
    tc, main_mod = app_client
    books_dir = main_mod.DB.books_dir
    bad = books_dir / "Bad"
    bad.mkdir(parents=True)
    (bad / "manifest.json").write_text("{ битый json", encoding="utf-8")
    good = books_dir / "Good"
    good.mkdir(parents=True)
    (good / "manifest.json").write_text(json.dumps(
        {"name": "G", "arks": ["ark1"], "cc": "1"}), encoding="utf-8")
    tc.post("/api/db/rebuild")
    r = tc.post("/api/fs/check")
    assert r.status_code == 200, r.text
    assert "token" in r.json()


def test_jobs_start_if_free_is_atomic():
    """FIX-10 (app): регистрация задачи атомарна с проверкой занятости
    (двойной клик «Докачать» не плодит две джобы на одну книгу)."""
    from app.main import Jobs

    jobs = Jobs()
    stop = threading.Event()

    class FakeThread:
        def __init__(self):
            self._alive = True

        def is_alive(self):
            return self._alive

    t = FakeThread()
    assert jobs.start_if_free(1, ("download", "prepare"), "download",
                               t, stop) is True
    # книга занята — вторая задача не стартует
    assert jobs.start_if_free(1, ("download", "prepare"), "download",
                              FakeThread(), threading.Event()) is False
    assert jobs.start_if_free(1, ("download", "prepare"), "prepare",
                              FakeThread(), threading.Event()) is False
    # другая книга свободна
    assert jobs.start_if_free(2, ("download", "prepare"), "download",
                              FakeThread(), threading.Event()) is True
    # поток умер — место освободилось
    t._alive = False
    assert jobs.start_if_free(1, ("download", "prepare"), "download",
                              FakeThread(), threading.Event()) is True


# ════════════════════════════════════════════════════════════════════════
# bench: метрики CER
# ════════════════════════════════════════════════════════════════════════

def _load_bench_module():
    """Метрики переехали из bench/run_htr.py в fsbooks.domain.metrics
    (bench-дерево исследования удалено из продакшна)."""
    from fsbooks.domain import metrics
    return metrics


def test_cer_wer_empty_ref_is_none():
    """B-BUG-4: пустой эталон не должен давать CER=0.0 («идеально»)."""
    m = _load_bench_module()
    cer, _ = m.cer_wer("предсказание", "")
    assert cer is None, "пустой ref посчитан как идеальное совпадение"
    cer2, _ = m.cer_wer("абв", "абв")
    assert cer2 == 0.0
    cer3, _ = m.cer_wer("аб", "абв")
    assert abs(cer3 - 1 / 3) < 1e-9

# ════════════════════════════════════════════════════════════════════════
# v5.0 (Problem 2, п.6): поле q доживает до do_search через SearchIn
# ════════════════════════════════════════════════════════════════════════

def test_api_search_q_field_accepted(app_client, monkeypatch):
    """Смоук v5.0 поймал: SearchIn без поля q молча выкидывал единое поле
    поиска из запроса (pydantic), и /api/search отвечал «заполни поля».
    Теперь q принимается и доходит до слоя поиска."""
    tc, main_mod = app_client
    seen = {}

    def spy(index, q_dict):
        seen.update(q_dict)
        return {"rows": [], "total": 0, "hint": ""}

    monkeypatch.setattr(main_mod, "do_search", spy)
    r = tc.post("/api/search", json={"q": "петров 1880", "fuzzy": 0})
    assert r.status_code == 200, r.text
    assert seen.get("q") == "петров 1880", \
        f"q не дошёл до слоя поиска: {seen}"