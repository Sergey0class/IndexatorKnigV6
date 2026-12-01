"""Characterization: имена файлов карточек (FS-BUG-006)."""
from __future__ import annotations

import pytest

from app.downloader import card_filename, legacy_card_filename


@pytest.mark.char
@pytest.mark.parametrize("pid,expected", [
    ("37-L",    "0037-L.json"),
    ("37-R",    "0037-R.json"),
    ("5",       "0005.json"),
    ("0005",    "0005.json"),
    ("1234",    "1234.json"),
    ("12345",   "12345.json"),
])
def test_card_filename_pads(pid, expected):
    assert card_filename(pid) == expected


@pytest.mark.char
def test_card_filename_nonstandard():
    assert card_filename("abc/x") == "abc_x.json"
    # characterization: пустой page_id -> ".json" (без защитного префикса).
    # Не баг текущего кода (page_id не бывает пустым); edge-case в TASKS_4.
    assert card_filename("") == ".json"


@pytest.mark.char
@pytest.mark.parametrize("pid,expected", [
    # legacy_card_filename = "какое unpadded имя могло бы лежать на диске"
    # (для unlink старого файла при сохранении нового padded). Поэтому для
    # padded-входа результат НЕ None - это имя для cleanup.
    ("37-L",    "37-L.json"),
    ("5",       "5.json"),
    ("0005",    "5.json"),
    ("0037-L",  "37-L.json"),
])
def test_legacy_card_filename(pid, expected):
    assert legacy_card_filename(pid) == expected