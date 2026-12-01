"""Characterization: app/db.py::_ingest_card для v1 / v2.1 / failed.

Фиксируем ТОЧНЫЕ счётчики строк/флагов/приоритетов. Любое расхождение
после refactor — сигнал, что смысл поменялся.
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest

FIX = Path(__file__).resolve().parents[1] / "fixtures" / "cards"


def _load(name: str) -> dict:
    return json.loads((FIX / name).read_text(encoding="utf-8"))


def _seed_book(db, folder="Test (1880)"):
    db.execute(
        "INSERT INTO books(folder,name,year,doc_type,link,wc,cc,image_count,created_at)"
        " VALUES(?,?,?,?,?,?,?,?, datetime('now'))",
        (folder, "Test", "1880", "исповедка", "", "", "", 0))
    return db.query("SELECT id FROM books WHERE folder=?", (folder,))[0]["id"]


@pytest.mark.char
def test_ingest_v1_ok(tmp_db):
    card = _load("v1_ok_simple.json")
    bid = _seed_book(tmp_db)
    tmp_db.upsert_card(bid, "0001", card)

    cards = tmp_db.query("SELECT * FROM cards")
    assert len(cards) == 1
    assert cards[0]["ok"] == 1
    assert cards[0]["schema_version"] == "1"

    persons = tmp_db.query("SELECT * FROM persons ORDER BY rowid")
    assert len(persons) == 3
    assert persons[0]["f"] == "Петровъ"
    assert persons[0]["fn"] == "петров"
    assert persons[1]["i"] == "Марія"
    assert persons[1]["ni"] == "мария"
    assert persons[2]["f"] == ""

    places = tmp_db.query("SELECT * FROM places ORDER BY kind")
    assert {(p["kind"], p["value"]) for p in places} == {
        ("gubernia", "Иркутская"),
        ("settlement", "д. Нижняя Никиткина"),
        ("uezd", "Балаганский"),
    }

    years = tmp_db.query("SELECT value FROM years_v ORDER BY value")
    assert [y["value"] for y in years] == [1880, 1881]

    assert tmp_db.query("SELECT COUNT(*) c FROM lines")[0]["c"] == 0
    # v6.2.0 (UI-REM-1): review_queue не пишется — раздел «Проверка» удалён


@pytest.mark.char
def test_ingest_v1_failed_card(tmp_db):
    card = _load("v1_failed_real.json")
    bid = _seed_book(tmp_db)
    tmp_db.upsert_card(bid, "1", card)

    cards = tmp_db.query("SELECT * FROM cards")
    assert len(cards) == 1
    assert cards[0]["ok"] == 0
    assert cards[0]["error"].startswith("HTTPSConnectionPool")
    assert tmp_db.query("SELECT COUNT(*) c FROM persons")[0]["c"] == 0


@pytest.mark.char
def test_ingest_v21_ok(tmp_db):
    card = _load("v21_ok_simple.json")
    bid = _seed_book(tmp_db)
    tmp_db.upsert_card(bid, "0037-L", card)

    card_row = tmp_db.query("SELECT * FROM cards")[0]
    assert card_row["ok"] == 1
    assert card_row["schema_version"] == "2.1"

    lines = tmp_db.query("SELECT * FROM lines ORDER BY line_n")
    assert len(lines) == 3
    assert lines[2]["flag"] == 1
    assert "уверенность" in lines[2]["flag_reasons"]
    assert lines[0]["text_n"] == "деревня нижняя никиткина"

    records = tmp_db.query("SELECT * FROM records")
    assert len(records) == 1
    assert records[0]["rec_n"] == 1
    assert records[0]["household_no"] == "1"
    assert records[0]["flag"] == 1
    assert json.loads(records[0]["source_lines"]) == [1, 2, 3]

    persons2 = tmp_db.query("SELECT * FROM persons2 ORDER BY pos")
    assert len(persons2) == 2
    assert persons2[0]["age"] == 45 and persons2[0]["age_prev"] == 44
    assert persons2[1]["relation"] == "сын"

    assert tmp_db.query("SELECT COUNT(*) c FROM persons")[0]["c"] == 2
    assert tmp_db.query("SELECT COUNT(*) c FROM places")[0]["c"] == 1
    assert tmp_db.query("SELECT COUNT(*) c FROM years_v")[0]["c"] == 1
    assert tmp_db.query("SELECT COUNT(*) c FROM fts_lines")[0]["c"] == 3


@pytest.mark.char
def test_ingest_v21_idempotent(tmp_db):
    card = _load("v21_ok_simple.json")
    bid = _seed_book(tmp_db)
    tmp_db.upsert_card(bid, "0037-L", card)
    tmp_db.upsert_card(bid, "0037-L", card)

    assert tmp_db.query("SELECT COUNT(*) c FROM cards")[0]["c"] == 1
    assert tmp_db.query("SELECT COUNT(*) c FROM lines")[0]["c"] == 3
    assert tmp_db.query("SELECT COUNT(*) c FROM records")[0]["c"] == 1

# v6.2.0 (UI-REM-1): test_ingest_v21_review_queue удалён — очередь проверки
# больше не пишется (раздел «Проверка» удалён из UI/API)

# ──────────────── v4 (пакет 4.0.0): карточка движка Surya+TrOCR ──────────

@pytest.mark.char
def test_ingest_v4_surya_card(tmp_db):
    """Карточка v4 (schema 3, Surya 0.13.1 + TrOCR-cyr) ингестится как v2.1:
    строки/записи/люди/места/FTS5/флаги — без правок бекенда."""
    card = _load("v4_surya.json")
    bid = _seed_book(tmp_db)
    tmp_db.upsert_card(bid, "0005-R", card)

    card_row = tmp_db.query("SELECT * FROM cards")[0]
    assert card_row["ok"] == 1
    assert card_row["schema_version"] == "3"

    lines = tmp_db.query("SELECT * FROM lines ORDER BY line_n")
    assert len(lines) == 3
    # conf = None (surya 0.13.1 его не отдаёт) — строка живёт
    assert lines[0]["text"] == "село Спасское"
    assert lines[0]["text_n"] == "село спасское"
    # строка 3: расхождение 0.42 > 0.3 → флаг
    assert lines[2]["flag"] == 1
    assert "расхождение" in lines[2]["flag_reasons"]

    records = tmp_db.query("SELECT * FROM records")
    assert len(records) == 1
    assert records[0]["settlement"] == "село Спасское"

    persons2 = tmp_db.query("SELECT * FROM persons2 ORDER BY pos")
    assert len(persons2) == 2
    assert persons2[0]["i"] == "Степанъ"
    assert persons2[0]["ni"] == "степан"
    assert persons2[1]["relation"] == "жена"

    # нормализация имён: Офросинья без ё → офросиня
    assert persons2[1]["ni"] == "офросинья"

    assert tmp_db.query("SELECT COUNT(*) c FROM persons")[0]["c"] == 2
    assert tmp_db.query("SELECT COUNT(*) c FROM places")[0]["c"] == 1
    assert tmp_db.query("SELECT COUNT(*) c FROM fts_lines")[0]["c"] == 3
    # v6.2.0: строка 3 (disag 0.42 > 0.35) — hard → флаг В САМОЙ СТРОКЕ
    # (очередь проверки удалена, флаг строки — индикатор качества)
    line3 = tmp_db.query(
        "SELECT flag, flag_reasons FROM lines WHERE line_n=3")[0]
    assert line3["flag"] == 1
    assert "расхождение" in (line3["flag_reasons"] or "")


@pytest.mark.char
def test_ingest_v4_surya_idempotent(tmp_db):
    card = _load("v4_surya.json")
    bid = _seed_book(tmp_db)
    tmp_db.upsert_card(bid, "0005-R", card)
    tmp_db.upsert_card(bid, "0005-R", card)
    assert tmp_db.query("SELECT COUNT(*) c FROM lines")[0]["c"] == 3