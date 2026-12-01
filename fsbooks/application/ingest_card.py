# -*- coding: utf-8 -*-
"""Одна карточка индексации -> все таблицы БД. Одна транзакция.

Заменяет app/db.py::_ingest_card (Phase 2e переключит composition root на
этот модуль). Поведение 1:1 с characterization (tests/integration/test_ingest.py):
    • cards   — одна строка (ok/error/transcription[:200000]/ts/schema_version);
    • v1-совместимые persons/places/years — для ОБЕИХ версий карточки;
    • v2.1: lines+fts, records, persons2, флаги строк/записей/людей;
    • ok=False — только cards-строка, остальное не пишется;
    • повторный upsert идемпотентен.

v6.2.0 (UI-REM-1): очередь ручной проверки (review_queue) удалена вместе
с разделом «Проверка». Флаги строк/записей (lines.flag и т.д.) СОХРАНЯЮТСЯ —
это индикаторы качества на странице в UI; таблица review_queue в схеме
оставлена (данные боевой базы не трогаем), но больше не пишется/не читается.

Гибрид флага строки (POLICY-CHANGE-3):
    flag = card.flag OR decide_line.flag
    reasons = card.flag_reasons если флаг пришёл из карточки; иначе из calc.
Это гарантирует: ноутбук знает про blur/уникальные эвристики — не теряем;
fs_books добавляет строгие проверки conf/disag — улучшаем.
"""
from __future__ import annotations

from dataclasses import dataclass

from fsbooks.domain.card import Card, RawLine, parse_card
from fsbooks.domain.normalization import norm
from fsbooks.domain.person_repair import repair_person
from fsbooks.domain.review_policy import (
    ReviewDecision, ReviewPolicy, decide_line, decide_record,
)
from fsbooks.infra.telemetry import get_writer as _tel_writer
from fsbooks.ports.connection import Connection
from fsbooks.ports.repositories import CardRepo
from fsbooks.ports.repositories_v21 import (
    LineRepo, Person2Repo, RecordRepo,
)

# v6.3.2 (Q-1): телеметрия ремонта персон — сколько/какие правки
# применились при ingest (калибровка правил и промпта Q-2).
_TEL = _tel_writer("ingest_telemetry")


def _bbox_near_edge(bbox, side: str, edge: float = 0.08) -> bool:
    """bbox (нормализованный 0..1) прижат к краю страницы? Пиксельные
    bbox (>1.5) не оцениваем — консервативно False."""
    if not (isinstance(bbox, (list, tuple)) and len(bbox) == 4):
        return False
    try:
        x1, _y1, x2, _y2 = (float(v) for v in bbox)
    except (TypeError, ValueError):
        return False
    if max(abs(x1), abs(x2)) > 1.5:
        return False                      # пиксели — не наша метрика
    return x1 <= edge if side == "left" else x2 >= 1.0 - edge


def _drop_seam_duplicates(new_lines: list[RawLine],
                          twin_lines: list[dict], *, edge: float = 0.08,
                          min_len: int = 4) -> list[RawLine]:
    """v6.1 (P1-4): дубли у шва перекрытия -L/-R.

    Умная резка разворота даёт перекрытие 2.5%: строка у корешка
    попадает в ОБЕ половины. Гасим дубли ТОЛЬКО при точном совпадении
    нормализованного текста (len >= 4 — guard rapidfuzz-асимметрии),
    когда ОБЕ строки прижаты к шву (-R: левый край; -L-близнец:
    правый). Номера оставшихся строк НЕ пересчитываются (пропуски
    допустимы) — source_lines записей остаются валидными.
    """
    if not new_lines or not twin_lines:
        return list(new_lines)
    seam_texts = [norm(l.get("text") or "")
                  for l in twin_lines
                  if _bbox_near_edge(l.get("bbox"), "right", edge)]
    seam_texts = [t for t in seam_texts if t]
    if not seam_texts:
        return list(new_lines)
    seam_set = set(seam_texts)
    out: list[RawLine] = []
    for ln in new_lines:
        near = _bbox_near_edge(ln.bbox_norm or ln.bbox, "left", edge)
        t = norm(ln.text or "")
        if not (near and len(t) >= min_len):
            out.append(ln)
            continue
        if t in seam_set:
            continue                     # точный дубль у шва — гасим
        # одна и та же физическая строка у корешка читается с разным
        # контекстом («Никиткиной» vs «Нижне Никиткиной») — нечёткое
        # вхождение (partial_ratio, строка >= 6 символов, ОБЕ у шва)
        if len(t) >= 6:
            try:
                from rapidfuzz import fuzz
                if any(fuzz.partial_ratio(t, s) >= 90 for s in seam_texts):
                    continue
            except Exception:                         # pragma: no cover
                pass
        out.append(ln)
    return out


@dataclass(frozen=True)
class IngestRepos:
    """Все репозитории, нужные ingest_card. Composition root собирает."""
    card: CardRepo
    line: LineRepo
    record: RecordRepo
    person2: Person2Repo


@dataclass(frozen=True)
class IngestResult:
    is_v21: bool
    ok: bool


def _line_decision(ln: RawLine, blur: bool,
                   policy: ReviewPolicy) -> ReviewDecision:
    """Гибрид: card.flag (ноутбук) + decide_line (из чисел) — POLICY-CHANGE-3."""
    calc = decide_line(ln, blur=blur, policy=policy)
    if ln.flag:
        # карточка пометила — сохраняем flag, приоритет уточняем из чисел
        prio = 1 if calc.priority == 1 else 2
        reasons = tuple(ln.flag_reasons) if ln.flag_reasons else calc.reasons
        return ReviewDecision(flag=True, priority=prio, reasons=reasons)
    if calc.flag:
        return calc
    return ReviewDecision(flag=False, priority=2, reasons=())


def ingest_card(
    conn: Connection,
    book_id: int,
    page_id: str,
    raw_card: dict,
    repos: IngestRepos,
    *,
    policy: ReviewPolicy = ReviewPolicy(),
) -> IngestResult:
    """Одна карточка — одна транзакция. Возвращает IngestResult."""
    card: Card = parse_card(raw_card)
    is_v21 = card.schema_version in ("2.1", "3")

    with conn.transaction():
        _run(conn, book_id, page_id, card, is_v21, repos, policy)

    return IngestResult(is_v21=is_v21, ok=bool(card.ok))


def _run(conn: Connection, book_id: int, page_id: str, card: Card,
         is_v21: bool, repos: IngestRepos, policy: ReviewPolicy) -> None:
    # 1. Стереть старые данные для этой страницы
    repos.card.delete_page(book_id, page_id)
    if is_v21:
        # FS-BUG-003: line.delete_by_page чистит fts ДО lines
        repos.line.delete_by_page(book_id, page_id)
        repos.record.delete_by_page(book_id, page_id)
        repos.person2.delete_by_page(book_id, page_id)

    # 2. Карточка в cards (в т.ч. при ok=False)
    repos.card.upsert_card(
        book_id, page_id,
        ok=card.ok, error=card.error,
        transcription=card.data.transcription,
        ts=card.ts,
        schema_version=card.schema_version,
    )
    if not card.ok:
        return

    # 3. v1-совместимые таблицы — для ОБЕИХ версий (search опирается на них)
    # v6.3.2 (Q-1): ремонт полей персон ДО записи — relation-слова и
    # топонимы из ф/и/о уходят в relation/в никуда (прогон 2026-11-17:
    # 100+ персон с мусором ломали поиск по именам).
    n_repaired = 0
    for p in card.data.persons:
        acts = repair_person(p)
        if acts:
            n_repaired += 1
    for p in card.data.persons:
        if p.f or p.i or p.o:
            repos.card.insert_person_v1(book_id, page_id, p.f, p.i, p.o)
    for s in card.data.settlements:
        s = (s or "").strip()
        if s:
            repos.card.insert_place(book_id, page_id, "settlement", s)
    for s in card.data.uezdy:
        s = (s or "").strip()
        if s:
            repos.card.insert_place(book_id, page_id, "uezd", s)
    for s in card.data.gubernii:
        s = (s or "").strip()
        if s:
            repos.card.insert_place(book_id, page_id, "gubernia", s)
    for y in card.data.years:
        repos.card.insert_year(book_id, page_id, int(y))

    if not is_v21:
        return

    # 4. Строки HTR + FTS (v6.1 P1-4: у правой половины разворота гасим
    #    дубли строк у шва перекрытия, найденные у левой половины)
    raw_lines = card.data.raw_lines
    if page_id.endswith("-R"):
        twin = page_id[:-2] + "-L"
        try:
            twin_lines = repos.line.list_by_page(book_id, twin)
        except Exception:                             # pragma: no cover
            twin_lines = []
        raw_lines = _drop_seam_duplicates(raw_lines, twin_lines)

    # 5. Решения по строкам (гибрид с флагом ноутбука). v6.2.0 (UI-REM-1):
    #    очередь проверки удалена — ГИБРИДНЫЙ флаг (карточка ИЛИ политика
    #    conf/disag/blur) пишется прямо в lines.flag/flag_reasons: это
    #    единственный индикатор качества строки в UI страницы.
    # v6.1.1 (BUG-03, аудит 2026-11-14): решения строим по
    # ОТФИЛЬТРОВАННОМУ raw_lines: для -R страниц гашеные дубли шва НЕ
    # попадают в lines (и во флаги) — раньше создавали висячие задачи
    # review_queue на несуществующие line_n.
    blur = bool((card.data.meta.page_quality or {}).get("blur", False))
    line_decisions: dict[int, ReviewDecision] = {
        ln.n: _line_decision(ln, blur=blur, policy=policy)
        for ln in raw_lines
    }
    for ln in raw_lines:
        d = line_decisions.get(ln.n)
        if d is not None and d.flag:
            ln.flag = True
            if not ln.flag_reasons and d.reasons:
                ln.flag_reasons = list(d.reasons)
    repos.line.bulk_insert(book_id, page_id, raw_lines)

    # 6. Записи + люди внутри записей
    # POLICY-CHANGE-4: флаги вычисляет use-case (он видит line_decisions);
    # infra просто сохраняет 1/0 — никакой «умной» эвристики в репозитории.
    # v6.3.2 (Q-1): persons2 — тот же ремонт полей, что и у v1-персон
    # (search матчит и тех, и других).
    record_decisions: dict[int, ReviewDecision] = {}
    for rec in card.data.records:
        for p in rec.persons:
            acts = repair_person(p)
            if acts:
                n_repaired += 1
        decision = decide_record(rec, line_decisions)
        record_decisions[rec.n] = decision
        rec.flag = decision.flag
        for p in rec.persons:
            if p.source_lines:
                p.flag = any(
                    n in line_decisions and line_decisions[n].flag
                    for n in p.source_lines
                )
            else:
                p.flag = True
        repos.record.bulk_insert(book_id, page_id, [rec])
        repos.person2.bulk_insert(book_id, page_id, rec.n, rec.persons)

    if n_repaired:
        _TEL.log("person_repaired", page_id=str(page_id),
                 persons=int(n_repaired))

    # 7. Очередь ручной проверки — УДАЛЕНА (v6.2.0 UI-REM-1): раздел
    #    «Проверка» убран из UI/API; флаги строк/записей — достаточный
    #    индикатор качества на странице.