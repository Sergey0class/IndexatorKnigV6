"""fsbooks_kaggle.services.reader_logic: чистые функции (без torch/cv2)."""
from __future__ import annotations

import pytest

from fsbooks_kaggle.services.reader_logic import (
    _merge_fragments, _poly_to_bbox, _split_by_columns, _split_oversized,
    _walk_fragments, _y_overlap, hpp_lines,
)


# ────────────────────────── _walk_fragments ──────────────────────────────

class _Obj:
    def __init__(self, **kw):
        self.__dict__.update(kw)


@pytest.mark.char
def test_walk_fragments_dict_with_polygon():
    node = {"text": "Иванъ",
            "polygon": [[0, 0], [100, 0], [100, 30], [0, 30]],
            "recognition_confidence": 0.9}
    out: list[dict] = []
    _walk_fragments(node, out)
    assert len(out) == 1
    assert out[0]["text"] == "Иванъ"
    assert out[0]["conf"] == 0.9


@pytest.mark.char
def test_walk_fragments_list_k_bug_003():
    """K-BUG-003: list не должен пытаться читать свои поля (vars(список) —
    TypeError). Обход детей — обязателен."""
    node = [
        {"text": "a", "polygon": [[0, 0], [1, 1], [1, 2], [0, 2]],
         "recognition_confidence": 0.8},
        {"text": "b", "polygon": [[2, 0], [3, 1], [3, 2], [2, 2]],
         "recognition_confidence": 0.7},
    ]
    out: list[dict] = []
    _walk_fragments(node, out)
    assert [f["text"] for f in out] == ["a", "b"]


@pytest.mark.char
def test_walk_fragments_object_with_attrs():
    leaf = _Obj(text="x", polygon=[[0, 0], [1, 1], [1, 2], [0, 2]],
                recognition_confidence=0.5)
    root = _Obj(page=_Obj(blocks=[_Obj(lines=[leaf])]))
    out: list[dict] = []
    _walk_fragments(root, out)
    assert len(out) == 1
    assert out[0]["text"] == "x"


@pytest.mark.char
def test_walk_fragments_bbox_fallback():
    node = {"text": "y", "bbox": [10, 20, 30, 40],
            "recognition_confidence": 0.6}
    out: list[dict] = []
    _walk_fragments(node, out)
    assert out[0]["poly"] == [10, 20, 30, 40]


@pytest.mark.char
def test_walk_fragments_skips_empty_text():
    node = {"text": "", "polygon": [[0, 0], [1, 1], [1, 2], [0, 2]]}
    out: list[dict] = []
    _walk_fragments(node, out)
    assert out == []


# ─────────────────────────── _poly_to_bbox ───────────────────────────────

@pytest.mark.char
def test_poly_to_bbox_from_polygon():
    bb = _poly_to_bbox([[10, 20], [100, 20], [100, 40], [10, 40]])
    assert bb == [10.0, 20.0, 100.0, 40.0]


@pytest.mark.char
def test_poly_to_bbox_from_flat_list():
    """bbox [x1,y1,x2,y2] — reshape(-1, 2) даёт 2 точки."""
    bb = _poly_to_bbox([10, 20, 100, 40])
    assert bb == [10.0, 20.0, 100.0, 40.0]


@pytest.mark.char
def test_poly_to_bbox_garbage():
    assert _poly_to_bbox("not a polygon") is None


# ────────────────────────── _split_by_columns ────────────────────────────

@pytest.mark.char
def test_split_single_column_no_gap():
    parts = [
        {"bbox": [0, 0, 50, 20], "text": "a", "conf": 0.9},
        {"bbox": [50, 0, 100, 20], "text": "b", "conf": 0.9},
    ]
    cols = _split_by_columns(parts, page_w=100)
    assert len(cols) == 1
    assert len(cols[0]) == 2


@pytest.mark.char
def test_split_two_columns_by_big_gap():
    """Разрыв > gap_min режет колонки."""
    parts = [
        {"bbox": [0, 0, 50, 20], "text": "left", "conf": 0.9},
        {"bbox": [500, 0, 600, 20], "text": "right", "conf": 0.9},
    ]
    cols = _split_by_columns(parts, page_w=600)
    assert len(cols) == 2


@pytest.mark.char
def test_split_empty():
    assert _split_by_columns([], 100) == [[]]


# ───────────────────────── _merge_fragments ──────────────────────────────

@pytest.mark.char
def test_merge_fragments_y_stripes():
    frags = [
        {"text": "a", "poly": [[10, 10], [30, 10], [30, 30], [10, 30]],
         "conf": 0.9},
        {"text": "b", "poly": [[35, 10], [55, 10], [55, 30], [35, 30]],
         "conf": 0.9},
        {"text": "c", "poly": [[10, 60], [30, 60], [30, 80], [10, 80]],
         "conf": 0.8},
    ]
    lines = _merge_fragments(frags)
    assert len(lines) == 2
    assert "a" in lines[0]["text"] and "b" in lines[0]["text"]
    assert lines[1]["text"] == "c"


@pytest.mark.char
def test_merge_fragments_empty():
    assert _merge_fragments([]) == []


@pytest.mark.char
def test_merge_fragments_skips_degenerate():
    frags = [{"text": "x", "poly": [[0, 0], [0, 0], [0, 0], [0, 0]],
              "conf": 0.9}]
    assert _merge_fragments(frags) == []


# ──────────────────────────── _y_overlap ─────────────────────────────────

@pytest.mark.char
def test_y_overlap_full():
    assert _y_overlap([0, 10, 100, 30], [0, 10, 100, 30]) == 1.0


@pytest.mark.char
def test_y_overlap_partial():
    assert abs(_y_overlap([0, 0, 100, 20], [0, 10, 100, 30]) - 0.5) < 1e-6


@pytest.mark.char
def test_y_overlap_none():
    assert _y_overlap([0, 0, 100, 10], [0, 20, 100, 30]) == 0.0


# ─────────────────────────── hpp_lines (без cv2) ─────────────────────────

@pytest.mark.char
def test_hpp_lines_no_cv2_returns_empty(monkeypatch):
    monkeypatch.setattr("fsbooks_kaggle.services.reader_logic.cv2", None)
    assert hpp_lines(None) == []


# ────────────────────────── _split_oversized ─────────────────────────────

@pytest.mark.char
def test_split_oversized_short_lines_kept():
    lines = [{"bbox": [0, 0, 100, 20], "text": "a", "conf": 0.9},
             {"bbox": [0, 30, 100, 50], "text": "b", "conf": 0.9}]
    out = _split_oversized(lines, None)
    assert len(out) == 2