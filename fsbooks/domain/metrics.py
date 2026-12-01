# -*- coding: utf-8 -*-
"""Метрики качества распознавания (CER/WER).

Перенесены из bench/run_htr.py (Stage 1, B-BUG-4/5): bench-скрипты
исследования убраны из продакшн-дерева, а честность метрик остаётся
под защитой регрессионных тестов (tests/regression/test_stage1_fixes.py).
"""
from __future__ import annotations

import statistics as st


def cer_wer(hyp: str, ref: str) -> tuple[float | None, float | None]:
    """CER по Левенштейну. Пустой ref -> (None, None): строка исключается
    из статистики (раньше давала 0.0 — «идеальное» совпадение, B-BUG-4)."""
    from rapidfuzz.distance import Levenshtein
    h = (hyp or "").strip()
    r = (ref or "").strip()
    if not r:
        return None, None
    c = Levenshtein.distance(h, r) / max(1, len(r))
    return c, c  # wer для одной строки = cer


def mean_or_none(xs: list) -> float | None:
    """Среднее по списку без StatisticsError на пустом (B-BUG-5)."""
    xs = [x for x in xs if x is not None]
    return st.mean(xs) if xs else None