"""Тесты SQLiteConnection: протокол, WAL, transaction, orphan cleanup,
совместимость с app.db.Database (две реализации на одной БД).
"""
from __future__ import annotations

import sqlite3
import threading
from pathlib import Path

import pytest

from fsbooks.infra.db import SQLiteConnection
from fsbooks.ports.connection import Connection


def _db(tmp_path: Path) -> Path:
    return tmp_path / "fsbooks.db"


# ─────────────────────── Protocol compliance ────────────────────────────

@pytest.mark.char
def test_implements_connection_protocol(tmp_path):
    conn = SQLiteConnection(_db(tmp_path))
    assert isinstance(conn, Connection)
    conn.close()


# ─────────────────────────── базовые операции ───────────────────────────

@pytest.mark.char
def test_execute_query_roundtrip(tmp_path):
    conn = SQLiteConnection(_db(tmp_path))
    conn.execute("INSERT INTO books(folder, name) VALUES(?, ?)", ("a", "Book A"))
    rows = conn.query("SELECT name FROM books WHERE folder=?", ("a",))
    assert rows == [{"name": "Book A"}]
    conn.close()


@pytest.mark.char
def test_pragmas_active(tmp_path):
    conn = SQLiteConnection(_db(tmp_path))
    jm = conn.query("PRAGMA journal_mode")[0]["journal_mode"]
    assert jm.lower() == "wal"
    conn.close()


# ─────────────────────── transaction nesting ────────────────────────────

@pytest.mark.char
def test_transaction_rollback_outer_only(tmp_path):
    conn = SQLiteConnection(_db(tmp_path))
    with pytest.raises(RuntimeError):
        with conn.transaction():
            conn.execute("INSERT INTO books(folder, name) VALUES('x', 'X')")
            with conn.transaction():  # вложенный — не должен фиксировать
                conn.execute("INSERT INTO books(folder, name) VALUES('y', 'Y')")
            raise RuntimeError("boom")
    # внешний откатил ВСЁ
    rows = conn.query("SELECT folder FROM books ORDER BY folder")
    assert rows == []
    conn.close()


@pytest.mark.char
def test_transaction_commit_on_success(tmp_path):
    conn = SQLiteConnection(_db(tmp_path))
    with conn.transaction():
        conn.execute("INSERT INTO books(folder, name) VALUES('a', 'A')")
        with conn.transaction():
            conn.execute("INSERT INTO books(folder, name) VALUES('b', 'B')")
    rows = conn.query("SELECT folder FROM books ORDER BY folder")
    assert [r["folder"] for r in rows] == ["a", "b"]
    conn.close()


# ───────────────────── FTS-orphan cleanup (FS-BUG-003) ──────────────────

@pytest.mark.char
def test_fts_orphans_cleaned_on_reopen(tmp_path):
    db = _db(tmp_path)
    conn = SQLiteConnection(db)
    # положим «осиротевшую» строку: rowid без соответствующего lines.id
    conn.execute("INSERT INTO fts_lines(rowid, text_n) VALUES(?,?)", (999, "orphan"))
    conn.close()
    # переоткрытие чистит
    conn = SQLiteConnection(db)
    n = conn.query("SELECT COUNT(*) c FROM fts_lines")[0]["c"]
    assert n == 0
    conn.close()


# ─────────────────── совместимость с app.db.Database ────────────────────

@pytest.mark.char
def test_new_conn_reads_data_written_by_old_db(tmp_path):
    """КРИТИЧНО для Phase 2e: SQLiteConnection читает БД, созданную app.db.Database."""
    from app.db import Database
    data_dir = tmp_path / "data"
    old = Database(data_dir)
    old.execute("INSERT INTO books(folder, name) VALUES('x', 'Old')")
    old.close()

    conn = SQLiteConnection(data_dir / "fsbooks.db")
    assert conn.query("SELECT name FROM books") == [{"name": "Old"}]
    conn.close()


@pytest.mark.char
def test_old_db_reads_data_written_by_new_conn(tmp_path):
    """И обратно: app.db.Database видит строки, записанные SQLiteConnection."""
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    conn = SQLiteConnection(data_dir / "fsbooks.db")
    conn.execute("INSERT INTO books(folder, name) VALUES('y', 'New')")
    conn.close()

    from app.db import Database
    old = Database(data_dir)
    assert old.query("SELECT name FROM books") == [{"name": "New"}]
    old.close()


# ───────────────────── потокобезопасность (smoke) ──────────────────────

@pytest.mark.char
def test_threaded_writes_no_lock_errors(tmp_path):
    conn = SQLiteConnection(_db(tmp_path))
    errors: list[Exception] = []

    def worker(i: int) -> None:
        try:
            conn.execute("INSERT INTO books(folder, name) VALUES(?, ?)",
                         (f"f{i}", f"N{i}"))
        except Exception as e:  # pragma: no cover
            errors.append(e)

    threads = [threading.Thread(target=worker, args=(i,)) for i in range(20)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert not errors
    n = conn.query("SELECT COUNT(*) c FROM books")[0]["c"]
    assert n == 20
    conn.close()