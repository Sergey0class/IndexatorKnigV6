"""Characterization перенесённых тестов + edge-cases SearchQuery.

Тесты 1-3 сверяют parse_query с поведением app/search.py::do_search на тех же
входах (тот же разбор = тот же результат). Тесты 4+ — edge-cases и правила.
"""
from __future__ import annotations

import pytest

from fsbooks.domain.search_query import SearchQuery, parse_query, split_values


@pytest.fixture(autouse=True)
def _no_variants():
    from fsbooks.domain.normalization import set_variants
    set_variants({})
    yield
    set_variants({})


# ─────────── 1:1 с app/search.py::_split_values ───────────────────────────

@pytest.mark.char
@pytest.mark.parametrize("src,expected", [
    ("Петровъ",              ["петров"]),
    ("Петровъ, Ивановъ",     ["петров", "иванов"]),
    ("Петровъ,Ивановъ",      ["петров", "иванов"]),
    ("   Петровъ  ,  Ивановъ  ", ["петров", "иванов"]),
    ("",                     []),
    ("   ",                  []),
    (",",                    []),
    ("  ,  ,  ",             []),
    ("Марія",                ["мария"]),
    (None,                   []),
    (1880,                   ["1880"]),           # int -> str -> norm
])
def test_split_values(src, expected):
    assert split_values(src) == expected


# ─────────── 1:1 с app/search.py::do_search (разбор q) ────────────────────

@pytest.mark.char
def test_parse_query_full():
    q = parse_query({
        "f": "Петров", "i": "Иван", "o": "Степанович",
        "place": "Никиткина", "uezd": "Балаганский", "gubernia": "Иркутская",
        "year": "1880, 1881", "text": "исповѣд запись",
        "book_ids": [1, 2], "fuzzy": 80, "max_results": 500,
    })
    assert q.f == ["петров"]
    assert q.i == ["иван"]
    assert q.o == ["степанович"]
    assert q.place == ["никиткина"]
    assert q.uezd == ["балаганский"]
    assert q.gubernia == ["иркутская"]
    assert q.years == [1880, 1881]
    assert q.text_terms == ["исповед", "запись"]
    assert q.book_ids == [1, 2]
    assert q.fuzzy == 80
    assert q.max_results == 500
    assert q.is_empty is False


@pytest.mark.char
def test_parse_query_empty():
    q = parse_query({})
    assert q.f == q.i == q.o == []
    assert q.place == q.uezd == q.gubernia == []
    assert q.years == []
    assert q.text_terms == []
    assert q.book_ids is None
    assert q.fuzzy == 0
    assert q.max_results == 500
    assert q.is_empty is True


# ─────────── edge-cases и семантика ──────────────────────────────────────

@pytest.mark.char
def test_years_only_valid_ints():
    q = parse_query({"year": "1880, abc, 1881, 18-80"})
    assert q.years == [1880, 1881]


@pytest.mark.char
def test_year_int_input():
    q = parse_query({"year": 1880})
    assert q.years == [1880]


@pytest.mark.char
def test_text_split_by_whitespace_comma_semicolon():
    q = parse_query({"text": "Петровъ,Ивановъ;Сидоровъ  запись"})
    assert q.text_terms == ["петров", "иванов", "сидоров", "запись"]


@pytest.mark.char
def test_text_normalized():
    q = parse_query({"text": "исповѣд"})
    assert q.text_terms == ["исповед"]


@pytest.mark.char
def test_book_ids_empty_list_is_none():
    assert parse_query({"book_ids": []}).book_ids is None
    assert parse_query({"book_ids": None}).book_ids is None
    assert parse_query({"book_ids": [1]}).book_ids == [1]


@pytest.mark.char
def test_fuzzy_negative_preserved():
    """-1 = «не присылали» — parse_query не подменяет, это делает application."""
    assert parse_query({"fuzzy": -1}).fuzzy == -1
    assert parse_query({"fuzzy": 0}).fuzzy == 0
    assert parse_query({}).fuzzy == 0


@pytest.mark.char
def test_is_empty():
    assert parse_query({}).is_empty is True
    assert parse_query({"f": ""}).is_empty is True
    assert parse_query({"f": "   "}).is_empty is True
    assert parse_query({"f": "Петров"}).is_empty is False
    assert parse_query({"year": "1880"}).is_empty is False
    assert parse_query({"text": "запись"}).is_empty is False


@pytest.mark.char
def test_search_query_is_frozen():
    q = parse_query({"f": "Петров"})
    with pytest.raises(Exception):       # FrozenInstanceError
        q.f = ["другое"]                  # type: ignore[misc]


@pytest.mark.char
def test_parse_query_accepts_any_types():
    """parse_query не падает на «странных» типах — как и старый do_search."""
    q = parse_query({"f": 123, "year": None, "text": None})
    assert q.f == ["123"]
    assert q.years == []
    assert q.text_terms == []
    assert q.is_empty is False            # f не пуст


@pytest.mark.char
def test_year_unicode_digit_skipped():
    """'¹'.isdigit() == True, но int('¹') -> ValueError -> except -> не в years.

    Документирует footgun Python: isdigit() ловит superscript-цифры, которые
    int() не принимает. Без except парсер упал бы на «странных» годах из OCR.
    """
    q = parse_query({"year": "¹, 1880"})
    assert q.years == [1880]