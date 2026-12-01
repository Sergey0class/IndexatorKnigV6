# -*- coding: utf-8 -*-
"""Разбор поискового запроса — БЕЗ обращения к БД, конфигу и IO.

Вынесено из app/search.py::do_search + _split_values (Phase 1, задача 1-2).
Здесь ТОЛЬКО сборка SearchQuery: разбиение строк по запятым, нормализация
терминов, отсев невалидных годов. Сравнение с данными и fuzzy-скоринг —
application/search.py (Phase 3).

Принципы (PLAN.md §2.1):
  • no IO, no config, no globals;
  • fuzzy/max_results/book_ids принимаются КАК ЕСТЬ из q; значения по умолчанию,
    зависящие от config.yaml, применяет application-слой (бывш. api_search);
  • SearchQuery неизменяем (frozen dataclass) — переиспользовать безопасно;
  • поведение зафиксировано tests/domain/test_search_query.py, сверено с
    characterization tests/integration/test_search.py.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

from .normalization import norm

_TEXT_SPLIT_RE = re.compile(r"[\s,;]+")


@dataclass(frozen=True)
class SearchQuery:
    f: list[str]
    i: list[str]
    o: list[str]
    place: list[str]
    uezd: list[str]
    gubernia: list[str]
    years: list[int]
    text_terms: list[str]
    book_ids: list[int] | None
    fuzzy: int
    max_results: int
    # Problem 2 (п.6): единое поле «что искать» — токены ищутся ВЕЗДЕ
    # (персоны/текст/годы/места), совпадение любого токена включает страницу
    q: list[str] = field(default_factory=list)

    @property
    def is_empty(self) -> bool:
        """Ни одного критерия: do_search вернёт hint вместо выдачи."""
        return not any((self.f, self.i, self.o, self.place, self.uezd,
                        self.gubernia, self.years, self.text_terms, self.q))


def split_values(s: Any) -> list[str]:
    """'Петровъ, Ивановъ' -> ['петров', 'иванов'] (нормализованные, пустые отброшены)."""
    out: list[str] = []
    for part in str(s or "").split(","):
        p = part.strip()
        if p:
            out.append(norm(p))
    return out


def parse_query(q: dict) -> SearchQuery:
    """Собрать SearchQuery из сырого q (обычно — тело POST /api/search).

    Все поля опциональны. Пустые строки превращаются в [].
    q («что искать», Problem 2 п.6) — токены по пробелам/запятым.
    """
    text_raw = str(q.get("text") or "").strip()
    text_terms = [norm(t) for t in _TEXT_SPLIT_RE.split(text_raw) if t.strip()]

    # Problem 2 (п.6): единое поле — токены для поиска «где угодно»
    q_raw = str(q.get("q") or "").strip()
    q_terms = [norm(t) for t in _TEXT_SPLIT_RE.split(q_raw) if t.strip()]

    # годы: через split_values (нормализует), затем int только цифровые
    years: list[int] = []
    for y in split_values(q.get("year", "")):
        if y.isdigit():
            try:
                years.append(int(y))
            except ValueError:
                pass

    raw_book_ids = q.get("book_ids")
    book_ids: list[int] | None = list(raw_book_ids) if raw_book_ids else None

    return SearchQuery(
        f=split_values(q.get("f", "")),
        i=split_values(q.get("i", "")),
        o=split_values(q.get("o", "")),
        place=split_values(q.get("place", "")),
        uezd=split_values(q.get("uezd", "")),
        gubernia=split_values(q.get("gubernia", "")),
        years=years,
        text_terms=text_terms,
        book_ids=book_ids,
        fuzzy=int(q.get("fuzzy") or 0),
        max_results=int(q.get("max_results") or 500),
        q=q_terms,
    )