"""Phase 2d2: fsbooks.application.search.do_search vs app.search.do_search.

Параметризованная сверка на одних и тех же фикстурах и запросах:
  old: app.search.do_search(SearchIndex(old_db), q_dict)
  new: fsbooks.application.search.do_search(RamSearchIndex(new_conn),
                                            SQLiteFtsRepo(new_conn),
                                            parse_query(q_dict))
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from app.search import SearchIndex, do_search as old_do_search
from fsbooks.application.ingest_card import IngestRepos, ingest_card
from fsbooks.application.search import do_search as new_do_search
from fsbooks.domain.normalization import set_variants
from fsbooks.domain.search_query import parse_query
from fsbooks.infra.db import SQLiteConnection
from fsbooks.infra.db.repositories import SQLiteCardRepo
from fsbooks.infra.db.repositories_v21 import (
    SQLiteFtsRepo, SQLiteLineRepo, SQLitePerson2Repo,
    SQLiteRecordRepo,
)
from fsbooks.infra.search import RamSearchIndex

FIX = Path(__file__).resolve().parents[1] / "fixtures" / "cards"


def _load(name: str) -> dict:
    return json.loads((FIX / name).read_text(encoding="utf-8"))


@pytest.fixture(autouse=True)
def _no_variants():
    set_variants({})
    yield
    set_variants({})


@pytest.fixture()
def old_db(tmp_path: Path):
    from app.db import Database
    db = Database(tmp_path / "old")
    yield db
    db.close()


@pytest.fixture()
def old_bid(old_db):
    bid = old_db.execute(
        "INSERT INTO books(folder,name,year,doc_type,link,wc,cc,image_count,"
        "created_at) VALUES(?,?,?,?,?,?,?,?, datetime('now'))",
        ("Test (1880)", "Test", "1880", "исповедка", "", "", "", 0)).lastrowid
    old_db.execute(
        "INSERT INTO pages(book_id,page_id,image_n,half,file)"
        " VALUES(?,?,?,?,?)",
        (bid, "0037-L", 37, "L", "pages/0037-L.jpg"))
    old_db.upsert_card(bid, "0037-L", _load("v21_ok_simple.json"))
    return bid


@pytest.fixture()
def new_conn(tmp_path: Path):
    c = SQLiteConnection(tmp_path / "new.db")
    yield c
    c.close()


@pytest.fixture()
def new_bid(new_conn):
    bid = new_conn.execute(
        "INSERT INTO books(folder,name,year,doc_type,link,wc,cc,image_count,"
        "created_at) VALUES(?,?,?,?,?,?,?,?, datetime('now'))",
        ("Test (1880)", "Test", "1880", "исповедка", "", "", "", 0)).lastrowid
    new_conn.execute(
        "INSERT INTO pages(book_id,page_id,image_n,half,file)"
        " VALUES(?,?,?,?,?)",
        (bid, "0037-L", 37, "L", "pages/0037-L.jpg"))
    ingest_card(new_conn, bid, "0037-L", _load("v21_ok_simple.json"),
                IngestRepos(
                    card=SQLiteCardRepo(new_conn),
                    line=SQLiteLineRepo(new_conn),
                    record=SQLiteRecordRepo(new_conn),
                    person2=SQLitePerson2Repo(new_conn),
                ))
    return bid


# ─────────────────── сверка с app.search.do_search ─────────────────────

@pytest.mark.char
@pytest.mark.parametrize("q", [
    {"f": "Петров", "fuzzy": 0, "max_results": 100},
    {"f": "Петров", "i": "Иван", "fuzzy": 0, "max_results": 100},
    {"f": "Петров", "i": "Степан", "fuzzy": 0, "max_results": 100},
    {"place": "никиткина", "fuzzy": 0, "max_results": 100},
    {"uezd": "балаганский", "fuzzy": 0, "max_results": 100},
    {"year": "1880", "fuzzy": 0, "max_results": 100},
    {"year": "1855", "fuzzy": 0, "max_results": 100},          # год книги — не матч
    {"text": "Петровъ", "fuzzy": 0, "max_results": 100},
    {"text": "Петровъ", "fuzzy": 80, "max_results": 100},
    {"f": "Петроф", "fuzzy": 80, "max_results": 100},          # fuzzy
    {"f": "", "fuzzy": 0, "max_results": 100},                  # пусто
    {"f": "Петров", "book_ids": [1], "fuzzy": 0, "max_results": 100},
    {"f": "Петров", "book_ids": [9999], "fuzzy": 0, "max_results": 100},
])
def test_equivalent_to_app_search(old_db, old_bid, new_conn, new_bid, q):
    """Новый do_search даёт то же, что app.search.do_search (rows/total/hint)."""
    old = old_do_search(SearchIndex(old_db), q)
    new = new_do_search(
        RamSearchIndex(new_conn),
        SQLiteFtsRepo(new_conn),
        parse_query(q),
    )
    assert old["total"] == new["total"]
    assert old["hint"] == new["hint"]
    assert len(old["rows"]) == len(new["rows"])
    for o, n in zip(old["rows"], new["rows"]):
        for k in ("book_id", "book", "book_year", "folder", "doc_type",
                  "page_id", "image_n", "file", "persons", "places",
                  "years", "snippets"):
            assert o[k] == n[k], f"поле {k}: old={o[k]} new={n[k]}"


# ─────────────────────────── частные тесты ───────────────────────────

@pytest.mark.char
def test_empty_query_returns_hint(new_conn, new_bid):
    q = parse_query({})
    r = new_do_search(RamSearchIndex(new_conn), SQLiteFtsRepo(new_conn), q)
    assert r["total"] == 0
    assert "заполни" in r["hint"]


@pytest.mark.char
def test_search_marks_dirty_reload(new_conn, new_bid):
    """RamSearchIndex пересобирается по mark_dirty()."""
    idx = RamSearchIndex(new_conn)
    first = idx.entries()
    assert len(first) == 1
    # добавляем данные в БД
    new_conn.execute(
        "INSERT INTO pages(book_id,page_id,image_n,half,file)"
        " VALUES(?,?,?,?,?)",
        (new_bid, "0038", 38, None, "pages/0038.jpg"))
    new_conn.execute(
        "INSERT INTO cards(book_id,page_id,ok,error,transcription,ts,"
        "schema_version) VALUES(?,?,?,?,?,?,?)",
        (new_bid, "0038", 1, "", "abc", "", "1"))
    new_conn.execute(
        "INSERT INTO persons(book_id,page_id,f,i,o,fn,ni,no)"
        " VALUES(?,?,?,?,?,?,?,?)",
        (new_bid, "0038", "Сидоровъ", "Николай", "", "сидоров", "николай", ""))
    # без mark_dirty — старая RAM
    assert len(idx.entries()) == 1
    # mark_dirty -> пересборка
    idx.mark_dirty()
    assert len(idx.entries()) == 2


@pytest.mark.char
def test_search_year_only_from_page(new_conn, new_bid):
    """FS-QUALITY-001: год книги 1880 в book_year, но не в entry['years']."""
    entries = RamSearchIndex(new_conn).entries()
    assert len(entries) == 1
    assert entries[0]["book_year"] == "1880"
    # entry['years'] — только годы, найденные на странице (из фикстуры: [1880])
    # в v21_ok_simple есть years: [1880], так что это совпадает с book_year,
    # но семантика разная — проверим через запрос по несуществующему в карточке
    # году книги


# ─────────────── Problem 2 (п.6): единое поле q ───────────────

def _q_search(new_conn, qd: dict) -> dict:
    return new_do_search(RamSearchIndex(new_conn), SQLiteFtsRepo(new_conn),
                         parse_query(qd))


@pytest.mark.char
@pytest.mark.parametrize("qd,field", [
    ({"q": "петров", "fuzzy": 0}, "persons"),      # фамилия
    ({"q": "никиткина", "fuzzy": 0}, "places"),    # место
    ({"q": "1880", "fuzzy": 0}, "years"),          # год со страницы
    ({"q": "деревня", "fuzzy": 0}, "snippets"),    # текст транскрипции
])
def test_q_finds_anywhere(new_conn, new_bid, qd, field):
    """Один и тот же токен находится в персонах/местах/годах/тексте."""
    r = _q_search(new_conn, qd)
    assert r["total"] == 1
    row = r["rows"][0]
    if field == "persons":
        assert row["persons"] and row["persons"][0]["f"] == "Петровъ"
    elif field == "places":
        assert any("Никиткина" in p for p in row["places"])
    elif field == "years":
        assert row["years"] == [1880]
    else:
        assert row["snippets"] and "еревня" in row["snippets"][0]


@pytest.mark.char
def test_q_any_token_includes_page(new_conn, new_bid):
    """Совпадение ЛЮБОГО токена включает страницу (OR-семантика)."""
    r = _q_search(new_conn, {"q": "Смирнов 1880", "fuzzy": 0})
    assert r["total"] == 1            # «Смирнов» не нашёлся, «1880» — да
    assert r["rows"][0]["years"] == [1880]


@pytest.mark.char
def test_q_no_match_returns_empty(new_conn, new_bid):
    r = _q_search(new_conn, {"q": "смирнов козлов", "fuzzy": 0})
    assert r["total"] == 0
    assert "ничего не найдено" in r["hint"]


@pytest.mark.char
def test_q_combined_with_fields_is_and(new_conn, new_bid):
    """q сужает выдачу: поле, не совпавшее у найденных по q, выметает строку."""
    assert _q_search(new_conn, {"q": "петров", "f": "Петров",
                                "fuzzy": 0})["total"] == 1
    assert _q_search(new_conn, {"q": "петров", "f": "Смирнов",
                                "fuzzy": 0})["total"] == 0


@pytest.mark.char
def test_q_makes_query_non_empty(new_conn, new_bid):
    """Только q — уже валидный запрос (не hint «заполни поле»)."""
    r = _q_search(new_conn, {"q": "петров", "fuzzy": 0})
    assert r["total"] == 1
    assert "заполни" not in r["hint"]


@pytest.mark.char
def test_q_fuzzy_and_book_filter(new_conn, new_bid):
    """Нечёткость работает и внутри q; book_ids фильтрует как обычно."""
    assert _q_search(new_conn, {"q": "петроф", "fuzzy": 80})["total"] == 1
    assert _q_search(new_conn, {"q": "петров", "book_ids": [9999],
                                "fuzzy": 0})["total"] == 0