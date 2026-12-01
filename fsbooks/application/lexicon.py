# -*- coding: utf-8 -*-
"""v6.1 (P2-10): словарь книги — подсказки «вероятно, опечатка → вариант».

Двухпроходная идея патчноута: после первого прогона у книги есть частотный
словарь сущностей (фамилии/топонимы из записей). Редкая сущность
(встречена 1 раз), отличающаяся от частой (>= 3 раз) на 1–2 правки при
совпадении первой буквы — вероятная ошибка распознавания. Ничего не
правим автоматически: только флаги для UI (бьёт в кейс «Нижне Никиткиной»
против «Нижне Никитинской»).

Guard len >= 4 — та же rapidfuzz-асимметрия, что в I.5 (короткие строки
матчатся кем попало).
"""
from __future__ import annotations

import json
from collections import Counter

from fsbooks.domain.normalization import norm

_MIN_LEN = 4
_MAX_FREQ = 1          # «редкая» = встречена ровно столько раз
_MIN_FREQ_REF = 3      # «частая» — кандидат на правильное написание
# 3, а не 1–2 из патчноута: его же целевой кейс —
# «никиткиной»/«никитинской» и «нижне никиткиной»/«нижне никитской» —
# оба d=3; при guard'ах (первая буква + len>=4 + только UI-подсказка)
# доля ложных срабатываний приемлема
_MAX_DIST = 3


def _lev(a: str, b: str) -> int:
    try:
        from rapidfuzz.distance import Levenshtein
        return int(Levenshtein.distance(a, b))
    except Exception:                                # pragma: no cover
        return _MAX_DIST + 1


def book_lexicon_hints(conn, book_id: int, page_entities: list[dict],
                       *, limit: int = 10) -> list[dict]:
    """Подсказки по сущностям ОДНОЙ страницы против словаря всей книги.

    page_entities: [{"kind": "surname"|"settlement", "value": "Никиткиной"}]
    Возвращает [{"kind", "value", "suggestion", "freq"}] — не более limit.
    """
    if not page_entities:
        return []
    # частотный словарь книги: фамилии (persons2.f) + поселения
    # (records.settlement + places.value)
    freq: Counter = Counter()
    for r in conn.query(
            "SELECT fn FROM persons2 WHERE book_id=? AND fn != ''",
            (int(book_id),)):
        v = (r["fn"] or "").strip()
        if len(v) >= _MIN_LEN:
            freq[v] += 1
    for r in conn.query(
            "SELECT settlement FROM records WHERE book_id=?"
            " AND settlement != ''", (int(book_id),)):
        v = norm(r["settlement"] or "")
        if len(v) >= _MIN_LEN:
            freq[v] += 1
    for r in conn.query(
            "SELECT value_n FROM places WHERE book_id=? AND value_n != ''",
            (int(book_id),)):
        v = (r["value_n"] or "").strip()
        if len(v) >= _MIN_LEN:
            freq[v] += 1
    if not freq:
        return []

    frequent = {v: c for v, c in freq.items() if c >= _MIN_FREQ_REF}
    if not frequent:
        return []
    # индекс по первой букве — быстрая проверка кандидатов
    by_first: dict[str, list[str]] = {}
    for v in frequent:
        by_first.setdefault(v[0], []).append(v)

    hints: list[dict] = []
    seen: set[str] = set()
    for ent in page_entities:
        v = norm(str(ent.get("value") or ""))
        if len(v) < _MIN_LEN or v in seen:
            continue
        seen.add(v)
        if freq.get(v, 0) > _MAX_FREQ:
            continue                      # частая — не трогаем
        best = None
        for cand in by_first.get(v[0], ()):  # та же первая буква
            d = _lev(v, cand)
            if 1 <= d <= _MAX_DIST and len(cand) >= _MIN_LEN:
                if best is None or d < best[1]:
                    best = (cand, d)
        if best:
            hints.append({
                "kind": str(ent.get("kind") or "value"),
                "value": str(ent.get("value") or ""),
                "suggestion": best[0],
                "freq": frequent[best[0]],
            })
        if len(hints) >= limit:
            break
    return hints


def page_entities_from_records(records: list[dict],
                               persons2: list[dict]) -> list[dict]:
    """Сущности страницы для проверки: фамилии людей + поселения записей."""
    out: list[dict] = []
    for r in records or []:
        s = str(r.get("settlement") or "").strip()
        if s:
            out.append({"kind": "settlement", "value": s})
    for p in persons2 or []:
        f = str(p.get("f") or "").strip()
        if f:
            out.append({"kind": "surname", "value": f})
    return out


def hints_json(hints: list[dict]) -> str:
    return json.dumps(hints, ensure_ascii=False)
