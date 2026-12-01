# -*- coding: utf-8 -*-
"""app/normalize.py — нормализация дореволюционной орфографии + нечёткий поиск.

norm("Савельевъ") == norm("савельев"); словарные варианты (Стефан/Степан)
сводятся к канону. Одни и те же правила применяются и к данным, и к запросам.
"""
from __future__ import annotations

import re
import threading

try:  # быстрый нечёткий поиск, если установлен
    from rapidfuzz import fuzz as _fuzz

    def _ratio(a: str, b: str) -> int:
        return int(_fuzz.ratio(a, b))
except ImportError:  # запасной вариант без зависимостей
    def _levenshtein(a: str, b: str) -> int:
        if a == b:
            return 0
        if not a or not b:
            return max(len(a), len(b))
        prev = list(range(len(b) + 1))
        for i, ca in enumerate(a, 1):
            cur = [i]
            for j, cb in enumerate(b, 1):
                cur.append(min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (ca != cb)))
            prev = cur
        return prev[-1]

    def _ratio(a: str, b: str) -> int:
        if not a and not b:
            return 100
        d = _levenshtein(a, b)
        return int(round(100 * (1 - d / max(len(a), len(b)))))

# ѣ→е, і→и, ѳ→ф, ѵ→и, ё→е, ъ убираем, точки/кавычки убираем
_CHAR_MAP = str.maketrans({
    "ѣ": "е", "Ѣ": "е", "і": "и", "І": "и", "ѳ": "ф", "Ѳ": "ф",
    "ѵ": "и", "Ѵ": "и", "ё": "е", "Ё": "е", "ъ": "", "Ъ": "",
    ".": "", ",": "", '"': "", "'": "", "`": "", "«": "", "»": "",
})

_lock = threading.Lock()
_variants: dict[str, str] = {}
_enabled = True


def set_variants(cfg: dict) -> None:
    """Загрузка правил из config: normalization.{enabled, variants}."""
    global _variants, _enabled
    groups = cfg.get("variants") or []
    _enabled = bool(cfg.get("enabled", True))
    mapping: dict[str, str] = {}
    for group in groups:
        words = [str(w).strip().lower() for w in group if str(w).strip()]
        if not words:
            continue
        canon = words[0]
        for w in words:
            mapping[w] = canon
    with _lock:
        _variants = mapping


def norm(s: str) -> str:
    """Нормализованная форма: нижний регистр, современная орфография, словарь."""
    if not s:
        return ""
    t = str(s).strip().lower().translate(_CHAR_MAP)
    t = re.sub(r"[-_]+", " ", t)
    t = re.sub(r"\s+", " ", t).strip()
    if not _enabled:
        return t
    with _lock:
        if _variants:
            t = " ".join(_variants.get(w, w) for w in t.split(" "))
    return t


def _word_match(w: str, t: str, fuzzy: int = 0) -> bool:
    """Пословное правило v6.3.0 (K-SRCH-001) — зеркало fsbooks.domain.

    Слово w соответствует терму t: точное равенство; w начинается с t
    при len(t) ≥ 4 (падежи данных); t начинается с w при len(w) ≥ 5
    (падежи запроса, обрубки «ди»/«в» отсечены); нечётко при len ≥ 4
    с обеих сторон. Голая подстрока внутри слова запрещена.
    """
    if w == t:
        return True
    if len(t) >= 4 and w.startswith(t):
        return True
    if len(w) >= 5 and t.startswith(w):
        return True
    if fuzzy > 0 and len(t) >= 4 and len(w) >= 4 and _ratio(w, t) >= fuzzy:
        return True
    return False


def match(value_n: str, query_n: str, fuzzy: int = 0) -> bool:
    """Совпадение нормализованных строк — ПОСЛОВНОЕ (v6.3.0, K-SRCH-001).

    Зеркало fsbooks.domain.normalization.match (легаси-слой app/):
    слово значения против однословного запроса; при многословном
    запросе — слово-к-слову в обе стороны; равенство; префикс
    значения запросом-фразой; нечёткое совпадение значения целиком.
    Двусторонняя подстрока убрана — она давала ложные страницы
    поиска (разбор в архитектуре v6.3.0 §5).
    """
    if not query_n:
        return True
    if not value_n:
        return False
    if value_n == query_n:
        return True
    vw = value_n.split(" ")
    qw = query_n.split(" ")
    if len(qw) == 1:
        if any(_word_match(w, query_n, fuzzy) for w in vw):
            return True
    else:
        for q in qw:
            for v in vw:
                if _word_match(v, q, fuzzy) or _word_match(q, v, fuzzy):
                    return True
    if len(query_n) >= 4 and value_n.startswith(query_n):
        return True
    if fuzzy > 0 and _ratio(value_n, query_n) >= fuzzy:
        return True
    return False


def ratio(a: str, b: str) -> int:
    return _ratio(a, b)


# Варианты имён грузим из config.yaml сразу при импорте (чтобы norm()
# работал и сам по себе, без вызова sync).
try:
    from . import config as _cfg  # noqa: E402

    set_variants(_cfg.load().get("normalization", {}))
except Exception:  # конфиг может отсутствовать/быть битым — не мешаем работе
    pass