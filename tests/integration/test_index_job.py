"""Characterization: app/indexer.py::IndexJob (без сети).

Ключевые ветки:
  • v2.1: клиент вернул готовую карточку (resp["card"]) -> _save_card v2.1;
  • v1:   клиент вернул текст -> parse_model_json -> _save_card v1;
  • bad-json-retry: при bad_json_retries>0 повтор с напоминанием;
  • ошибки клиента/картинки -> _save_card(ok=False, error=...);
  • mode=new/range/force -> набор page_id;
  • stop_event -> state=stopped;
  • on_finish -> callback вызван.

После переезда в fsbooks.application.index_book тесты копируются 1:1.
"""
from __future__ import annotations

import json
import threading
from pathlib import Path

import pytest
from PIL import Image

from app.indexer import IndexJob


# ─────────────────────────── fake client ───────────────────────────────

class FakeGateway:
    """Фейк GatewayClient: encode_image + ocr.

    ocr_response: список ответов (по порядку вызовов) или callable(page_id).
    Если список короче — повторяем последний.
    """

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
        self.calls.append({"page_id": page_id, "mode": mode,
                           "book": book, "doc_type": doc_type})
        if callable(self._ocr_response):
            return self._ocr_response(page_id, len(self.calls))
        if isinstance(self._ocr_response, list):
            idx = min(len(self.calls) - 1, len(self._ocr_response) - 1)
            return self._ocr_response[idx]
        return self._ocr_response

    def health(self):
        return {"ok": True, "msg": "fake"}


class FakeDB:
    """Фейк Database: book_pages + upsert_card + books_dir/book_id_by_folder.

    В тестах одна книга — book_id_by_folder возвращает её id независимо от
    folder (как в реальном Database SELECT id FROM books WHERE folder=?;
    folder на уровне books, а не pages).
    """

    def __init__(self, books_dir: Path, pages_by_book: dict[int, list[dict]]):
        self.books_dir = books_dir
        self._pages = pages_by_book
        self.upserted: list[tuple[int, str, dict]] = []

    def book_pages(self, book_id: int):
        return list(self._pages.get(book_id, []))

    def upsert_card(self, book_id: int, page_id: str, card: dict):
        self.upserted.append((book_id, page_id, card))

    def book_id_by_folder(self, folder: str):
        # В тестах ровно одна книга — возвращаем её id.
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


# ─────────────────── v2.1 (resp["card"]) ────────────────────────────────

@pytest.mark.char
def test_v21_ok(tmp_path):
    bd = _book_dir(tmp_path, "B1")
    _make_jpeg(bd, "1.jpg")
    db = FakeDB(tmp_path / "books", {1: _book_pages(("1", 1))})
    card = {"ok": True, "schema_version": "2.1", "data": {"raw_lines": []},
            "duration_s": 5.0, "model": "hybrid-2.1"}
    client = FakeGateway({"ok": True, "card": card})

    job = IndexJob(db, [{"id": 1, "folder": "B1", "doc_type": "исповедка"}],
                   client, _cfg(), mode="new", ranges="",
                   stop_event=threading.Event(), ai_mode="htr+vlm")
    job.start(); job.join(10)
    assert not job.is_alive()
    assert job.status["state"] == "done"
    assert job.status["ok"] == 1
    # файл записан
    saved = bd / "index" / "0001.json"
    assert saved.exists()
    parsed = json.loads(saved.read_text(encoding="utf-8"))
    assert parsed["ok"] is True
    assert parsed["schema_version"] == "2.1"
    # upsert вызван
    assert len(db.upserted) == 1
    assert db.upserted[0][0] == 1
    assert db.upserted[0][1] == "1"


# ─────────────────── v1 (resp["text"]) ──────────────────────────────────

@pytest.mark.char
def test_v1_ok(tmp_path):
    bd = _book_dir(tmp_path, "B1")
    _make_jpeg(bd, "1.jpg")
    db = FakeDB(tmp_path / "books", {1: _book_pages(("1", 1))})
    client = FakeGateway({"ok": True, "text": '{"persons": [{"f": "Ивановъ"}]}',
                          "elapsed_s": 1.5})
    job = IndexJob(db, [{"id": 1, "folder": "B1", "doc_type": "исповедка"}],
                   client, _cfg(), mode="new", ranges="",
                   stop_event=threading.Event())
    job.start(); job.join(10)
    assert job.status["state"] == "done"
    assert job.status["ok"] == 1
    parsed = json.loads((bd / "index" / "0001.json").read_text(encoding="utf-8"))
    assert parsed["ok"] is True
    assert parsed["schema_version"] == "1"
    assert parsed["data"]["persons"][0]["f"] == "Ивановъ"


@pytest.mark.char
def test_v1_bad_json_raises_to_card_error(tmp_path):
    """bad_json_retries=0 + невалидный JSON -> _save_card(ok=False)."""
    bd = _book_dir(tmp_path, "B1")
    _make_jpeg(bd, "1.jpg")
    db = FakeDB(tmp_path / "books", {1: _book_pages(("1", 1))})
    client = FakeGateway({"ok": True, "text": "не json вообще"})
    job = IndexJob(db, [{"id": 1, "folder": "B1", "doc_type": "исповедка"}],
                   client, _cfg(), mode="new", ranges="",
                   stop_event=threading.Event())
    job.start(); job.join(10)
    assert job.status["state"] == "done"
    assert job.status["ok"] == 0
    assert job.status["errors"] == 1
    parsed = json.loads((bd / "index" / "0001.json").read_text(encoding="utf-8"))
    assert parsed["ok"] is False
    assert "JSON" in parsed["error"] or "json" in parsed["error"].lower()


# ────────────────────── gateway / encode errors ─────────────────────────

@pytest.mark.char
def test_gateway_error(tmp_path):
    bd = _book_dir(tmp_path, "B1")
    _make_jpeg(bd, "1.jpg")
    db = FakeDB(tmp_path / "books", {1: _book_pages(("1", 1))})

    def raise_on_call(pid, _n):
        raise RuntimeError("network down")

    client = FakeGateway(raise_on_call)
    job = IndexJob(db, [{"id": 1, "folder": "B1", "doc_type": "исповедка"}],
                   client, _cfg(), mode="new", ranges="",
                   stop_event=threading.Event())
    job.start(); job.join(10)
    assert job.status["state"] == "done"
    assert job.status["errors"] == 1
    parsed = json.loads((bd / "index" / "0001.json").read_text(encoding="utf-8"))
    assert parsed["ok"] is False
    assert "network" in parsed["error"]


@pytest.mark.char
def test_encode_image_fail(tmp_path):
    bd = _book_dir(tmp_path, "B1")
    _make_jpeg(bd, "1.jpg")
    db = FakeDB(tmp_path / "books", {1: _book_pages(("1", 1))})
    client = FakeGateway({"ok": True, "text": "{}"},
                          encode_error=RuntimeError("bad image"))
    job = IndexJob(db, [{"id": 1, "folder": "B1", "doc_type": "исповедка"}],
                   client, _cfg(), mode="new", ranges="",
                   stop_event=threading.Event())
    job.start(); job.join(10)
    assert job.status["errors"] == 1
    parsed = json.loads((bd / "index" / "0001.json").read_text(encoding="utf-8"))
    assert parsed["ok"] is False
    assert "картинка" in parsed["error"].lower() or "bad image" in parsed["error"]


# ───────────────────── modes: new / range / force ───────────────────────

@pytest.mark.char
def test_mode_new_only_unindexed(tmp_path):
    """mode=new: страницы без успешной карточки."""
    bd = _book_dir(tmp_path, "B1")
    _make_jpeg(bd, "1.jpg"); _make_jpeg(bd, "2.jpg")
    pages = [
        {"page_id": "1", "image_n": 1, "half": None,
         "file": "pages/1.jpg", "card_ok": 1},          # уже ok
        {"page_id": "2", "image_n": 2, "half": None,
         "file": "pages/2.jpg", "card_ok": 0},          # нужна
    ]
    db = FakeDB(tmp_path / "books", {1: pages})
    client = FakeGateway({"ok": True, "text": '{"a": 1}'})
    job = IndexJob(db, [{"id": 1, "folder": "B1", "doc_type": "исповедка"}],
                   client, _cfg(), mode="new", ranges="",
                   stop_event=threading.Event())
    job.start(); job.join(10)
    assert job.status["total"] == 1
    assert [c["page_id"] for c in client.calls] == ["2"]


@pytest.mark.char
def test_mode_range_subset(tmp_path):
    bd = _book_dir(tmp_path, "B1")
    for n in (1, 2, 3):
        _make_jpeg(bd, f"{n}.jpg")
    pages = _book_pages(("1", 1), ("2", 2), ("3", 3))
    db = FakeDB(tmp_path / "books", {1: pages})
    client = FakeGateway({"ok": True, "text": '{"a": 1}'})
    job = IndexJob(db, [{"id": 1, "folder": "B1", "doc_type": "исповедка"}],
                   client, _cfg(), mode="range", ranges="1-2",
                   stop_event=threading.Event())
    job.start(); job.join(10)
    assert job.status["total"] == 2
    assert [c["page_id"] for c in client.calls] == ["1", "2"]


@pytest.mark.char
def test_mode_force_all(tmp_path):
    bd = _book_dir(tmp_path, "B1")
    for n in (1, 2):
        _make_jpeg(bd, f"{n}.jpg")
    pages = [
        {"page_id": "1", "image_n": 1, "half": None,
         "file": "pages/1.jpg", "card_ok": 1},
        {"page_id": "2", "image_n": 2, "half": None,
         "file": "pages/2.jpg", "card_ok": 1},
    ]
    db = FakeDB(tmp_path / "books", {1: pages})
    client = FakeGateway({"ok": True, "text": '{"a": 1}'})
    job = IndexJob(db, [{"id": 1, "folder": "B1", "doc_type": "исповедка"}],
                   client, _cfg(), mode="force", ranges="",
                   stop_event=threading.Event())
    job.start(); job.join(10)
    assert job.status["total"] == 2


@pytest.mark.char
def test_empty_tasks(tmp_path):
    db = FakeDB(tmp_path / "books", {1: []})
    client = FakeGateway({"ok": True, "text": "{}"})
    job = IndexJob(db, [{"id": 1, "folder": "B1", "doc_type": "исповедка"}],
                   client, _cfg(), mode="new", ranges="",
                   stop_event=threading.Event())
    job.start(); job.join(10)
    assert job.status["state"] == "done"
    assert "нет страниц" in job.status["message"]
    assert client.calls == []


# ─────────────────────── stop + on_finish ──────────────────────────────

@pytest.mark.char
def test_stop_at_start(tmp_path):
    bd = _book_dir(tmp_path, "B1")
    _make_jpeg(bd, "1.jpg")
    db = FakeDB(tmp_path / "books", {1: _book_pages(("1", 1))})
    client = FakeGateway({"ok": True, "text": "{}"})
    stop = threading.Event(); stop.set()
    job = IndexJob(db, [{"id": 1, "folder": "B1", "doc_type": "исповедка"}],
                   client, _cfg(), mode="new", ranges="",
                   stop_event=stop)
    job.start(); job.join(10)
    assert job.status["state"] == "stopped"


@pytest.mark.char
def test_on_finish_called(tmp_path):
    bd = _book_dir(tmp_path, "B1")
    _make_jpeg(bd, "1.jpg")
    db = FakeDB(tmp_path / "books", {1: _book_pages(("1", 1))})
    client = FakeGateway({"ok": True, "text": "{}"})
    called = []
    job = IndexJob(db, [{"id": 1, "folder": "B1", "doc_type": "исповедка"}],
                   client, _cfg(), mode="new", ranges="",
                   stop_event=threading.Event(),
                   on_finish=lambda: called.append(True))
    job.start(); job.join(10)
    assert called == [True]