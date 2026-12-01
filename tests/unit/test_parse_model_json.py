"""Characterization: app/indexer.py::parse_model_json."""
from __future__ import annotations

import pytest

from app.indexer import BadJSON, parse_model_json


@pytest.mark.char
def test_clean_json():
    assert parse_model_json('{"a": 1}') == {"a": 1}


@pytest.mark.char
def test_fenced_json():
    assert parse_model_json('```json\n{"a": 1}\n```') == {"a": 1}
    assert parse_model_json('```\n{"a": 1}\n```') == {"a": 1}


@pytest.mark.char
def test_json_with_chatter():
    text = 'Вот ответ:\n{"a": 1, "b": [2]}\nГотово.'
    assert parse_model_json(text) == {"a": 1, "b": [2]}


@pytest.mark.char
def test_missing_json_raises():
    with pytest.raises(BadJSON, match="нет JSON"):
        parse_model_json("тут ничего нет")


@pytest.mark.char
def test_array_is_not_object():
    # characterization: "[1,2,3]" не содержит "{...}" -> срабатывает ранний
    # "нет JSON-объекта", а НЕ "JSON не объект". Ветка isinstance(data, dict)
    # недостижима (после extract {...} json.loads всегда даёт dict) - dead code
    # помечен в TASKS_4 для Phase 2 (parsers).
    with pytest.raises(BadJSON, match="нет JSON"):
        parse_model_json("[1, 2, 3]")


@pytest.mark.char
def test_broken_json_raises():
    with pytest.raises(BadJSON):
        parse_model_json('{"a": }')