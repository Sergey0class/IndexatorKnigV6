"""SQLiteConnection — обёртка над одним соединением SQLite.

Извлечено 1:1 из app/db.py::Database (connection-часть, без бизнес-логики).
Гарантии:
  • потокобезопасность: RLock на все операции;
  • transaction(): вложенные — один commit/rollback самого внешнего;
  • WAL + synchronous=NORMAL (быстрые фиксации, FS-OPT-001);
  • FTS-orphan cleanup на старте (FS-BUG-003: мусор от старых пересборок);
  • схема + миграции применяются в __init__ (идемпотентно).

Публичное: execute / query / transaction / close. Всё остальное — приватное.
"""
from __future__ import annotations

import logging
import sqlite3
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

from .migrations import apply_migrations
from .schema import SCHEMA

log = logging.getLogger("fsbooks.infra.db")


_PRAGMAS = (
    "PRAGMA journal_mode=WAL",
    "PRAGMA synchronous=NORMAL",
    "PRAGMA temp_store=MEMORY",
    "PRAGMA cache_size=-65536",
)


class SQLiteConnection:
    """Тонкая обёртка над sqlite3.Connection. Не создаёт каталогов."""

    def __init__(self, db_path: Path):
        self.db_path = Path(db_path)
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(str(self.db_path), check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._tls = threading.local()

        with self._lock:
            self._conn.executescript(SCHEMA)
            self._conn.commit()
            for pragma in _PRAGMAS:
                try:
                    self._conn.execute(pragma)
                except Exception:
                    pass
            self._cleanup_fts_orphans()
            apply_migrations(self._conn)

    def _cleanup_fts_orphans(self) -> None:
        """FS-BUG-003: разовая чистка осиротевших строк FTS."""
        try:
            orphans = self._conn.execute(
                "SELECT COUNT(*) c FROM fts_lines WHERE rowid NOT IN"
                " (SELECT id FROM lines)").fetchone()["c"]
            if orphans:
                self._conn.execute(
                    "DELETE FROM fts_lines WHERE rowid NOT IN (SELECT id FROM lines)")
                log.info("чистка FTS: удалено %d осиротевших строк", int(orphans))
                self._conn.commit()
        except Exception as e:
            log.warning("чистка FTS пропущена: %s", e)

    def execute(self, sql: str, params: tuple | list = ()) -> sqlite3.Cursor:
        with self._lock:
            cur = self._conn.execute(sql, params)
            if getattr(self._tls, "depth", 0) == 0:
                self._conn.commit()
            return cur

    def query(self, sql: str, params: tuple | list = ()) -> list[dict]:
        with self._lock:
            rows = self._conn.execute(sql, params).fetchall()
        return [dict(r) for r in rows]

    @contextmanager
    def transaction(self) -> Iterator[None]:
        with self._lock:
            prev = getattr(self._tls, "depth", 0)
            self._tls.depth = prev + 1
            try:
                yield
                if prev == 0:
                    self._conn.commit()
            except BaseException:
                # FIX-5 (аудит 2026-11-07): было except Exception —
                # KeyboardInterrupt/SystemExit проскакивали без rollback,
                # и «хвост» частичной транзакции коммитился следующим
                # execute() из любого потока (тихая порча данных).
                if prev == 0:
                    try:
                        self._conn.rollback()
                    except Exception:
                        pass
                raise
            finally:
                self._tls.depth = prev

    def close(self) -> None:
        with self._lock:
            self._conn.close()