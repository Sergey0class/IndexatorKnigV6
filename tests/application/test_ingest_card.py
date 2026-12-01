"""Phase 2c: ingest_card vs app.db::_ingest_card — сверка поведения.

Ключевой класс тестов: parametrized фикстуры (v1_ok_simple, v1_failed_real,
v21_ok_simple) прогоняются через СТАРУЮ (app.db.Database) и НОВУЮ
(fsbooks.application.ingest_card) реализации в РАЗНЫХ БД, затем сравниваются
все таблицы. Совпадение = контракт сохранён.
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from fsbooks.application.ingest_card import (
    IngestRepos, IngestResult, ingest_card,
)
from fsbooks.domain.normalization import set_variants
from fsbooks.domain.review_policy import ReviewPolicy
from fsbooks.infra.db import SQLiteConnection
from fsbooks.infra.db.repositories import SQLiteCardRepo
from fsbooks.infra.db.repositories_v21 import (
    SQLiteLineRepo, SQLitePerson2Repo, SQLiteRecordRepo,
)

FIX = Path(__file__).resolve().parents[1] / "fixtures" / "cards"


def _load(name: str) -> dict:
    return json.loads((FIX / name).read_text(encoding="utf-8"))


@pytest.fixture(autouse=True)
def _no_variants():
    set_variants({})
    yield
    set_variants({})


# ───────────────────────────── fixtures ─────────────────────────────────

@pytest.fixture()
def new_conn(tmp_path: Path):
    c = SQLiteConnection(tmp_path / "new.db")
    yield c
    c.close()


@pytest.fixture()
def new_repos(new_conn):
    return IngestRepos(
        card=SQLiteCardRepo(new_conn),
        line=SQLiteLineRepo(new_conn),
        record=SQLiteRecordRepo(new_conn),
        person2=SQLitePerson2Repo(new_conn),
    )

# v6.2.0 (UI-REM-1): очередь проверки удалена — IngestRepos без review,
# review_queue не пишется и не сверяется (таблица в схеме — архив боевой базы)


@pytest.fixture()
def new_bid(new_conn) -> int:
    cur = new_conn.execute(
        "INSERT INTO books(folder, name, year, doc_type, link, wc, cc,"
        " image_count, created_at)"
        " VALUES('T (1880)', 'T', '1880', 'исповедка', '', '', '', 0,"
        " datetime('now'))")
    return int(cur.lastrowid)


@pytest.fixture()
def old_db(tmp_path: Path):
    from app.db import Database
    db = Database(tmp_path / "old")
    yield db
    db.close()


@pytest.fixture()
def old_bid(old_db) -> int:
    return old_db.execute(
        "INSERT INTO books(folder,name,year,doc_type,link,wc,cc,image_count,"
        "created_at) VALUES(?,?,?,?,?,?,?,?, datetime('now'))",
        ("T (1880)", "T", "1880", "исповедка", "", "", "", 0)).lastrowid


# ──────────────────── сверка по всем таблицам ──────────────────────────

def _dump(conn_like, book_id: int) -> dict:
    """Снимок всех значимых таблиц для сравнения (без id, created_at)."""
    q = (conn_like.query if hasattr(conn_like, "query") else
         conn_like.query)  # Database и SQLiteConnection одинаковы по API

    def _rows(sql, params=()):
        return q(sql, params)

    return {
        "cards": _rows(
            "SELECT page_id, ok, error, transcription, schema_version"
            " FROM cards WHERE book_id=? ORDER BY page_id", (book_id,)),
        "persons": _rows(
            "SELECT page_id, f, i, o, fn, ni, no FROM persons"
            " WHERE book_id=? ORDER BY rowid", (book_id,)),
        "places": _rows(
            "SELECT page_id, kind, value, value_n FROM places"
            " WHERE book_id=? ORDER BY kind, value", (book_id,)),
        "years_v": _rows(
            "SELECT page_id, value FROM years_v WHERE book_id=?"
            " ORDER BY value", (book_id,)),
        "lines": _rows(
            "SELECT page_id, line_n, text, text_n, conf, conf_b, disagreement,"
            " bbox, flag, flag_reasons FROM lines WHERE book_id=?"
            " ORDER BY page_id, line_n", (book_id,)),
        "records": _rows(
            "SELECT page_id, rec_n, household_no, settlement, event_type,"
            " date, source_lines, flag FROM records WHERE book_id=?"
            " ORDER BY page_id, rec_n", (book_id,)),
        "persons2": _rows(
            "SELECT page_id, rec_n, pos, f, i, o, fn, ni, no, age, age_prev,"
            " relation, role, source_lines, flag FROM persons2"
            " WHERE book_id=? ORDER BY page_id, rec_n, pos", (book_id,)),
    }


def _both_run(old_db, old_bid, new_conn, new_repos, new_bid, fixture_name):
    """Прогнать одну карточку через обе реализации в разных БД."""
    card = _load(fixture_name)
    old_db.upsert_card(old_bid, card["page_id"], card)
    ingest_card(new_conn, new_bid, card["page_id"], card, new_repos)


def _assert_equal(old_db, old_bid, new_conn, new_bid, fixture_name):
    old = _dump(old_db, old_bid)
    new = _dump(new_conn, new_bid)
    for table in ("cards", "persons", "places", "years_v",
                  "lines", "records", "persons2"):
        assert old[table] == new[table], \
            f"[{fixture_name}] таблица {table} разошлась:\n" \
            f"  old: {old[table]}\n  new: {new[table]}"


# ────────────────── сверка поведения (ключевое) ────────────────────────

@pytest.mark.char
@pytest.mark.parametrize("fixture_name", [
    "v1_ok_simple.json",
    "v1_failed_real.json",
    "v21_ok_simple.json",
])
def test_equivalent_to_app_db(old_db, old_bid, new_conn, new_repos, new_bid,
                              fixture_name):
    """ingest_card даёт ТО ЖЕ, что app/db.py::_ingest_card."""
    _both_run(old_db, old_bid, new_conn, new_repos, new_bid, fixture_name)
    _assert_equal(old_db, old_bid, new_conn, new_bid, fixture_name)


# ───────────────────────── частные случаи ─────────────────────────────

@pytest.mark.char
def test_result_is_v21_flag(new_conn, new_repos, new_bid):
    card = _load("v21_ok_simple.json")
    r = ingest_card(new_conn, new_bid, "0037-L", card, new_repos)
    assert isinstance(r, IngestResult)
    assert r.is_v21 is True
    assert r.ok is True


@pytest.mark.char
def test_result_v1_flag(new_conn, new_repos, new_bid):
    card = _load("v1_ok_simple.json")
    r = ingest_card(new_conn, new_bid, "0001", card, new_repos)
    assert r.is_v21 is False
    assert r.ok is True


@pytest.mark.char
def test_result_failed_card(new_conn, new_repos, new_bid):
    card = _load("v1_failed_real.json")
    r = ingest_card(new_conn, new_bid, "1", card, new_repos)
    assert r.ok is False
    # cards-строка есть, данных нет
    assert new_conn.query("SELECT COUNT(*) c FROM cards")[0]["c"] == 1
    assert new_conn.query("SELECT COUNT(*) c FROM persons")[0]["c"] == 0


@pytest.mark.char
def test_idempotent(new_conn, new_repos, new_bid):
    card = _load("v21_ok_simple.json")
    ingest_card(new_conn, new_bid, "0037-L", card, new_repos)
    ingest_card(new_conn, new_bid, "0037-L", card, new_repos)
    # никаких дубликатов (v6.2.0: review_queue не пишется — раздел
    # «Проверка» удалён, флаги живут в самих lines/records)
    for t in ("cards", "lines", "records", "persons2"):
        n = new_conn.query(f"SELECT COUNT(*) c FROM {t}")[0]["c"]
        assert n > 0, t
    assert new_conn.query("SELECT COUNT(*) c FROM cards")[0]["c"] == 1
    assert new_conn.query("SELECT COUNT(*) c FROM lines")[0]["c"] == 3


# ───────────────── POLICY-CHANGE-1: конфигурируемые пороги ─────────────

@pytest.mark.char
def test_custom_policy_changes_priorities(new_conn, new_repos, new_bid):
    """policy(flag_conf=0.9) → строка 2 (conf=0.7) теперь под флагом.

    В дефолтном policy conf=0.7 >= flag_conf=0.6 → не флаг.
    С flag_conf=0.9 → флаг. v6.2.0: проверяем по lines.flag (очередь
    проверки удалена; флаги строк — индикатор качества в UI страницы).
    """
    card = _load("v21_ok_simple.json")
    policy = ReviewPolicy(flag_conf=0.9, flag_disag=0.3,
                          hard_conf=0.45, hard_disag=0.35)
    ingest_card(new_conn, new_bid, "0037-L", card, new_repos, policy=policy)

    flagged = new_conn.query(
        "SELECT line_n FROM lines WHERE flag=1 ORDER BY line_n")
    # строки 2 (conf 0.7) и 3 (conf 0.4 hard) под флагом, не 1
    assert [r["line_n"] for r in flagged] == [2, 3]


# ───────────────── POLICY-CHANGE-3: гибрид флага ───────────────────────

@pytest.mark.char
def test_card_flag_preserved_when_blur_unknown(new_conn, new_repos, new_bid):
    """Карточка flag=True, reason='смазанный снимок', conf 0.9 (нет blur в meta).

    decide_line без blur даст flag=False. ingest_card должен СОХРАНИТЬ флаг
    из карточки (POLICY-CHANGE-3) — он виден в lines.flag/flag_reasons
    (v6.2.0: очередь проверки удалена, но гибрид флага остаётся).
    """
    raw = _load("v21_ok_simple.json")
    # правим строку 2: принудительно flag=True, причины — только blur
    raw["data"]["raw_lines"][1]["flag"] = True
    raw["data"]["raw_lines"][1]["flag_reasons"] = ["смазанный снимок"]
    raw["data"]["review"]["flagged_lines"] = [2, 3]

    ingest_card(new_conn, new_bid, "0037-L", raw, new_repos)

    line2 = new_conn.query(
        "SELECT flag, flag_reasons FROM lines WHERE line_n=2")[0]
    # флаг сохранён (причина из карточки видна во flag_reasons)
    assert line2["flag"] == 1
    assert "смазанный снимок" in (line2["flag_reasons"] or "")


# ────────────── порча входа — ошибки парсера ловятся снаружи ────────────

@pytest.mark.char
def test_non_dict_card_raises(new_conn, new_repos, new_bid):
    from fsbooks.domain.card import CardParseError
    with pytest.raises(CardParseError, match="должна быть dict"):
        ingest_card(new_conn, new_bid, "0001", "не dict", new_repos)


# v6.2.0 (UI-REM-1): test_page_review_flag_added и
# test_resolved_review_survives_reingest удалены — очередь проверки
# (review_queue) больше не пишется: раздел «Проверка» удалён из UI/API.