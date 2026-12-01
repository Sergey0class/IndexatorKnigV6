# -*- coding: utf-8 -*-
"""v6.3.1 (K-TEL-008, Г-4): телеметрия поиска — реальные запросы.

  • непустой запрос → event search с полями запроса/выдачи/временем;
  • пустой запрос → событие тоже пишется (rows=0);
  • no-op без init — поиск не пишет и не падает.
"""
from __future__ import annotations

import json

import pytest

from fsbooks.application.ingest_card import IngestRepos, ingest_card
from fsbooks.application.search import do_search
from fsbooks.domain.normalization import set_variants
from fsbooks.domain.search_query import parse_query
from fsbooks.infra import telemetry
from fsbooks.infra.db import SQLiteConnection
from fsbooks.infra.db.repositories import SQLiteCardRepo
from fsbooks.infra.db.repositories_v21 import (
    SQLiteFtsRepo, SQLiteLineRepo, SQLitePerson2Repo, SQLiteRecordRepo,
)
from fsbooks.infra.search import RamSearchIndex

FIX = Path = __import__("pathlib").Path(
    __file__).resolve().parents[1] / "fixtures" / "cards"


@pytest.fixture(autouse=True)
def _no_variants():
    set_variants({})
    yield
    set_variants({})


@pytest.fixture(autouse=True)
def _isolate(tmp_path, monkeypatch):
    monkeypatch.delenv("TELEMETRY_DIR", raising=False)
    monkeypatch.delenv("TELEMETRY_MAX_BYTES", raising=False)
    telemetry.reset_for_tests()
    telemetry.init(tmp_path / "tel")
    yield
    telemetry.reset_for_tests()


@pytest.fixture()
def conn(tmp_path):
    c = SQLiteConnection(tmp_path / "s.db")
    card = json.loads((FIX / "v21_ok_simple.json").read_text(
        encoding="utf-8"))
    bid = c.execute(
        "INSERT INTO books(folder,name,year,doc_type,link,wc,cc,image_count,"
        "created_at) VALUES(?,?,?,?,?,?,?,?, datetime('now'))",
        ("Test (1880)", "Test", "1880", "исповедка", "", "", "", 0)).lastrowid
    c.execute("INSERT INTO pages(book_id,page_id,image_n,half,file)"
              " VALUES(?,?,?,?,?)",
              (bid, "0037-L", 37, "L", "pages/0037-L.jpg"))
    ingest_card(c, bid, "0037-L", card,
                IngestRepos(card=SQLiteCardRepo(c),
                            line=SQLiteLineRepo(c),
                            record=SQLiteRecordRepo(c),
                            person2=SQLitePerson2Repo(c)))
    yield c
    c.close()


def _events(tmp_path):
    p = tmp_path / "tel" / "search_telemetry.jsonl"
    if not p.exists():
        return []
    return [json.loads(x) for x in
            p.read_text(encoding="utf-8").strip().splitlines() if x]


def _do(conn, q):
    return do_search(RamSearchIndex(conn), SQLiteFtsRepo(conn),
                     parse_query(q))


def test_search_event_hit(tmp_path, conn):
    res = _do(conn, {"f": "Петров", "fuzzy": 0, "max_results": 100})
    assert res["total"] == 1
    ev = _events(tmp_path)
    assert len(ev) == 1
    e = ev[0]
    assert e["event"] == "search"
    assert e["f"] == "петров"
    assert e["fuzzy"] == 0
    assert e["rows"] == 1
    assert e["hits"] >= 1
    assert e["elapsed_ms"] >= 0


def test_search_event_miss(tmp_path, conn):
    res = _do(conn, {"f": "НиктоТакой", "fuzzy": 0, "max_results": 100})
    assert res["total"] == 0
    e = _events(tmp_path)[0]
    assert e["rows"] == 0 and e["hits"] == 0


def test_empty_query_still_logged(tmp_path, conn):
    res = _do(conn, {"f": "", "fuzzy": 0, "max_results": 100})
    assert res["total"] == 0
    e = _events(tmp_path)[0]
    assert e["event"] == "search"
    assert e["rows"] == 0


def test_fields_logged(tmp_path, conn):
    _do(conn, {"q": "петров", "year": "1880", "fuzzy": 75,
               "max_results": 100})
    e = _events(tmp_path)[0]
    assert e["q"] == "петров"
    assert e["years"] == [1880]
    assert e["fuzzy"] == 75


def test_noop_without_init(tmp_path, conn, monkeypatch):
    monkeypatch.delenv("TELEMETRY_DIR", raising=False)
    telemetry.reset_for_tests()
    res = _do(conn, {"f": "Петров", "fuzzy": 0, "max_results": 100})
    assert res["total"] == 1
    assert _events(tmp_path) == []
