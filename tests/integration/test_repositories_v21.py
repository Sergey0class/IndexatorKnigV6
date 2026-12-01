"""Интеграционные тесты репозиториев v2.1 (Phase 2b2).

Семантика 1:1 с app/db.py (characterization):
  • LineRepo: FS-BUG-003 (FTS удаляется до lines);
  • FtsRepo: LIKE fallback (FS-OPT-005), book_ids до LIMIT (FS-BUG-004).

v6.2.0 (UI-REM-1): тесты ReviewRepo удалены — репозиторий и протокол
удалены вместе с разделом «Проверка» (очередь ручной проверки).
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from fsbooks.domain.card import Person2, RawLine, Record
from fsbooks.domain.normalization import set_variants
from fsbooks.infra.db import SQLiteConnection
from fsbooks.infra.db.repositories import SQLiteBookRepo
from fsbooks.infra.db.repositories_v21 import (
    SQLiteFtsRepo, SQLiteLineRepo, SQLitePerson2Repo,
    SQLiteRecordRepo,
)
from fsbooks.ports.repositories_v21 import (
    FtsRepo as FtsProto, LineRepo as LineProto,
    Person2Repo as Person2Proto, RecordRepo as RecordProto,
)


@pytest.fixture(autouse=True)
def _no_variants():
    set_variants({})
    yield
    set_variants({})


@pytest.fixture()
def conn(tmp_path: Path):
    c = SQLiteConnection(tmp_path / "test.db")
    yield c
    c.close()


@pytest.fixture()
def book_id(conn) -> int:
    return SQLiteBookRepo(conn).upsert(
        folder="T (1880)", name="T", year="1880", doc_type="исповедка",
        link="", wc="W", cc="C", image_count=3)


# ─────────────────────────── Protocol ────────────────────────────────────

@pytest.mark.char
def test_implementations_satisfy_protocols(conn):
    assert isinstance(SQLiteLineRepo(conn), LineProto)
    assert isinstance(SQLiteRecordRepo(conn), RecordProto)
    assert isinstance(SQLitePerson2Repo(conn), Person2Proto)
    assert isinstance(SQLiteFtsRepo(conn), FtsProto)


# ───────────────────────────── LineRepo ─────────────────────────────────

def _line(n=1, text="abc", conf=0.9, disagree=0.05, flag=False,
          reasons=None):
    return RawLine(n=n, text=text, conf=conf, disagreement=disagree,
                   flag=flag, flag_reasons=reasons or [])


@pytest.mark.char
def test_line_bulk_insert_and_list(conn, book_id):
    repo = SQLiteLineRepo(conn)
    lines = [
        _line(1, "деревня Нижняя Никиткина"),
        _line(2, "Иванъ Петровъ 45", conf=0.4, disagree=0.5, flag=True,
              reasons=["уверенность 0.40 < 0.6"]),
    ]
    n = repo.bulk_insert(book_id, "0001", lines)
    assert n == 2
    got = repo.list_by_page(book_id, "0001")
    assert len(got) == 2
    assert got[1]["flag"] == 1
    assert got[1]["flag_reasons"] == ["уверенность 0.40 < 0.6"]


@pytest.mark.char
def test_line_empty_text_no_fts(conn, book_id):
    """Пустой text — fts_lines НЕ вставляется (как _ingest_card)."""
    repo = SQLiteLineRepo(conn)
    repo.bulk_insert(book_id, "0001", [_line(1, text="")])
    n_fts = conn.query("SELECT COUNT(*) c FROM fts_lines")[0]["c"]
    assert n_fts == 0
    n_lines = conn.query("SELECT COUNT(*) c FROM lines")[0]["c"]
    assert n_lines == 1


@pytest.mark.char
def test_line_fts_inserted(conn, book_id):
    repo = SQLiteLineRepo(conn)
    repo.bulk_insert(book_id, "0001", [_line(1, text="Петровъ")])
    rows = conn.query("SELECT text_n FROM fts_lines")
    assert len(rows) == 1
    assert rows[0]["text_n"] == "петров"


@pytest.mark.char
def test_line_delete_by_page_clears_fts_first(conn, book_id):
    """FS-BUG-003: FTS удалён ДО lines (не остаётся orphan)."""
    repo = SQLiteLineRepo(conn)
    repo.bulk_insert(book_id, "0001", [_line(1, "a"), _line(2, "b")])
    repo.delete_by_page(book_id, "0001")
    assert conn.query("SELECT COUNT(*) c FROM fts_lines")[0]["c"] == 0
    assert conn.query("SELECT COUNT(*) c FROM lines")[0]["c"] == 0


@pytest.mark.char
def test_line_bbox_json_roundtrip(conn, book_id):
    repo = SQLiteLineRepo(conn)
    ln = RawLine(n=1, text="abc", bbox_norm=[0.1, 0.2, 0.9, 0.25])
    repo.bulk_insert(book_id, "0001", [ln])
    got = repo.list_by_page(book_id, "0001")
    assert got[0]["bbox"] == [0.1, 0.2, 0.9, 0.25]


@pytest.mark.char
def test_line_count_by_book(conn, book_id):
    repo = SQLiteLineRepo(conn)
    repo.bulk_insert(book_id, "0001", [_line(1, "a"), _line(2, "b")])
    repo.bulk_insert(book_id, "0002",
                     [_line(1, "c", flag=True, reasons=["x"])])
    assert repo.count_by_book(book_id) == 3
    assert repo.count_flagged_by_book(book_id) == 1


# ──────────────────────────── RecordRepo ────────────────────────────────

@pytest.mark.char
def test_record_bulk_insert_and_list(conn, book_id):
    repo = SQLiteRecordRepo(conn)
    rec = Record(n=1, household_no="1", settlement="д. X",
                 source_lines=[1, 2, 3],
                 persons=[Person2(f="A"), Person2(f="B")])
    assert repo.bulk_insert(book_id, "0001", [rec]) == 1
    got = repo.list_by_page(book_id, "0001")
    assert len(got) == 1
    assert got[0]["source_lines"] == [1, 2, 3]
    assert got[0]["household_no"] == "1"


@pytest.mark.char
def test_record_delete_by_page(conn, book_id):
    repo = SQLiteRecordRepo(conn)
    repo.bulk_insert(book_id, "0001", [Record(n=1, source_lines=[1])])
    repo.delete_by_page(book_id, "0001")
    assert repo.list_by_page(book_id, "0001") == []


@pytest.mark.char
def test_record_count(conn, book_id):
    repo = SQLiteRecordRepo(conn)
    repo.bulk_insert(book_id, "0001",
                     [Record(n=1, source_lines=[1]),
                      Record(n=2, source_lines=[2])])
    assert repo.count_by_book(book_id) == 2


# ──────────────────────────── Person2Repo ──────────────────────────────

@pytest.mark.char
def test_person2_bulk_insert_and_list(conn, book_id):
    """Публичный list_by_page НЕ возвращает fn/ni/no (контракт app.db.page_detail):
    эти поля — внутренние для поиска, не для отображения."""
    repo = SQLitePerson2Repo(conn)
    persons = [
        Person2(f="Петровъ", i="Иванъ", o="Степановъ",
                age=45, age_prev=44, relation="глава", source_lines=[2]),
        Person2(f="Петровъ", i="Пётръ", o="Ивановъ",
                age=20, age_prev=19, relation="сын", source_lines=[3]),
    ]
    assert repo.bulk_insert(book_id, "0001", 1, persons) == 2
    got = repo.list_by_page(book_id, "0001")
    assert len(got) == 2
    assert got[0]["f"] == "Петровъ"
    assert got[0]["i"] == "Иванъ"
    assert got[0]["age"] == 45
    assert got[0]["relation"] == "глава"
    assert got[1]["source_lines"] == [3]
    assert got[1]["flag"] == 0
    # fn/ni — внутренние, в list_by_page их нет
    assert "fn" not in got[0]
    assert "ni" not in got[0]


@pytest.mark.char
def test_person2_normalization_stored(conn, book_id):
    """fn/ni/no записаны в БД (для поиска), но через прямой SQL.

    list_by_page их не возвращает — это публичный контракт; здесь проверяем
    факт записи нормализованных полей, не ломая API.
    """
    repo = SQLitePerson2Repo(conn)
    repo.bulk_insert(book_id, "0001", 1,
                     [Person2(f="Петровъ", i="Иванъ", o="Степановъ",
                              source_lines=[1])])
    rows = conn.query(
        "SELECT fn, ni, no FROM persons2 WHERE book_id=? AND page_id=?",
        (book_id, "0001"))
    assert rows[0]["fn"] == "петров"
    assert rows[0]["ni"] == "иван"
    assert rows[0]["no"] == "степанов"


@pytest.mark.char
def test_person2_no_source_lines_flagged(conn, book_id):
    """K-QUALITY-002: person без source_lines -> flag=1."""
    repo = SQLitePerson2Repo(conn)
    repo.bulk_insert(book_id, "0001", 1,
                     [Person2(f="A", source_lines=[])])
    got = repo.list_by_page(book_id, "0001")
    assert got[0]["flag"] == 1


@pytest.mark.char
def test_person2_delete_by_page(conn, book_id):
    repo = SQLitePerson2Repo(conn)
    repo.bulk_insert(book_id, "0001", 1, [Person2(f="A", source_lines=[1])])
    repo.delete_by_page(book_id, "0001")
    assert repo.list_by_page(book_id, "0001") == []


# v6.2.0 (UI-REM-1): блок тестов ReviewRepo удалён — репозиторий очереди
# проверки больше не существует (раздел «Проверка» удалён из UI/API).


# ───────────────────────────── FtsRepo ─────────────────────────────────

@pytest.mark.char
def test_fts_search_basic(conn, book_id):
    lines = SQLiteLineRepo(conn)
    lines.bulk_insert(book_id, "0001",
                      [_line(1, "Иванъ Петровъ 45"),
                       _line(2, "Марія Иванова")])
    fts = SQLiteFtsRepo(conn)
    got = fts.search("петров", book_ids=None)
    assert len(got) == 1
    assert got[0]["line_n"] == 1
    assert "Петровъ" in got[0]["text"]


@pytest.mark.char
def test_fts_search_returns_empty_for_empty_query(conn, book_id):
    SQLiteLineRepo(conn).bulk_insert(book_id, "0001", [_line(1, "abc")])
    assert SQLiteFtsRepo(conn).search("", book_ids=None) == []
    assert SQLiteFtsRepo(conn).search("   ", book_ids=None) == []


@pytest.mark.char
def test_fts_search_book_ids_filter(conn, book_id):
    """FS-BUG-004: фильтр book_ids работает до LIMIT (не после)."""
    other = SQLiteBookRepo(conn).upsert(
        folder="Other (1850)", name="O", year="1850", doc_type="метрика",
        link="", wc="W", cc="C", image_count=1)
    lines = SQLiteLineRepo(conn)
    lines.bulk_insert(book_id, "0001", [_line(1, "Петровъ")])
    lines.bulk_insert(other, "0001", [_line(1, "Петровъ")])
    fts = SQLiteFtsRepo(conn)
    # без фильтра — оба
    assert len(fts.search("петров", book_ids=None)) == 2
    # с фильтром — только нужная книга
    got = fts.search("петров", book_ids=[other])
    assert len(got) == 1
    assert got[0]["book_id"] == other


@pytest.mark.char
def test_fts_search_like_fallback(conn, book_id):
    """FS-OPT-005: LIKE-fallback при пустом FTS (подстрочный поиск)."""
    SQLiteLineRepo(conn).bulk_insert(book_id, "0001",
                                      [_line(1, "НижняяНикиткина")])
    fts = SQLiteFtsRepo(conn)
    # FTS5 ищет токены по границам; "никиткина" без пробела в тексте
    # -> FTS5 не найдёт (нужна граница токена), LIKE найдёт
    got = fts.search("никиткина", book_ids=None)
    assert len(got) == 1