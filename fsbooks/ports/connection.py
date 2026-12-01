# -*- coding: utf-8 -*-
"""Protocol: соединение с SQLite (или совместимое хранилище).

Единственный контракт между application-слоем и infra/db. Реализация —
SQLiteConnection (fsbooks.infra.db), в тестах — InMemoryConnection.

Семантика:
  execute(sql, params)    — DDL/DML; автокоммит вне transaction().
  query(sql, params)      — SELECT -> list[dict] (row_factory=sqlite3.Row -> dict).
  transaction()           — контекст-менеджер; вложенные вызовы безвредны
                            (commit/rollback фиксирует только самый внешний).
  close()                 — закрыть; после close вызовы — ошибка.
"""
from __future__ import annotations

from contextlib import AbstractContextManager
from typing import Any, Protocol, runtime_checkable


@runtime_checkable
class Connection(Protocol):
    def execute(self, sql: str, params: tuple | list = ()) -> Any: ...
    def query(self, sql: str, params: tuple | list = ()) -> list[dict]: ...
    def transaction(self) -> AbstractContextManager[None]: ...
    def close(self) -> None: ...