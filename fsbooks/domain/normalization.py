"""Нормализация дореволюционной орфографии + нечёткое сравнение.

Принципы (PLAN.md §2.1, §5):
  • этот модуль НИЧЕГО не импортирует из fsbooks.application/infra/presentation
    и НЕ читает файлы: правила вариантов передаются явно через set_variants();
  • одни и те же правила применяются и к данным (при индексации), и к запросам
    (при поиске) — иначе «Савельевъ» не найдёт «савельев»;
  • поведение зафиксировано characterization-тестами (tests/unit/test_normalize.py)
    и перенесено сюда 1:1 в Phase 1.

Применение в приложении (Phase 2): composition root прочитает
config.yaml.normalization и вызовет set_variants(cfg["normalization"]) при
старте и после каждой правки конфига.

Замечание: глобальное состояние (_variants/_enabled) сохранено 1:1 из
app/normalize.py. Переезд на класс Normalizer — TASKS_4 (Phase 2+), не в этом
переносе: «смысл не меняем».
"""
from __future__ import annotations

import re
import threading

try:  # быстрый нечёткий поиск, если установлен
    from rapidfuzz import fuzz as _fuzz

    def _ratio(a: str, b: str) -> int:
        return int(_fuzz.ratio(a, b))
except ImportError:  # pragma: no cover  (rapidfuzz обязателен в prod)  # запасной вариант без зависимостей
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
    """Загрузить правила из cfg["variants"] и cfg["enabled"] (оба опциональны).

    Вызывается ЯВНО из composition root (Phase 2). Domain не должен сам
    читать config.yaml при импорте — иначе невозможно тестировать и нарушается
    правило слоёв PLAN.md §2.1.
    """
    global _variants, _enabled
    groups = cfg.get("variants") or []
    mapping: dict[str, str] = {}
    for group in groups:
        words = [str(w).strip().lower() for w in group if str(w).strip()]
        if not words:
            continue
        canon = words[0]
        for w in words:
            mapping[w] = canon
    # FIX-RACE-4 (аудит 2026-11-07): _enabled раньше писался ДО захвата
    # лока, а norm() читал его без лока — при горячей правке конфига новое
    # enabled могло примениться к старым _variants. Обе записи — под локом.
    with _lock:
        _variants = mapping
        _enabled = bool(cfg.get("enabled", True))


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
    """Пословное правило v6.3.0 (K-SRCH-001): слово w соответствует терму t.

      • w == t — точное слово;
      • w начинается с t при len(t) ≥ 4 — падежи данных
        («иван» находит «ивановой», «иванович»);
      • t начинается с w при len(w) ≥ 5 — падежи/обрубки запроса против
        канонического значения («красновидовой» находит «красновидов»);
        порог 5 отсекает обрубки чтения в данных («ди», «в», «ла» больше
        не ловят «димитрий»/«владимир» — полный прогон 2026-11-16: страница
        29-R с отчеством «В.» матчилась на «владимир» в 4 из 4 случаев);
      • нечётко при len(t) ≥ 4 и len(w) ≥ 4 («мария»~«марья» при fuzzy=80).

    Голая подстрока внутри слова ЗАПРЕЩЕНА: «анна» не находит
    «жалованнаго», «лет» — «жилетъ» (проба на 88 карточках прогона:
    27/27 ложных страниц по токену «лет» — все убраны этим правилом).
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

    Значение (ф/и/о, место — может быть многословным) соответствует
    запросу, если: совпало любое слово значения с (однословным)
    запросом по _word_match; при многословном запросе — любое
    слово-к-слову в обе стороны («никиткина» против «д нижняя
    никиткина»); значение целиком равно запросу или начинается с
    него; значение целиком нечётко похоже на запрос.

    Прежнее поведение (двусторонняя подстрока любой длины + нечёткость
    по словам ≥ 4 без порога на терм) давало три класса ложных страниц
    в полном прогоне 2026-11-16: подстроки внутри чужих слов, матч
    коротких обрубков значений против длинных запросов и нечёткий шум
    коротких термов — разбор в fsbooks_v630_архитектура.docx §5.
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
    # запрос-фраза как префикс значения («иван сид» → «иван сидоров»)
    if len(query_n) >= 4 and value_n.startswith(query_n):
        return True
    if fuzzy > 0 and _ratio(value_n, query_n) >= fuzzy:
        return True
    return False


def ratio(a: str, b: str) -> int:
    return _ratio(a, b)