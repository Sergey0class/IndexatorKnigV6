"""fsbooks_kaggle.services.structurer_logic: extract_json, validate_records,
build_prompt."""
from __future__ import annotations

import pytest

from fsbooks_kaggle.services.structurer_logic import (
    BadJSON, build_prompt, extract_json, validate_records,
)


# ─────────────────────────── extract_json ────────────────────────────────

@pytest.mark.char
def test_extract_json_from_fenced():
    assert extract_json('```json\n{"a":1}\n```') == {"a": 1}


@pytest.mark.char
def test_extract_json_broken_raises():
    with pytest.raises(BadJSON):
        extract_json("не json")


@pytest.mark.char
def test_extract_json_parity():
    """Горячий фикс 4.0.1: встроенная копия 1:1 с fsbooks.domain.model_json.

    На Kaggle бекендового пакета fsbooks нет (инцидент 2026-11-09,
    logs/vlm.log — ModuleNotFoundError), поэтому extract_json живёт в
    пакете копией; тест держит копии неразведёнными.
    """
    from fsbooks.domain.model_json import BadJSON as BackendBadJSON
    from fsbooks.domain.model_json import extract_json as backend_extract

    cases = ('```json\n{"a": 1}\n```', 'шум {"b": [1, 2]} хвост',
             '{"x": {"y": 2}}', 'совсем не json', '[1, 2]', '')
    for txt in cases:
        try:
            ours, ours_err = extract_json(txt), None
        except BadJSON:
            ours, ours_err = None, "ours"
        try:
            theirs, theirs_err = backend_extract(txt), None
        except BackendBadJSON:
            theirs, theirs_err = None, "theirs"
        assert (ours_err is None) == (theirs_err is None), txt
        assert ours == theirs, txt


# ─────────────────────────── validate_records ────────────────────────────

@pytest.mark.char
def test_validate_empty_records():
    out, notes = validate_records({"records": []}, n_lines=3)
    assert out == []
    assert notes == []


@pytest.mark.char
def test_validate_basic():
    raw = {"records": [{
        "n": 1, "household_no": "1", "settlement": "д. X",
        "source_lines": [1, 2],
        "persons": [
            {"f": "Ивановъ", "i": "Иванъ", "age": 45, "source_lines": [1]},
        ],
    }]}
    out, notes = validate_records(raw, n_lines=3)
    assert len(out) == 1
    assert out[0]["n"] == 1
    assert out[0]["source_lines"] == [1, 2]
    assert out[0]["persons"][0]["f"] == "Ивановъ"
    assert notes == []


@pytest.mark.char
def test_validate_src_out_of_range_dropped():
    raw = {"records": [{
        "n": 1, "source_lines": [999], "persons": [],
    }]}
    out, notes = validate_records(raw, n_lines=3)
    assert out == []
    assert any("вне диапазона" in n for n in notes)


@pytest.mark.char
def test_validate_src_collected_from_persons():
    """Если у записи нет source_lines, но у людей есть — соберём."""
    raw = {"records": [{
        "n": 1, "source_lines": [],
        "persons": [{"f": "A", "source_lines": [1, 2]},
                    {"f": "B", "source_lines": [2]}],
    }]}
    out, notes = validate_records(raw, n_lines=5)
    assert len(out) == 1
    assert out[0]["source_lines"] == [1, 2]
    assert any("собраны из ссылок" in n for n in notes)


@pytest.mark.char
def test_validate_person_without_src_noted():
    raw = {"records": [{
        "n": 1, "source_lines": [1],
        "persons": [{"f": "A", "source_lines": []}],
    }]}
    out, notes = validate_records(raw, n_lines=3)
    assert len(out) == 1
    assert any("без ссылок" in n for n in notes)


@pytest.mark.char
def test_validate_age_warnings():
    """K-QUALITY-009: age 200 и age_prev>age — notes, значения сохранены."""
    raw = {"records": [{
        "n": 1, "source_lines": [1],
        "persons": [
            {"f": "A", "age": 200, "source_lines": [1]},
            {"f": "B", "age": 20, "age_prev": 30, "source_lines": [1]},
        ],
    }]}
    out, notes = validate_records(raw, n_lines=3)
    assert len(out) == 1
    assert out[0]["persons"][0]["age"] == 200
    assert out[0]["persons"][1]["age_prev"] == 30
    assert any("вне 0..120" in n for n in notes)
    assert any("перепутаны столбцы возрастов" in n for n in notes)


# ───────────────────────────── build_prompt ──────────────────────────────

@pytest.mark.char
def test_build_prompt_includes_type_and_lines():
    lines = [{"n": 1, "text": "a", "flag": False},
             {"n": 2, "text": "b", "flag": True}]
    profile = {"unit": "двор", "fields": ["f", "i"],
                "instruction": "прочитать"}
    prompt, schema = build_prompt("исповедка", profile, lines)
    assert "исповедка" in prompt
    assert "двор" in prompt
    assert "1: a" in prompt
    assert "2: b (?)" in prompt
    # 4.0.6: вторым элементом — НАСТОЯЩАЯ JSON Schema для structured
    # outputs (пример-словарь xgrammar молча компилировал в «любой JSON»)
    assert schema["type"] == "object"
    assert "records" in schema["properties"]
    rec = schema["properties"]["records"]["items"]
    assert rec["type"] == "object"
    assert "source_lines" in rec["properties"]
    assert rec["properties"]["source_lines"]["type"] == "array"
    # пример-формата остаётся в тексте промта (модели нужен образец)
    assert "records" in prompt


@pytest.mark.char
def test_build_prompt_empty_lines():
    prompt, _ = build_prompt("X", {}, [])
    assert "(строк нет)" in prompt