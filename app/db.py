# -*- coding: utf-8 -*-
"""Database-фасад над fsbooks.* (Phase 2e).

Публичный API сохранён 1:1 с прежним app/db.py — app/main.py не меняется.
Внутри:
  • SQLiteConnection (fsbooks.infra.db) — соединение;
  • ingest_card (fsbooks.application) — приём карточки;
  • rebuild_db (fsbooks.application) — синхронизация с диском;
  • репозитории — все CRUD.

Прочие методы — read-only SELECT через conn (page_detail и т.п.):
это read-side, перенос в application/page_detail — TASKS_4.
"""
from __future__ import annotations

import logging
import sqlite3
from pathlib import Path

from fsbooks.application.ingest_card import IngestRepos, ingest_card
from fsbooks.application.rebuild_db import RebuildRepos, rebuild_db
from fsbooks.infra.db import SQLiteConnection
from fsbooks.infra.db.repositories import (
    SQLiteBookRepo, SQLiteCardRepo, SQLiteImageRepo, SQLitePageRepo,
)
from fsbooks.infra.db.repositories_v21 import (
    SQLiteFtsRepo, SQLiteLineRepo, SQLitePerson2Repo,
    SQLiteRecordRepo,
)

log = logging.getLogger("fsbooks")


class Database:
    """Фасад над fsbooks.infra + fsbooks.application. API как app/db.py."""

    def __init__(self, data_dir: Path):
        self.data_dir = Path(data_dir)
        self.books_dir = self.data_dir / "books"
        self.logs_dir = self.data_dir / "logs"
        for d in (self.data_dir, self.books_dir, self.logs_dir):
            d.mkdir(parents=True, exist_ok=True)
        self.db_path = self.data_dir / "fsbooks.db"
        self._conn = SQLiteConnection(self.db_path)
        # v6.2.0 (BUG-SRCH-2): любой сохранённый кард (из IndexJob ИЛИ
        # извне) немедленно помечает поисковый RAM-индекс «грязным» —
        # следующий /api/search видит страницу без перезагрузки вкладки.
        # Раньше индекс помечался только в on_finish (конец ВСЕЙ задачи).
        self.on_card_saved: callable | None = None

        # репозитории (создаются один раз)
        self._repos = type("Repos", (), {})()   # namespace
        self._repos.book = SQLiteBookRepo(self._conn)
        self._repos.image = SQLiteImageRepo(self._conn)
        self._repos.page = SQLitePageRepo(self._conn)
        self._repos.card = SQLiteCardRepo(self._conn)
        self._repos.line = SQLiteLineRepo(self._conn)
        self._repos.record = SQLiteRecordRepo(self._conn)
        self._repos.person2 = SQLitePerson2Repo(self._conn)
        self._repos.fts = SQLiteFtsRepo(self._conn)

        self._ingest = IngestRepos(
            card=self._repos.card,
            line=self._repos.line,
            record=self._repos.record,
            person2=self._repos.person2,
        )

    # ─────────────────────────────── Connection
    def execute(self, sql: str, params: tuple | list = ()) -> sqlite3.Cursor:
        return self._conn.execute(sql, params)

    def query(self, sql: str, params: tuple | list = ()) -> list[dict]:
        return self._conn.query(sql, params)

    def transaction(self):
        return self._conn.transaction()

    def close(self) -> None:
        self._conn.close()

    # ─────────────────────────── use-cases
    def upsert_card(self, book_id: int, page_id: str, card: dict) -> None:
        ingest_card(self._conn, book_id, page_id, card, self._ingest)
        if self.on_card_saved is not None:
            try:
                self.on_card_saved(book_id, page_id)
            except Exception:
                log.exception("on_card_saved callback упал")

    def sync_from_disk(self) -> dict:
        # сохраняем семантику app/db.py: set_variants из config.yaml
        from . import config as cfgmod
        from fsbooks.domain.normalization import set_variants
        try:
            set_variants(cfgmod.load().get("normalization", {}))
        except Exception:
            log.exception("normalization не применена")
        repos = RebuildRepos(
            book=self._repos.book,
            image=self._repos.image,
            page=self._repos.page,
            ingest=self._ingest,
        )
        return rebuild_db(self._conn, self.books_dir, repos)

    # ─────────────────────────── read-side (совместимость)
    def book_id_by_folder(self, folder: str) -> int | None:
        b = self._repos.book.get_by_folder(folder)
        return int(b["id"]) if b else None

    def book_by_id(self, book_id: int) -> dict | None:
        return self._repos.book.get_by_id(book_id)

    def book_pages(self, book_id: int) -> list[dict]:
        return self._repos.page.list_by_book(book_id)

    def book_stats(self) -> dict[int, dict]:
        return self._repos.book.stats_for_all()

    def fts_search(self, query_n: str, book_ids: list[int] | None = None,
                   limit: int = 200) -> list[dict]:
        return self._repos.fts.search(query_n, book_ids=book_ids, limit=limit)

    def page_detail(self, book_id: int, page_id: str) -> dict | None:
        """Совместимость с app/db.py::page_detail. Формат 1:1:
        {page, lines, records}. Read-side SELECT-ы (TASKS_4:
        переехать в application/page_detail).

        v6.2.0 (UI-REM-1): review-позиции не отдаются — раздел «Проверка»
        удалён; флаги строк/записей остаются в самих lines/records.
        """
        pages = self.query(
            "SELECT p.*, b.folder, b.name AS book_name FROM pages p"
            " JOIN books b ON b.id=p.book_id"
            " WHERE p.book_id=? AND p.page_id=?", (book_id, page_id))
        if not pages:
            return None
        page = pages[0]
        lines = self._repos.line.list_by_page(book_id, page_id)
        records = self._repos.record.list_by_page(book_id, page_id)
        persons = self._repos.person2.list_by_page(book_id, page_id)
        for r in records:
            r["persons"] = [p for p in persons if p["rec_n"] == r["rec_n"]]
        return {"page": page, "lines": lines, "records": records}