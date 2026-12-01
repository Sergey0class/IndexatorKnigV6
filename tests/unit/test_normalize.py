"""Characterization: app/normalize.py (нормализация + fuzzy).

При переносе в fsbooks/domain/normalization.py тесты копируются 1:1 -
это и есть гарантия "смысл не изменён".
"""
from __future__ import annotations

import pytest

from app.normalize import match, norm, ratio, set_variants


@pytest.fixture(autouse=True)
def _reset_variants():
    set_variants({})
    yield
    set_variants({})


@pytest.mark.char
@pytest.mark.parametrize("src,expected", [
    ("Савельевъ",          "савельев"),
    ("САВЕЛЬЕВЪ",          "савельев"),
    ("исповѣд",            "исповед"),
    ("Марія",              "мария"),
    ("Ѳеодоръ",            "феодор"),
    ("Пётръ",              "петр"),
    ("д.  Нижняя",         "д нижняя"),
    ("",                   ""),
    ("   ",                ""),
    ("Петров-Иванов",      "петров иванов"),
])
def test_norm_basic(src, expected):
    assert norm(src) == expected


@pytest.mark.char
def test_norm_disabled():
    set_variants({"enabled": False})
    assert norm("Савельевъ") == "савельев"
    assert norm("Стефан") == "стефан"


@pytest.mark.char
def test_norm_variants_canon_first_in_group():
    set_variants({"enabled": True,
                  "variants": [["степан", "стефан"],
                               ["иван", "иоанн"]]})
    assert norm("Стефан") == "степан"
    assert norm("Иоанн") == "иван"
    assert norm("Степан") == "степан"
    assert norm("Неизвестное") == "неизвестное"


@pytest.mark.char
def test_match_exact():
    assert match("петров", "петров", 0) is True
    assert match("петров", "иванов", 0) is False
    assert match("", "петров", 0) is False
    assert match("петров", "", 0) is True


@pytest.mark.char
def test_match_substring():
    assert match("д нижняя никиткина", "никиткина", 0) is True
    assert match("никиткина", "д нижняя никиткина", 0) is True


@pytest.mark.char
def test_match_word_fuzzy():
    # substring работает и при fuzzy=0: "никиткин" ⊂ "никиткина"
    assert match("д нижняя никиткина", "никиткин", 80) is True
    assert match("д нижняя никиткина", "никиткин", 0) is True
    # fuzzy нужен, когда подстрока НЕ входит: односимвольное расхождение
    assert match("д нижняя никиткина", "никиткино", 80) is True
    assert match("д нижняя никиткина", "никиткино", 0) is False


@pytest.mark.char
def test_ratio_smoke():
    assert ratio("", "") == 100
    assert ratio("abc", "abc") == 100
    assert ratio("abc", "abd") < 100