"""Characterization: app/search.py::do_search на собранной БД.

Фиксируем: Ф/И/О, места, годы ТОЛЬКО со страницы (FS-QUALITY-001),
полнотекстовый поиск по строкам v2.1.
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from app.search import SearchIndex, do_search

FIX = Path(__file__).resolve().parents[1] / "fixtures" / "cards"


def _seed(tmp_db, book_year="1880"):
    tmp_db.execute(
        "INSERT INTO books(folder,name,year,doc_type,link,wc,cc,image_count,created_at)"
        " VALUES(?,?,?,?,?,?,?,?, datetime('now'))",
        ("Test (1880)", "Test", book_year, "исповедка", "", "", "", 0))
    bid = tmp_db.query("SELECT id FROM books")[0]["id"]
    tmp_db.execute(
        "INSERT INTO pages(book_id,page_id,image_n,half,file) VALUES(?,?,?,?,?)",
        (bid, "0037-L", 37, "L", "pages/0037-L.jpg"))
    card = json.loads((FIX / "v21_ok_simple.json").read_text(encoding="utf-8"))
    tmp_db.upsert_card(bid, "0037-L", card)
    return bid


def _search(tmp_db, **q):
    q.setdefault("fuzzy", 0)
    q.setdefault("max_results", 100)
    return do_search(SearchIndex(tmp_db), q)


@pytest.mark.char
def test_search_by_fio(tmp_db):
    _seed(tmp_db)
    r = _search(tmp_db, f="Петров")
    assert r["total"] == 1
    assert r["rows"][0]["page_id"] == "0037-L"
    assert {p["f"] for p in r["rows"][0]["persons"]} == {"Петровъ"}


@pytest.mark.char
def test_search_fio_all_parts_same_person(tmp_db):
    _seed(tmp_db)
    assert _search(tmp_db, f="Петров", i="Иван")["total"] == 1
    assert _search(tmp_db, f="Петров", i="Степан")["total"] == 0


@pytest.mark.char
def test_search_place(tmp_db):
    _seed(tmp_db)
    assert _search(tmp_db, place="никиткина")["total"] == 1


@pytest.mark.char
def test_search_year_from_page_only(tmp_db):
    """FS-QUALITY-001: год книги НЕ матчится — только годы со страницы."""
    _seed(tmp_db, book_year="1855")
    assert _search(tmp_db, year="1880")["total"] == 1
    assert _search(tmp_db, year="1855")["total"] == 0


@pytest.mark.char
def test_search_text_via_fts(tmp_db):
    _seed(tmp_db)
    r = _search(tmp_db, text="Петровъ")
    assert r["total"] == 1
    assert any("Петровъ" in s for s in r["rows"][0]["snippets"])


@pytest.mark.char
def test_search_empty_query_returns_hint(tmp_db):
    _seed(tmp_db)
    r = _search(tmp_db, f="")
    assert r["total"] == 0
    assert "заполни" in r["hint"]


@pytest.mark.char
def test_search_book_ids_filter(tmp_db):
    _seed(tmp_db)
    assert _search(tmp_db, f="Петров", book_ids=[9999])["total"] == 0
    bid = tmp_db.query("SELECT id FROM books")[0]["id"]
    assert _search(tmp_db, f="Петров", book_ids=[bid])["total"] == 1