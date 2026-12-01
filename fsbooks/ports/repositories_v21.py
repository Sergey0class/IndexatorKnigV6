# -*- coding: utf-8 -*-
"""Protocols репозиториев v2.1 (Phase 2b2).

Принципы:
  • репозитории не открывают transaction() — оркестрирует application;
  • LineRepo.bulk_insert атомарно пишет lines + fts_lines
    (fts_lines.rowid == lines.id);
  • LineRepo.delete_by_page удаляет fts_lines ДО lines (FS-BUG-003):
    иначе orphan-строки FTS остаются (rowid ссылается на удалённую строку
    не сразу — FTS5 может и не заметить, но проверка rowid=valid требует
    живого lines.id);
v6.2.0 (UI-REM-1): ReviewRepo удалён вместе с разделом «Проверка»
(таблица review_queue в схеме БД сохранена — боевые данные не трогаем).
"""
from __future__ import annotations

from typing import Protocol, runtime_checkable

from fsbooks.domain.card import Person2, RawLine, Record


@runtime_checkable
class LineRepo(Protocol):
    def bulk_insert(self, book_id: int, page_id: str,
                    lines: list[RawLine]) -> int:
        """Вставить строки + их FTS-записи (для непустого text)."""

    def delete_by_page(self, book_id: int, page_id: str) -> None:
        """Удалить fts_lines ДО lines (FS-BUG-003)."""

    def delete_by_book(self, book_id: int) -> None: ...
    def list_by_page(self, book_id: int, page_id: str) -> list[dict]: ...
    def count_by_book(self, book_id: int) -> int:
        """Для stats: сколько строк в книге."""

    def count_flagged_by_book(self, book_id: int) -> int: ...


@runtime_checkable
class RecordRepo(Protocol):
    def bulk_insert(self, book_id: int, page_id: str,
                    records: list[Record]) -> int: ...
    def delete_by_page(self, book_id: int, page_id: str) -> None: ...
    def delete_by_book(self, book_id: int) -> None: ...
    def list_by_page(self, book_id: int, page_id: str) -> list[dict]: ...
    def count_by_book(self, book_id: int) -> int: ...


@runtime_checkable
class Person2Repo(Protocol):
    def bulk_insert(self, book_id: int, page_id: str, rec_n: int,
                    persons: list[Person2]) -> int: ...
    def delete_by_page(self, book_id: int, page_id: str) -> None: ...
    def delete_by_book(self, book_id: int) -> None: ...
    def list_by_page(self, book_id: int, page_id: str) -> list[dict]: ...


@runtime_checkable
class FtsRepo(Protocol):
    def search(self, query_n: str, book_ids: list[int] | None,
               limit: int = 200) -> list[dict]:
        """FTS5 + LIKE fallback; фильтр book_ids в SQL до LIMIT (FS-BUG-004)."""