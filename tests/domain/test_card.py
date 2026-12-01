"""Тесты fsbooks/domain/card.py.

Включают characterization существующих фикстур (v1_ok_simple, v1_failed_real,
v21_ok_simple) + v3 + extract_json (эквивалентен parse_model_json).
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from fsbooks.domain.card import (
    BadJSON, Card, CardParseError, RawLine, Record, Person2,
    extract_json, parse_card, parse_card_v1, parse_card_v21, parse_card_v3,
)

FIX = Path(__file__).resolve().parents[1] / "fixtures" / "cards"


def _load(name: str) -> dict:
    return json.loads((FIX / name).read_text(encoding="utf-8"))


# ─────────────────────── characterization v1 ──────────────────────────

@pytest.mark.char
def test_parse_v1_ok():
    card = parse_card(_load("v1_ok_simple.json"))
    assert isinstance(card, Card)
    assert card.schema_version == "1"
    assert card.ok is True
    assert card.page_id == "0001"
    assert card.book == "Test"
    assert len(card.data.persons) == 3
    assert card.data.persons[0].f == "Петровъ"
    assert card.data.settlements == ["д. Нижняя Никиткина"]
    assert card.data.uezdy == ["Балаганский"]
    assert card.data.gubernii == ["Иркутская"]
    assert card.data.years == [1880, 1881]
    assert card.data.raw_lines == []
    assert card.data.records == []


@pytest.mark.char
def test_parse_v1_failed():
    card = parse_card(_load("v1_failed_real.json"))
    assert card.ok is False
    assert card.page_id == "1"
    assert card.error.startswith("HTTPSConnectionPool")
    assert card.data.persons == []
    assert card.data.raw_lines == []


# ─────────────────────── characterization v2.1 ────────────────────────

@pytest.mark.char
def test_parse_v21_ok():
    card = parse_card(_load("v21_ok_simple.json"))
    assert card.schema_version == "2.1"
    assert card.page_id == "0037-L"
    assert len(card.data.raw_lines) == 3
    assert card.data.raw_lines[2].flag is True
    assert card.data.raw_lines[2].conf == 0.40
    assert card.data.raw_lines[2].disagreement == 0.40
    assert "уверенность" in card.data.raw_lines[2].flag_reasons[0]

    assert len(card.data.records) == 1
    assert card.data.records[0].household_no == "1"
    assert card.data.records[0].source_lines == [1, 2, 3]
    assert len(card.data.records[0].persons) == 2
    assert card.data.records[0].persons[0].age == 45
    assert card.data.records[0].persons[0].age_prev == 44
    assert card.data.records[0].persons[1].relation == "сын"

    assert card.data.meta.mode == "htr+vlm"
    assert card.data.review.flagged_lines == [3]
    assert card.data.review.page_flag is False


# ───────────────────────────── v3 ─────────────────────────────────────

@pytest.mark.char
def test_parse_v3_adds_image_sha():
    raw = _load("v21_ok_simple.json")
    raw["schema_version"] = "3"
    raw["image_sha256"] = "ab12cd34ef56"
    raw["data"]["meta"]["vlm"]["stage"] = "fast"
    card = parse_card(raw)
    assert card.schema_version == "3"
    assert card.image_sha256 == "ab12cd34ef56"
    assert card.data.meta.vlm["stage"] == "fast"
    # данные v2.1 не потеряны
    assert len(card.data.raw_lines) == 3
    assert len(card.data.records) == 1


# ───────────────────────── эвристика версий ───────────────────────────

@pytest.mark.char
def test_heuristic_raw_lines_means_v21():
    raw = _load("v21_ok_simple.json")
    raw.pop("schema_version", None)
    card = parse_card(raw)
    assert card.schema_version == "2.1"
    assert len(card.data.raw_lines) == 3


@pytest.mark.char
def test_heuristic_no_raw_lines_means_v1():
    raw = _load("v1_ok_simple.json")
    raw.pop("schema_version", None)
    card = parse_card(raw)
    assert card.schema_version == "1"


# ────────────────────────── edge-cases ────────────────────────────────

@pytest.mark.char
def test_parse_non_dict_raises():
    with pytest.raises(CardParseError, match="должна быть dict"):
        parse_card("не dict")
    with pytest.raises(CardParseError):
        parse_card(None)
    with pytest.raises(CardParseError):
        parse_card([])


@pytest.mark.char
def test_parse_empty_page_id_diagnostic():
    """CHAR-FIND-1: не пустой page_id -> добавлен diagnostic error, ok сохраняется."""
    raw = _load("v1_ok_simple.json")
    raw["page_id"] = ""
    card = parse_card(raw)
    assert card.page_id == ""
    assert card.ok is True             # ok НЕ форсится False
    assert "нет page_id" in card.error


@pytest.mark.char
def test_parse_years_mixed_types():
    raw = _load("v1_ok_simple.json")
    raw["data"]["years"] = [1880, "1881", "abc", None, True, 1882]
    card = parse_card(raw)
    # 1880 и 1882 — int; "1881" — str -> 1881; "abc"/None/True — отброшены
    assert card.data.years == [1880, 1881, 1882]


@pytest.mark.char
def test_parse_data_not_dict_is_empty():
    raw = _load("v1_ok_simple.json")
    raw["data"] = "not a dict"
    card = parse_card(raw)
    assert card.data.transcription == ""
    assert card.data.persons == []


@pytest.mark.char
def test_card_keeps_raw():
    """Pydantic v2 deep-copies dict-поле при валидации: identity не
    сохраняется, но данные (semantic) равны. Плюс mutation-check фиксирует
    гарантию: Card.raw не видит мутаций исходного dict."""
    raw = _load("v1_ok_simple.json")
    card = parse_card(raw)
    assert card.raw == raw
    assert card.raw["page_id"] == "0001"
    # мутируем ИСХОДНЫЙ dict — Card.raw остаётся снимком
    raw["page_id"] = "MUTATED"
    assert card.raw["page_id"] == "0001"


# ──────────────────────── extract_json (v1) ───────────────────────────

@pytest.mark.char
def test_extract_json_clean():
    assert extract_json('{"a": 1}') == {"a": 1}


@pytest.mark.char
def test_extract_json_fenced():
    assert extract_json('```json\n{"a": 1}\n```') == {"a": 1}
    assert extract_json('```\n{"a": 1}\n```') == {"a": 1}


@pytest.mark.char
def test_extract_json_chatter():
    assert extract_json('Вот:\n{"a": 1, "b": [2]}\nГотово') == {"a": 1, "b": [2]}


@pytest.mark.char
def test_extract_json_missing_raises():
    with pytest.raises(BadJSON, match="нет JSON"):
        extract_json("ничего")


@pytest.mark.char
def test_extract_json_array_raises_early():
    """CHAR-FIND-2 (characterization): массив '[1,2]' не содержит '{' -> ранний отказ."""
    with pytest.raises(BadJSON, match="нет JSON"):
        extract_json("[1, 2, 3]")


@pytest.mark.char
def test_extract_json_broken_raises():
    with pytest.raises(BadJSON):
        extract_json('{"a": }')


# ─────────────────────────── модели ───────────────────────────────────

@pytest.mark.char
def test_raw_line_extra_allowed():
    line = RawLine(n=1, text="abc", unknown_field="xyz")
    assert line.n == 1
    assert line.text == "abc"
    assert getattr(line, "unknown_field", None) == "xyz"


@pytest.mark.char
def test_person2_defaults():
    p = Person2(f="Ивановъ", i="Пётръ")
    assert p.o == ""
    assert p.age is None
    assert p.source_lines == []


@pytest.mark.char
def test_record_persons_coerced():
    r = Record(n=1, persons=[{"f": "A"}, {"f": "B", "i": "C"}])
    assert len(r.persons) == 2
    assert r.persons[0].f == "A"
    assert r.persons[1].i == "C"


@pytest.mark.char
def test_parse_str_list_skips_none_and_empty():
    """_str_list_safe: None/пустые/пробельные отброшены, int -> str."""
    raw = _load("v1_ok_simple.json")
    raw["data"]["settlements"] = [None, "д. Нижняя", "", "   ", 123, None]
    raw["data"]["uezdy"] = [None, None]
    raw["data"]["gubernii"] = ["", "  ", "Иркутская"]
    card = parse_card(raw)
    assert card.data.settlements == ["д. Нижняя", "123"]
    assert card.data.uezdy == []
    assert card.data.gubernii == ["Иркутская"]