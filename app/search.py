# -*- coding: utf-8 -*-
"""Совместимость: app.search.SearchIndex = RamSearchIndex;
app.search.do_search -> fsbooks.application.search.do_search (Phase 2e)."""
from __future__ import annotations

import logging

from fsbooks.application.search import do_search as _new_do_search
from fsbooks.domain.search_query import parse_query
from fsbooks.infra.db.repositories_v21 import SQLiteFtsRepo
from fsbooks.infra.search import RamSearchIndex

log = logging.getLogger("fsbooks.search")


class SearchIndex(RamSearchIndex):
    """Конструктор принимает Database (фасад) — берём его ._conn."""

    def __init__(self, db):
        conn = getattr(db, "_conn", None)
        if conn is None:
            raise TypeError(
                "SearchIndex ожидает app.db.Database (с ._conn) "
                "или SQLiteConnection")
        super().__init__(conn)
        self._db = db


def do_search(index, q: dict) -> dict:
    """Старая сигнатура: index (SearchIndex), q (dict).
    Делегирует в fsbooks.application.search.do_search.
    """
    if not isinstance(index, RamSearchIndex):
        raise TypeError(
            "do_search ожидает RamSearchIndex/SearchIndex")
    fts = SQLiteFtsRepo(index.conn)
    return _new_do_search(index, fts, parse_query(q))