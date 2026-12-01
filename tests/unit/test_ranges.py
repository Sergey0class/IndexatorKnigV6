"""Characterization: app/indexer.py::expand_ranges."""
from __future__ import annotations

import pytest

from app.indexer import expand_ranges


def _pages(pairs):
    return [{"page_id": pid, "image_n": n,
             "half": (pid.split("-")[1] if "-" in pid else None)}
            for pid, n in pairs]


@pytest.mark.char
def test_range_inclusive():
    pages = _pages([("0005", 5), ("0010", 10), ("0040", 40), ("0041", 41)])
    assert expand_ranges("5-40", pages) == ["0005", "0010", "0040"]


@pytest.mark.char
def test_single_number():
    pages = _pages([("0042", 42), ("0042-L", 42), ("0042-R", 42)])
    assert expand_ranges("42", pages) == ["0042", "0042-L", "0042-R"]


@pytest.mark.char
def test_single_with_half():
    pages = _pages([("0055-L", 55), ("0055-R", 55)])
    assert expand_ranges("55-L", pages) == ["0055-L"]


@pytest.mark.char
def test_comma_separated():
    pages = _pages([("0001", 1), ("0002", 2), ("0003", 3)])
    assert expand_ranges("1, 3", pages) == ["0001", "0003"]


@pytest.mark.char
def test_empty_or_invalid():
    pages = _pages([("0001", 1)])
    assert expand_ranges("", pages) == []
    assert expand_ranges("abc", pages) == []
    assert expand_ranges("999", pages) == []