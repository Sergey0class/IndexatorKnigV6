# -*- coding: utf-8 -*-
"""Миграции схемы SQLite.

Правила:
  • schema.py содержит АКТУАЛЬНУЮ схему (после всех миграций);
  • для НОВОЙ базы SCHEMA создаёт всё сразу; baseline = version 1;
  • для СТАРОЙ базы pending-миграции догоняют колонки/индексы;
  • каждая миграция идемпотентна: проверяй существование (PRAGMA table_info);
  • version увеличивается монотонно, откатов нет.

Phase 2a: MIGRATIONS = [v1 (baseline, no-op)]. Колонки cards.card_sha /
cards.models_json добавятся в Phase 2c (миграция v2).
"""
from __future__ import annotations

import logging
import sqlite3
from dataclasses import dataclass

log = logging.getLogger("fsbooks.infra.db.migrations")


@dataclass(frozen=True)
class Migration:
    version: int
    name: str
    statements: tuple[str, ...]


# Phase 2a: только baseline. v2+ — отдельными шагами.
MIGRATIONS: tuple[Migration, ...] = (
    Migration(version=1, name="baseline_v2_1", statements=()),
)

SCHEMA_MIGRATIONS_SQL = """
CREATE TABLE IF NOT EXISTS schema_migrations(
  version INTEGER PRIMARY KEY,
  name TEXT NOT NULL,
  applied_at TEXT NOT NULL
)
"""


def _current_version(conn: sqlite3.Connection) -> int:
    row = conn.execute("SELECT MAX(version) v FROM schema_migrations").fetchone()
    v = row[0] if row else None
    return int(v) if v is not None else 0


def _mark_applied(conn: sqlite3.Connection, m: Migration) -> None:
    conn.execute(
        "INSERT OR IGNORE INTO schema_migrations(version, name, applied_at)"
        " VALUES(?,?, datetime('now'))",
        (m.version, m.name))


def apply_migrations(conn: sqlite3.Connection) -> int:
    """Применить недостающие миграции. Возвращает итоговую версию.

    Особенность: первая миграция (baseline) может быть no-op, но её надо
    ЯВНО отметить применённой — тогда существующая v2.1-база (без таблицы
    schema_migrations) получит version=1 и не будет пересоздавать схему.

    На чистой базе SCHEMA уже создала таблицы — baseline тоже только
    отмечается. На базе от app/db.py — то же самое: SCHEMA идемпотентна,
    baseline отмечает начало, никаких ALTER.
    """
    conn.execute(SCHEMA_MIGRATIONS_SQL)
    conn.commit()
    current = _current_version(conn)
    if current == 0:
        # свежая или pre-v3 база: baseline уже создан SCHEMA
        m = MIGRATIONS[0]
        _mark_applied(conn, m)
        conn.commit()
        current = m.version
    for m in MIGRATIONS:
        if m.version <= current:
            continue
        log.info("миграция %d (%s)", m.version, m.name)
        for stmt in m.statements:
            conn.execute(stmt)
        _mark_applied(conn, m)
        conn.commit()
        current = m.version
    return current


def get_version(conn: sqlite3.Connection) -> int:
    conn.execute(SCHEMA_MIGRATIONS_SQL)
    return _current_version(conn)