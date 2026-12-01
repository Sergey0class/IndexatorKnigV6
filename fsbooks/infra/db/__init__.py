# -*- coding: utf-8 -*-
"""SQLite-слой: схема, соединение, миграции.

Публичный API:
    from fsbooks.infra.db import SQLiteConnection
    from fsbooks.infra.db.schema import SCHEMA
    from fsbooks.infra.db.migrations import apply_migrations
"""
from .connection import SQLiteConnection

__all__ = ["SQLiteConnection"]