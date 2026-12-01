"""Тесты миграций: свежая БД, идемпотентность, апгрейд с «pre-migrations» базы."""
from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from fsbooks.infra.db import SQLiteConnection
from fsbooks.infra.db.migrations import get_version
from fsbooks.infra.db.schema import SCHEMA


def _raw_open(path: Path) -> sqlite3.Connection:
    c = sqlite3.connect(str(path))
    c.row_factory = sqlite3.Row
    return c


@pytest.mark.char
def test_fresh_db_gets_baseline(tmp_path):
    conn = SQLiteConnection(tmp_path / "fsbooks.db")
    rows = conn.query("SELECT version, name FROM schema_migrations ORDER BY version")
    assert rows == [{"version": 1, "name": "baseline_v2_1"}]
    conn.close()


@pytest.mark.char
def test_reopen_is_idempotent(tmp_path):
    db = tmp_path / "fsbooks.db"
    SQLiteConnection(db).close()
    SQLiteConnection(db).close()
    conn = SQLiteConnection(db)
    assert conn.query("SELECT COUNT(*) c FROM schema_migrations")[0]["c"] == 1
    conn.close()


@pytest.mark.char
def test_pre_migrations_db_upgrades(tmp_path):
    """База, созданная app.db.Database (без schema_migrations), при первом
    открытии SQLiteConnection получает baseline v1 — без пересоздания схемы."""
    from app.db import Database
    data_dir = tmp_path / "data"
    old = Database(data_dir)                  # создаёт app/db.py::_SCHEMA
    old.execute("INSERT INTO books(folder, name) VALUES('keep', 'Keep')")
    old.close()

    conn = SQLiteConnection(data_dir / "fsbooks.db")
    # данные на месте
    assert conn.query("SELECT name FROM books") == [{"name": "Keep"}]
    # baseline записан
    rows = conn.query("SELECT version FROM schema_migrations")
    assert [r["version"] for r in rows] == [1]
    conn.close()


@pytest.mark.char
def test_get_version_direct(tmp_path):
    db = tmp_path / "raw.db"
    raw = _raw_open(db)
    try:
        raw.executescript(SCHEMA)
        raw.commit()
        assert get_version(raw) == 0     # schema_migrations только что создана
    finally:
        raw.close()