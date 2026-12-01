# -*- coding: utf-8 -*-
"""Protocol-интерфейсы репозиториев (Phase 2b1: book structure).

application/* работают только с этими Protocols; реализация —
fsbooks.infra.db.repositories (SQLite).

Контракт транзакций: репозитории НЕ открывают собственных transaction().
Вызывающий оборачивает набор операций в Connection.transaction().
Это гарантирует атомарность «одна карточка = одна фиксация» (FS-OPT-001).

Семантика ошибок: методы не бросают при «уже существует» — используют
INSERT OR REPLACE (идемпотентно). Bulk_insert возвращает число вставленных.
"""
from __future__ import annotations

from typing import Protocol, runtime_checkable


@runtime_checkable
class BookRepo(Protocol):
    def upsert(self, folder: str, name: str, year: str, doc_type: str,
               link: str, wc: str, cc: str, image_count: int) -> int:
        """Вернуть id; UPDATE полей при существующем folder."""

    def get_by_folder(self, folder: str) -> dict | None: ...
    def get_by_id(self, book_id: int) -> dict | None: ...
    def list_all(self) -> list[dict]: ...

    def stats_for_all(self) -> dict[int, dict]:
        """7 SQL-агрегатов (см. app/db.py::book_stats) — карта book_id -> dict."""


@runtime_checkable
class ImageRepo(Protocol):
    def delete_by_book(self, book_id: int) -> None: ...

    def bulk_insert(self, book_id: int, images: dict[str, dict]) -> int:
        """images = {str(n): {"file", "sha256", "size", "status"}} (формат manifest).
        Идемпотентно: INSERT OR REPLACE по (book_id, n)."""


@runtime_checkable
class PageRepo(Protocol):
    def delete_by_book(self, book_id: int) -> None: ...

    def bulk_insert(self, book_id: int, pages: list[dict]) -> int:
        """pages = [{"page_id", "image_n", "half", "file"}]. Идемпотентно."""

    def list_by_book(self, book_id: int) -> list[dict]:
        """С ORDER BY image_n, half — как app/db.py::book_pages."""

    def get(self, book_id: int, page_id: str) -> dict | None: ...


@runtime_checkable
class CardRepo(Protocol):
    """cards + persons (v1) + places + years_v — как _clear_page_common."""

    def upsert_card(self, book_id: int, page_id: str, ok: bool, error: str,
                    transcription: str, ts: str, schema_version: str) -> None: ...

    def get(self, book_id: int, page_id: str) -> dict | None: ...

    def delete_page(self, book_id: int, page_id: str) -> None:
        """Удалить cards + persons + places + years_v для (book, page)."""

    def delete_by_book(self, book_id: int) -> None: ...

    def insert_person_v1(self, book_id: int, page_id: str,
                         f: str, i: str, o: str) -> None:
        """norm() для fn/ni/no — внутри."""

    def insert_place(self, book_id: int, page_id: str,
                     kind: str, value: str) -> None:
        """kind ∈ {settlement, uezd, gubernia}; value_n = norm(value)."""

    def insert_year(self, book_id: int, page_id: str, year: int) -> None: ...

    def get_persons_by_page(self, book_id: int, page_id: str) -> list[dict]: ...
    def get_places_by_page(self, book_id: int, page_id: str) -> list[dict]: ...
    def get_years_by_page(self, book_id: int, page_id: str) -> list[int]: ...