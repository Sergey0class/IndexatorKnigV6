"""Тесты fsbooks/domain/review_policy.py."""
from __future__ import annotations

import pytest

from fsbooks.domain.card import Person2, RawLine, Record
from fsbooks.domain.review_policy import (
    ReviewDecision, ReviewPolicy,
    decide_line, decide_page, decide_record,
)


# ─────────────────────────── decide_line ──────────────────────────────

@pytest.mark.parametrize("conf,disag,text,blur,exp_flag,exp_prio", [
    # (1) пустая текстовая -> flag, hard (пустое чтение)
    (0.90, 0.05, "",       False, True,  1),
    (0.90, 0.05, "   ",    False, True,  1),
    # (2) ув. ниже flag_conf, но выше hard_conf -> priority 2
    (0.50, 0.05, "abc",    False, True,  2),
    # (3) ув. ниже hard_conf -> priority 1
    (0.40, 0.05, "abc",    False, True,  1),
    # (4) расхождение выше flag_disag, но ниже hard_disag -> priority 2
    (0.90, 0.32, "abc",    False, True,  2),
    # (5) расхождение выше hard_disag -> priority 1
    (0.90, 0.50, "abc",    False, True,  1),
    # (6) обе метрики в норме -> без флага
    (0.90, 0.05, "abc",    False, False, 2),
    # (7) blur -> flag, но не hard (метрики в норме)
    (0.90, 0.05, "abc",    True,  True,  2),
    # (8) blur + низкая ув. -> hard (низкая ув.)
    (0.40, 0.05, "abc",    True,  True,  1),
    # (9) conf=None, text пустой -> flag, hard
    (None, 0.05, "",       False, True,  1),
    # (10) conf=None, text ок -> нет флага по conf
    (None, 0.05, "abc",    False, False, 2),
])
def test_decide_line_table(conf, disag, text, blur, exp_flag, exp_prio):
    line = RawLine(n=1, text=text, conf=conf, disagreement=disag)
    d = decide_line(line, blur=blur)
    assert d.flag is exp_flag
    assert d.priority == exp_prio


@pytest.mark.char
def test_decide_line_reasons_content():
    line = RawLine(n=1, text="abc", conf=0.4, disagreement=0.5)
    d = decide_line(line)
    assert any("уверенность" in r for r in d.reasons)
    assert any("расхождение" in r for r in d.reasons)


@pytest.mark.char
def test_decide_line_no_reasons_when_clean():
    line = RawLine(n=1, text="abc", conf=0.9, disagreement=0.05)
    d = decide_line(line)
    assert d.flag is False
    assert d.reasons == ()


@pytest.mark.char
def test_decide_line_custom_policy():
    policy = ReviewPolicy(flag_conf=0.9, flag_disag=0.1,
                          hard_conf=0.5, hard_disag=0.5)
    line = RawLine(n=1, text="abc", conf=0.85, disagreement=0.05)
    d = decide_line(line, policy=policy)
    assert d.flag is True               # 0.85 < 0.9
    assert d.priority == 2              # 0.85 > 0.5


# ────────────────────────── decide_record ─────────────────────────────

@pytest.mark.char
def test_record_no_source_lines_flagged_hard():
    r = Record(n=1, source_lines=[])
    d = decide_record(r, line_decisions={})
    assert d.flag is True
    assert d.priority == 1
    assert "запись без source_lines" in d.reasons


@pytest.mark.char
def test_record_all_lines_clean():
    r = Record(n=1, source_lines=[1, 2])
    lines = {1: ReviewDecision(False, 2, ()),
             2: ReviewDecision(False, 2, ())}
    d = decide_record(r, lines)
    assert d.flag is False
    assert d.priority == 2


@pytest.mark.char
def test_record_any_line_flagged_priority2():
    r = Record(n=1, source_lines=[1, 2])
    lines = {1: ReviewDecision(True, 2, ("x",)),
             2: ReviewDecision(False, 2, ())}
    d = decide_record(r, lines)
    assert d.flag is True
    assert d.priority == 2
    assert d.reasons == ("сомнительные строки: 1",)


@pytest.mark.char
def test_record_hard_priority_propagates():
    r = Record(n=1, source_lines=[1, 2, 3])
    lines = {1: ReviewDecision(True, 2, ("a",)),
             2: ReviewDecision(True, 1, ("b",)),   # hard
             3: ReviewDecision(False, 2, ())}
    d = decide_record(r, lines)
    assert d.flag is True
    assert d.priority == 1
    assert d.reasons == ("сомнительные строки: 1,2",)


@pytest.mark.char
def test_record_missing_decisions_ignored():
    """Отсутствующие в line_decisions не флагятся (поведение app/db.py)."""
    r = Record(n=1, source_lines=[7, 8])
    d = decide_record(r, line_decisions={})
    assert d.flag is False


# ─────────────────────────── decide_page ──────────────────────────────

@pytest.mark.char
def test_page_no_reasons_returns_none():
    d = decide_page(page_flag=False, vlm_notes=[],
                    mode="htr+vlm", vlm_ok=True, has_records=True)
    assert d is None


@pytest.mark.char
def test_page_flag_half_lines():
    d = decide_page(page_flag=True, vlm_notes=[],
                    mode="htr+vlm", vlm_ok=True, has_records=True)
    assert d.flag is True
    assert "более половины строк помечено" in d.reasons


@pytest.mark.char
def test_page_vlm_notes_propagate():
    d = decide_page(page_flag=False, vlm_notes=["заметка 1", "заметка 2"],
                    mode="htr+vlm", vlm_ok=True, has_records=True)
    assert d.flag is True
    assert "заметка 1" in d.reasons
    assert "заметка 2" in d.reasons


@pytest.mark.char
def test_page_vlm_failed_with_records_no_false_reason():
    """POLICY-CHANGE-2 ИСПОЛНЕН (аудит 2026-11-07): VLM упал, но записи
    ЕСТЬ (частичный успех) — ложная причина «записи пусты» не добавляется."""
    d = decide_page(page_flag=False, vlm_notes=[],
                    mode="htr+vlm", vlm_ok=False, has_records=True)
    assert d is None


@pytest.mark.char
def test_page_vlm_failed_without_records_flagged():
    """POLICY-CHANGE-2 ИСПОЛНЕН (аудит 2026-11-07): реальная ситуация —
    VLM упал и записей нет — раньше молча терялась для ручной проверки."""
    d = decide_page(page_flag=False, vlm_notes=[],
                    mode="htr+vlm", vlm_ok=False, has_records=False)
    assert d is not None
    assert "VLM не разобрал страницу — записи пусты" in d.reasons


@pytest.mark.char
def test_page_htr_mode_ignores_vlm():
    """mode=htr: VLM не вызывался, vlm_ok=False игнорируется."""
    d = decide_page(page_flag=False, vlm_notes=[],
                    mode="htr", vlm_ok=False, has_records=False)
    assert d is None