"""Политика ревью: числа (conf, disagreement, blur, text) -> решение.

Заменяет парсинг ТЕКСТОВ причин регулярками (было в app/db.py:_has_low_conf /
_has_high_disag) на прямой разбор числовых метрик. Behavior-preserving по
умолчанию: значения ReviewPolicy совпадают с текущими порогами app/db.py.

POLICY-CHANGE-1 (TASKS_4): hard_conf/hard_disag станут конфигурируемыми
(из config.yaml.indexer) в Phase 2 — сейчас hard-coded 0.45/0.35.
POLICY-CHANGE-2 (TASKS_4): инвертированное условие page-ревью при провале
VLM воспроизведено 1:1 (ветка недостижима — будет исправлено отдельно).
"""
from __future__ import annotations

from dataclasses import dataclass

from .card import RawLine, Record


@dataclass(frozen=True)
class ReviewPolicy:
    """Пороги. Дефолты = текущее поведение app/db.py."""
    flag_conf: float = 0.60
    flag_disag: float = 0.30
    hard_conf: float = 0.45
    hard_disag: float = 0.35
    blur_laplacian: float = 60.0


@dataclass(frozen=True)
class ReviewDecision:
    flag: bool
    priority: int           # 1 = высокий, 2 = обычный
    reasons: tuple[str, ...]


def decide_line(line: RawLine, *, blur: bool = False,
                policy: ReviewPolicy = ReviewPolicy()) -> ReviewDecision:
    """Решение по одной строке HTR из числовых метрик."""
    reasons: list[str] = []
    text_empty = not (line.text or "").strip()
    if text_empty:
        reasons.append("пустое чтение")
    if line.conf is not None and line.conf < policy.flag_conf:
        reasons.append(
            f"уверенность {line.conf:.2f} < {policy.flag_conf}")
    if line.disagreement is not None and line.disagreement > policy.flag_disag:
        reasons.append(
            f"расхождение читателей {line.disagreement:.2f} > "
            f"{policy.flag_disag}")
    if blur:
        reasons.append("смазанный снимок")

    flag = bool(reasons)
    if not flag:
        return ReviewDecision(flag=False, priority=2, reasons=())

    is_hard = (
        text_empty
        or (line.conf is not None and line.conf < policy.hard_conf)
        or (line.disagreement is not None
            and line.disagreement > policy.hard_disag)
    )
    return ReviewDecision(
        flag=True,
        priority=1 if is_hard else 2,
        reasons=tuple(reasons),
    )


def decide_record(rec: Record,
                  line_decisions: dict[int, ReviewDecision],
                  ) -> ReviewDecision:
    """Запись флагится, если хоть одна её строка-источник помечена.

    Отсутствующая ссылка (source_line вне lines) трактуется как «не помечена»
    — как в текущем app/db.py:_ingest_card.
    """
    src = list(rec.source_lines or [])
    if not src:
        return ReviewDecision(
            flag=True, priority=1,
            reasons=("запись без source_lines",),
        )
    flagged = [n for n in src
               if n in line_decisions and line_decisions[n].flag]
    if not flagged:
        return ReviewDecision(flag=False, priority=2, reasons=())

    hard_hit = any(line_decisions[n].priority == 1 for n in flagged)
    reason = "сомнительные строки: " + ",".join(str(n) for n in flagged)
    return ReviewDecision(
        flag=True,
        priority=1 if hard_hit else 2,
        reasons=(reason,),
    )


def decide_page(*, page_flag: bool, vlm_notes: list[str],
                mode: str, vlm_ok: bool, has_records: bool,
                ) -> ReviewDecision | None:
    """Решение по странице. None = нет причин для page-ревью.

    Воспроизводит ТЕКУЩУЮ логику app/db.py::_ingest_card (page_reasons).
    """
    reasons: list[str] = []
    if vlm_notes:
        reasons.extend(vlm_notes)
    if page_flag:
        reasons.append("более половины строк помечено")
    # POLICY-CHANGE-2 ИСПОЛНЕНО (аудит 2026-11-07): раньше условие было
    # инвертировано (has_records вместо not has_records) — ветка была
    # недостижима, страницы с полностью проваленным VLM молча терялись
    # для ручной проверки.
    if mode == "htr+vlm" and not vlm_ok and not has_records:
        reasons.insert(0, "VLM не разобрал страницу — записи пусты")
    if not reasons:
        return None
    return ReviewDecision(flag=True, priority=1, reasons=tuple(reasons))