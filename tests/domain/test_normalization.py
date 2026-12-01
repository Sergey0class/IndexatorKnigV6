"""Characterization перенесённых тестов + изоляция домена.

Тесты 1-11 — КОПИЯ tests/unit/test_normalize.py (те же числа, тот же смысл):
это гарантия «смысл не изменён» при переносе app/normalize.py ->
fsbooks/domain/normalization.py. Если characterization в tests/unit/ зелёная,
эти тоже обязаны быть зелёными (Phase 1, TDD, PLAN.md §4).

Тесты 12-13 — новые, про слои (PLAN.md §2.1, §5).
"""
from __future__ import annotations

import ast
from pathlib import Path

import pytest

from fsbooks.domain.normalization import match, norm, ratio, set_variants


@pytest.fixture(autouse=True)
def _reset_variants():
    set_variants({})
    yield
    set_variants({})


# ─────────────── 1:1 с tests/unit/test_normalize.py ──────────────────────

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
    assert match("д нижняя никиткина", "никиткин", 80) is True
    assert match("д нижняя никиткина", "никиткин", 0) is True
    assert match("д нижняя никиткина", "никиткино", 80) is True
    assert match("д нижняя никиткина", "никиткино", 0) is False


@pytest.mark.char
def test_ratio_smoke():
    assert ratio("", "") == 100
    assert ratio("abc", "abc") == 100
    assert ratio("abc", "abd") < 100


# ─────────────── новые: правило слоёв (PLAN.md §2.1, §5) ─────────────────

@pytest.mark.char
def test_domain_layer_isolation():
    """fsbooks/domain/*.py не импортирует запрещённые слои и HTTP/DB-стек.

    Проверка через AST — не запускает импорт, ловит и `import x`, и
    `from x import …`.
    """
    import fsbooks.domain as domain_pkg

    domain_dir = Path(domain_pkg.__file__).parent
    forbidden = (
        "app",
        "fsbooks.infra", "fsbooks.application", "fsbooks.presentation",
        "fastapi", "sqlite3", "requests", "uvicorn",
    )
    forbidden_roots = {p.split(".")[0] for p in forbidden}

    def _is_forbidden(mod: str) -> bool:
        return any(mod == p or mod.startswith(p + ".") for p in forbidden)

    bad: list[str] = []
    for py in sorted(domain_dir.glob("*.py")):
        tree = ast.parse(py.read_text(encoding="utf-8"), filename=str(py))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    if alias.name.split(".")[0] in forbidden_roots:
                        bad.append(f"{py.name}:{node.lineno} import {alias.name}")
            elif isinstance(node, ast.ImportFrom):
                mod = node.module or ""
                if _is_forbidden(mod):
                    bad.append(f"{py.name}:{node.lineno} from {mod} import …")
    assert not bad, "Запрещённые импорты в domain:\n" + "\n".join(bad)


@pytest.mark.char
def test_domain_does_not_autoload_config():
    """При импорте fsbooks.domain.normalization никто не читает config.yaml.

    В app/normalize.py был `try: from . import config as _cfg; set_variants(
    _cfg.load()…)`. Здесь этого нет — правила ставит composition root.
    Проверяем: set_variants({}) полностью сбрасывает словарь (а не
    подмешивает значения из config).
    """
    set_variants({"enabled": True,
                  "variants": [["степан", "стефан"]]})
    assert norm("Стефан") == "степан"
    set_variants({})                                  # пустой конфиг — пусто
    assert norm("Стефан") == "стефан"


# ─────────── добивка покрытия Phase 1b ───────────────────────────────────

@pytest.mark.char
def test_set_variants_skips_empty_group():
    """Пустые группы в variants пропускаются (было не покрыто)."""
    set_variants({"variants": [[], ["  ", ""], ["степан", "стефан"]]})
    assert norm("Стефан") == "степан"


@pytest.mark.char
def test_match_word_level_fuzzy():
    """Word-level fuzzy: substring НЕТ, но одно слово достаточно близко.

    full-string «д нижняя никиткино» vs «никеткин» даёт ratio ~38 (<70).
    word «никиткино» vs «никеткин» даёт ratio ~78 (>=70) — сработает вторая
    ветка нечёткости (line return True внутри for w in ...).
    """
    assert match("д нижняя никиткино", "никеткин", 70) is True
    assert match("д нижняя никиткино", "никеткин", 90) is False


@pytest.mark.char
def test_match_full_string_fuzzy_hit():
    """Full-string ratio >= fuzzy -> return True (line 110, не word-level)."""
    assert match("петров", "петроф", 80) is True
    assert match("петров", "петроф", 90) is False