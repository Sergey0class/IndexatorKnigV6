"""Characterization: app/db.py::sync_from_disk (база = зеркало диска)."""
from __future__ import annotations

import json
from pathlib import Path

import pytest


def _write_book(books_dir: Path, folder: str, cards: dict, pages: list[str]) -> Path:
    bd = books_dir / folder
    (bd / "images").mkdir(parents=True)
    (bd / "pages").mkdir()
    (bd / "index").mkdir()
    manifest = {
        "name": folder.split(" (")[0],
        "year": "1880",
        "doc_type": "исповедка",
        "link": "", "wc": "W", "cc": "C",
        "arks": ["a1", "a2", "a3"],
        "image_count": 3,
        "images": {
            str(i + 1): {"file": f"images/{i+1:04d}.jpg",
                          "sha256": "0", "size": 1, "status": "ok"}
            for i in range(3)
        },
    }
    (bd / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    for p in pages:
        (bd / "pages" / p).write_bytes(b"")
    for pid, card in cards.items():
        (bd / "index" / f"{pid}.json").write_text(
            json.dumps(card), encoding="utf-8")
    return bd


def _v21() -> dict:
    return json.loads(
        (Path(__file__).resolve().parents[1] / "fixtures" / "cards"
         / "v21_ok_simple.json").read_text(encoding="utf-8"))


@pytest.mark.char
def test_sync_v21_card(tmp_db):
    _write_book(tmp_db.books_dir, "Test (1880)",
                cards={"0037-L": _v21()}, pages=["0037-L.jpg"])
    stats = tmp_db.sync_from_disk()
    assert stats["books"] == 1
    assert stats["images"] == 3
    assert stats["pages"] == 1
    assert stats["cards"] == 1
    assert stats["cards_v21"] == 1
    assert stats["errors"] == 0
    assert stats["lines"] == 3
    assert stats["records"] == 1
    # v6.2.0 (UI-REM-1): review_queue не пишется — статистики review нет


@pytest.mark.char
def test_sync_resolves_legacy_and_padded_duplicate(tmp_db):
    """FS-BUG-006: одна страница — одна карточка, даже если на диске
    лежат оба имени (0037-L.json и 37-L.json)."""
    card = _v21()
    bd = _write_book(tmp_db.books_dir, "Test (1880)",
                     cards={}, pages=["0037-L.jpg"])
    (bd / "index" / "0037-L.json").write_text(json.dumps(card), encoding="utf-8")
    (bd / "index" / "37-L.json").write_text(json.dumps(card), encoding="utf-8")
    stats = tmp_db.sync_from_disk()
    assert stats["cards"] == 1
    assert tmp_db.query("SELECT COUNT(*) c FROM lines")[0]["c"] == 3


# v6.2.0 (UI-REM-1): test_sync_resolved_review_survives_rebuild удалён —
# очередь проверки не пишется и не восстанавливается (раздел «Проверка»
# удалён из UI/API; таблица review_queue в схеме — архив боевых данных)