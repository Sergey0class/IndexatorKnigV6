"""fsbooks_kaggle.gateway.assemble: сборка карточки v3."""
from __future__ import annotations

import time
import pytest

from fsbooks_kaggle.gateway.assemble import (
    SETTLE_RE, YEAR_RE, assemble, profile_for, safe_name,
)


# ──────────────────────────── safe_name ──────────────────────────────────

@pytest.mark.char
@pytest.mark.parametrize("pid,expected", [
    ("0037-L",  "0037-L"),
    ("37-L",    "37-L"),
    ("a/b",     "a_b"),
    ("",        "page"),
])
def test_safe_name(pid, expected):
    assert safe_name(pid) == expected


# ──────────────────────────── profile_for ────────────────────────────────

@pytest.mark.char
def test_profile_for_client_override_wins():
    override = {"unit": "override", "fields": ["x"]}
    p = profile_for("исповедка", override)
    assert p == override


@pytest.mark.char
def test_profile_for_fallback_to_default():
    profiles = {"default": {"unit": "d", "fields": ["x"]}}
    p = profile_for("unknown", {}, profiles=profiles)
    assert p["unit"] == "d"


# ──────────────────────────── SETTLE_RE ──────────────────────────────────

@pytest.mark.char
@pytest.mark.parametrize("text,has_match", [
    ("деревня Нижняя Никиткина", True),
    ("село Ивановское", True),
    ("деревень Малых", True),
    ("сельцо Петрово", True),
    ("местечко Сидорки", True),
    ("займище Заречное", True),
    ("починка Дальняя", True),
    ("не населённый пункт", False),
])
def test_settle_re(text, has_match):
    m = SETTLE_RE.search(text)
    assert (m is not None) == has_match


# ──────────────────────────── YEAR_RE ────────────────────────────────────

@pytest.mark.char
def test_year_re_matches_1880():
    assert YEAR_RE.findall("Роспись 1880 года") == ["1880"]


@pytest.mark.char
def test_year_re_range():
    years = YEAR_RE.findall("1880 и 1881, а также 1999 и 2050")
    assert "1880" in years and "1881" in years and "1999" in years
    assert "2050" not in years  # 20[0-4]\d — 2050 вне


# ───────────────────────────── assemble ──────────────────────────────────

def _draft(lines: list[dict]) -> dict:
    return {
        "lines": lines,
        "meta": {"reader_a": "A", "reader_b": "B", "seg_source": "east",
                 "n_lines": len(lines), "avg_conf": 0.85,
                 "avg_disagreement": 0.1, "elapsed_s": 10.0},
        "page": {"quality": {"laplacian_var": 220.0, "blur": False}},
    }


@pytest.mark.char
def test_assemble_htr_only():
    lines = [{"n": 1, "text": "деревня Нижняя Никиткина 1880",
              "flag": False, "flag_reasons": []}]
    card = assemble({"page_id": "1", "book": "B", "doc_type": "исповедка"},
                    _draft(lines), None, mode="htr", t0=time.time() - 5.0)
    assert card["ok"] is True
    assert card["schema_version"] == "3"
    assert 0 < card["duration_s"] < 10
    assert card["data"]["transcription"] == "деревня Нижняя Никиткина 1880"
    # settlements из SETTLE_RE (VLM не работал)
    assert any("Нижняя" in s for s in card["data"]["settlements"])
    assert 1880 in card["data"]["years"]
    assert card["data"]["meta"]["vlm"]["ok"] is False


@pytest.mark.char
def test_assemble_vlm_ok():
    lines = [{"n": 1, "text": "x", "flag": False, "flag_reasons": []}]
    struct = {"ok": True, "records": [{
        "n": 1, "settlement": "д. X",
        "persons": [{"f": "Ивановъ", "i": "Иванъ", "o": ""}],
        "source_lines": [1],
    }], "vlm_notes": [], "meta": {"model": "Qwen", "elapsed_s": 20.0}}
    card = assemble({"page_id": "1", "book": "B", "doc_type": "исповедка"},
                    _draft(lines), struct, mode="htr+vlm", t0=time.time() - 25.0)
    assert card["data"]["meta"]["vlm"]["ok"] is True
    assert card["data"]["meta"]["vlm"]["n_records"] == 1
    assert card["data"]["meta"]["models"]["structurer"] == "Qwen"
    assert card["data"]["persons"] == [{"f": "Ивановъ", "i": "Иванъ", "o": ""}]


@pytest.mark.char
def test_assemble_vlm_fail_noted():
    lines = [{"n": 1, "text": "x", "flag": False, "flag_reasons": []}]
    struct = {"ok": False, "error": "GPU OOM"}
    card = assemble({"page_id": "1", "book": "B", "doc_type": "исповедка"},
                    _draft(lines), struct, mode="htr+vlm", t0=time.time() - 15.0)
    assert card["data"]["meta"]["vlm"]["ok"] is False
    assert "GPU OOM" in card["data"]["review"]["vlm_notes"][0]


@pytest.mark.char
def test_assemble_flag_propagation():
    """Строка с flag=True -> flagged_lines и page_flag (если >= половины)."""
    lines = [
        {"n": 1, "text": "a", "flag": True, "flag_reasons": ["x"]},
        {"n": 2, "text": "b", "flag": True, "flag_reasons": ["y"]},
    ]
    card = assemble({"page_id": "1", "book": "B", "doc_type": "исповедка"},
                    _draft(lines), None, mode="htr", t0=time.time() - 1.0)
    assert card["data"]["review"]["flagged_lines"] == [1, 2]
    assert card["data"]["review"]["page_flag"] is True
    assert card["data"]["review"]["reasons"]["1"] == ["x"]


@pytest.mark.char
def test_assemble_no_dedup_persons_k_bug_008():
    """Однофамильцы в разных дворах не схлопываются в v1-списке."""
    lines = [{"n": 1, "text": "x", "flag": False, "flag_reasons": []}]
    struct = {"ok": True, "records": [
        {"n": 1, "persons": [{"f": "Петровъ", "i": "Иванъ"}],
         "source_lines": [1]},
        {"n": 2, "persons": [{"f": "Петровъ", "i": "Иванъ"}],
         "source_lines": [1]},
    ], "vlm_notes": [], "meta": {}}
    card = assemble({"page_id": "1", "book": "B", "doc_type": "исповедка"},
                    _draft(lines), struct, mode="htr+vlm", t0=time.time() - 1.0)
    assert len(card["data"]["persons"]) == 2


@pytest.mark.char
def test_assemble_empty_lines():
    card = assemble({"page_id": "1", "book": "B", "doc_type": "исповедка"},
                    {"lines": [], "meta": {}, "page": {}},
                    None, mode="htr", t0=time.time() - 0.5)
    assert card["data"]["transcription"] == ""
    assert card["data"]["review"]["flagged_lines"] == []