"""Phase 2d3: fsbooks.application.rebuild_db vs app.db.sync_from_disk.

Сверка 1:1 на синтетической книге (manifest + pages + index). Фикстуры
пишут одинаковую структуру в два разных data_dir; результат сравнивается
по stats и содержимому таблиц.
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from fsbooks.application.rebuild_db import RebuildRepos, rebuild_db
from fsbooks.domain.normalization import set_variants
from fsbooks.infra.db import SQLiteConnection
from fsbooks.infra.db.repositories import (
    SQLiteBookRepo, SQLiteCardRepo, SQLiteImageRepo, SQLitePageRepo,
)
from fsbooks.infra.db.repositories_v21 import (
    SQLiteLineRepo, SQLitePerson2Repo, SQLiteRecordRepo,
)

FIX = Path(__file__).resolve().parents[1] / "fixtures" / "cards"


def _load(name: str) -> dict:
    return json.loads((FIX / name).read_text(encoding="utf-8"))


# ──────────────────────── фикстуры ───────────────────────────────────

@pytest.fixture(autouse=True)
def _reset_variants():
    from app.normalize import set_variants as old_set
    old_set({})
    set_variants({})
    yield
    old_set({})
    set_variants({})


@pytest.fixture()
def old_env(tmp_path: Path):
    from app.db import Database
    db = Database(tmp_path / "old")
    yield db, db.books_dir
    db.close()


@pytest.fixture()
def new_env(tmp_path: Path):
    (tmp_path / "new").mkdir()
    conn = SQLiteConnection(tmp_path / "new" / "fsbooks.db")
    books = tmp_path / "new" / "books"
    books.mkdir()
    yield conn, books
    conn.close()


def _make_book(books_dir: Path, folder: str,
               cards: dict[str, dict], pages: list[str]) -> Path:
    bd = books_dir / folder
    (bd / "images").mkdir(parents=True)
    (bd / "pages").mkdir()
    (bd / "index").mkdir()
    (bd / "manifest.json").write_text(json.dumps({
        "name": folder.split(" (")[0], "year": "1880", "doc_type": "исповедка",
        "link": "", "wc": "W", "cc": "C",
        "arks": ["a1", "a2", "a3"], "image_count": 3,
        "images": {
            str(i + 1): {"file": f"images/{i+1:04d}.jpg",
                          "sha256": "0", "size": 1, "status": "ok"}
            for i in range(3)
        },
    }), encoding="utf-8")
    for p in pages:
        (bd / "pages" / p).write_bytes(b"")
    for pid, card in cards.items():
        (bd / "index" / f"{pid}.json").write_text(
            json.dumps(card), encoding="utf-8")
    return bd


def _repos(conn) -> RebuildRepos:
    return RebuildRepos(
        book=SQLiteBookRepo(conn),
        image=SQLiteImageRepo(conn),
        page=SQLitePageRepo(conn),
        ingest=_ingest_repos(conn),
    )


def _ingest_repos(conn):
    from fsbooks.application.ingest_card import IngestRepos
    return IngestRepos(
        card=SQLiteCardRepo(conn),
        line=SQLiteLineRepo(conn),
        record=SQLiteRecordRepo(conn),
        person2=SQLitePerson2Repo(conn),
    )

# v6.2.0 (UI-REM-1): review-репозиторий удалён из IngestRepos — очередь
# проверки больше не пишется и не восстанавливается при пересборке


def _dump(conn_like, book_id: int) -> dict:
    def _rows(sql, params=()):
        return conn_like.query(sql, params)

    return {
        "books": _rows(
            "SELECT folder, name, year, doc_type, image_count FROM books"
            " WHERE id=?", (book_id,)),
        "images": _rows(
            "SELECT n, file, sha256, size, status FROM images"
            " WHERE book_id=? ORDER BY n", (book_id,)),
        "pages": _rows(
            "SELECT page_id, image_n, half, file FROM pages"
            " WHERE book_id=? ORDER BY image_n, half", (book_id,)),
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
            " flag FROM lines WHERE book_id=? ORDER BY page_id, line_n",
            (book_id,)),
        "records": _rows(
            "SELECT page_id, rec_n, household_no, settlement, source_lines, flag"
            " FROM records WHERE book_id=? ORDER BY page_id, rec_n", (book_id,)),
        "persons2": _rows(
            "SELECT page_id, rec_n, pos, f, i, o, age, age_prev, relation, flag"
            " FROM persons2 WHERE book_id=? ORDER BY page_id, rec_n, pos",
            (book_id,)),
    }


def _sync_variants():
    """Прочитать config.yaml и выставить те же варианты для fsbooks."""
    from app import config as cfgmod
    set_variants(cfgmod.load().get("normalization", {}))


# ─────────────────── сверка с app.db.sync_from_disk ──────────────────

@pytest.mark.char
@pytest.mark.parametrize("cards,pages", [
    ({"0037-L": _load("v21_ok_simple.json")}, ["0037-L.jpg"]),
    ({"0001": _load("v1_ok_simple.json")}, ["0001.jpg"]),
    ({"0001": _load("v1_failed_real.json")}, ["0001.jpg"]),
])
def test_equivalent_to_sync_from_disk(old_env, new_env, cards, pages):
    """rebuild_db даёт тот же stats и те же таблицы, что sync_from_disk."""
    old_db, old_books = old_env
    new_conn, new_books = new_env
    _make_book(old_books, "Test (1880)", cards, pages)
    _make_book(new_books, "Test (1880)", cards, pages)

    old_stats = old_db.sync_from_disk()
    _sync_variants()                          # sync_from_disk выставил old,
                                              # выставим те же для fsbooks
    new_stats = rebuild_db(new_conn, new_books, _repos(new_conn))

    assert old_stats == new_stats

    old_bid = old_db.query("SELECT id FROM books")[0]["id"]
    new_bid = new_conn.query("SELECT id FROM books")[0]["id"]
    old = _dump(old_db, old_bid)
    new = _dump(new_conn, new_bid)
    for table in ("books", "images", "pages", "cards", "persons", "places",
                  "years_v", "lines", "records", "persons2"):
        assert old[table] == new[table], \
            f"таблица {table} разошлась:\n  old={old[table]}\n  new={new[table]}"


# ─────────────────────── частные тесты ───────────────────────────────

@pytest.mark.char
def test_empty_books_dir(new_env):
    new_conn, new_books = new_env
    stats = rebuild_db(new_conn, new_books, _repos(new_conn))
    assert stats == {"books": 0, "images": 0, "pages": 0, "cards": 0,
                     "errors": 0, "cards_v21": 0, "lines": 0, "records": 0,
                     "deleted_books": 0}


@pytest.mark.char
def test_missing_books_dir(new_env, tmp_path):
    new_conn, _ = new_env
    stats = rebuild_db(new_conn, tmp_path / "nonexistent", _repos(new_conn))
    assert stats["books"] == 0


@pytest.mark.char
def test_legacy_dedup_FS_BUG_006(new_env):
    """FS-BUG-006: 0037-L.json + 37-L.json -> одна карточка, не две."""
    new_conn, new_books = new_env
    _make_book(new_books, "Test (1880)", {}, ["0037-L.jpg"])
    bd = new_books / "Test (1880)" / "index"
    card = _load("v21_ok_simple.json")
    (bd / "0037-L.json").write_text(json.dumps(card), encoding="utf-8")
    (bd / "37-L.json").write_text(json.dumps(card), encoding="utf-8")
    stats = rebuild_db(new_conn, new_books, _repos(new_conn))
    assert stats["cards"] == 1
    assert new_conn.query("SELECT COUNT(*) c FROM lines")[0]["c"] == 3


# v6.2.0 (UI-REM-1): test_resolved_review_survives_rebuild удалён —
# очередь проверки не пишется/не восстанавливается при пересборке
# (таблица review_queue в схеме БД осталась как архив боевых данных)


@pytest.mark.char
def test_fts_orphans_cleared_FS_BUG_003(new_env):
    """FS-BUG-003: после пересборки fts_lines.count == lines (не больше)."""
    new_conn, new_books = new_env
    _make_book(new_books, "Test (1880)",
               {"0037-L": _load("v21_ok_simple.json")}, ["0037-L.jpg"])
    rebuild_db(new_conn, new_books, _repos(new_conn))
    n_fts = new_conn.query("SELECT COUNT(*) c FROM fts_lines")[0]["c"]
    n_lines = new_conn.query("SELECT COUNT(*) c FROM lines")[0]["c"]
    assert n_fts <= n_lines                  # пустые строки не пишутся в FTS
    assert n_fts == 3                        # все 3 непустые


@pytest.mark.char
def test_broken_manifest_counted_error(new_env):
    new_conn, new_books = new_env
    bd = new_books / "Bad (1900)"
    bd.mkdir()
    (bd / "manifest.json").write_text("not json", encoding="utf-8")
    stats = rebuild_db(new_conn, new_books, _repos(new_conn))
    assert stats["errors"] == 1
    assert stats["books"] == 0