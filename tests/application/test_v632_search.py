# -*- coding: utf-8 -*-
"""v6.3.2 (F-1/F-2/F-3): поиск — симметрия подсветки с match(),
AND-ранжирование многословного q, match_note.

Все кейсы — из полного прогона 2026-11-17 (245 стр.):
  • 17-L «Деревни Нижне-Никиткиной» — дефис-составное слово не
    подсвечивалось (нормформа «нижне никиткиной» ≠ терм);
  • 27-R «Утяшкина» по терму «утяшкино» — fuzzy 87 не подсвечивался;
  • 120-R «Констан-/тина» — перенос через строку;
  • 12-L «Нижне-Петра Иларионова» попадала в выдачу по «нижнее
    никиткино» (ANY-токен); 21-L «Никне» — HTR-опечатка, из-за которой
    жёсткий AND терял бы верную страницу (поэтому — ранжирование).
"""
from __future__ import annotations

import pytest

from fsbooks.application.search import (
    _dehyph_pairs, _line_hit, _match_note, _q_match_tokens, _sub_tokens,
    _term_spans, _word_hit, do_search,
)
from fsbooks.domain.normalization import norm, set_variants
from fsbooks.domain.search_query import parse_query


@pytest.fixture(autouse=True)
def _no_variants():
    set_variants({})
    yield
    set_variants({})


# ───────────────────────── F-1: _word_hit (зеркало match) ─────────────

def test_word_hit_exact_and_prefix():
    assert _word_hit("иванов", "иванов", 0)
    assert _word_hit("ивановой", "иванов", 0)          # прямой префикс
    assert not _word_hit("ванин", "иванов", 0)


def test_word_hit_reverse_prefix():
    # 17-L: терм «нижнее», слово строки «нижне»
    assert _word_hit("нижне", "нижнее", 0)
    # обрубки короче 5 — не матчатся (guard rapidfuzz-асимметрии)
    assert not _word_hit("ди", "димитрий", 0)


def test_word_hit_fuzzy():
    # 27-R: «утяшкина» по терму «утяшкино», ratio 87
    assert _word_hit("утяшкина", "утяшкино", 80)
    assert not _word_hit("утяшкина", "утяшкино", 95)
    # короткие — без fuzzy
    assert not _word_hit("оля", "ольга", 80)


# ───────────────────────── F-1: подслова по дефисам ───────────────────

def test_sub_tokens_hyphen():
    assert _sub_tokens("Нижне-Никиткиной") == [("Нижне", 0),
                                               ("Никиткиной", 6)]
    assert _sub_tokens("Кон-") == [("Кон", 0)]


def test_term_spans_hyphen_subword():
    """17-L: терм «никиткино» подсвечивает «Никиткиной» внутри
    «Нижне-Никиткиной» — прежде дефис-токен не подсвечивался вовсе."""
    text = "Деревни Нижне-Никиткиной старо-"
    spans = _term_spans(text, "никиткино")
    assert len(spans) == 1
    s, e = spans[0]
    assert text[s:e] == "Никиткиной"


def test_term_spans_reverse_prefix():
    """17-L: терм «нижнее» подсвечивает «Нижне-»."""
    text = "Деревни Нижне-Никиткиной старо-"
    spans = _term_spans(text, "нижнее")
    assert len(spans) == 1
    s, e = spans[0]
    assert text[s:e] == "Нижне"


def test_term_spans_fuzzy():
    """27-R: «Утяшкина» подсвечивается по терму «утяшкино» (fuzzy 87)."""
    spans = _term_spans("Села Утяшкина Починокъ", "утяшкино", 80)
    assert len(spans) == 1
    assert spans[0][1] - spans[0][0] == len("Утяшкина")


def test_term_spans_no_substring():
    """Регресс K-SRCH-002 жив: подстрока внутри слова не подсвечивается."""
    assert _term_spans("жалованнаго", "анна") == []
    assert _term_spans("жилетъ", "лет") == []


def test_line_hit_fuzzy_and_reverse():
    assert _line_hit(norm("Села Утяшкина"), "утяшкино", 80)
    assert _line_hit(norm("Деревни Нижне-Никиткиной"), "нижнее", 0)
    assert not _line_hit(norm("Села Утяткино"), "утяшкино", 95)


# ───────────────────────── F-1: кросс-строчные переносы ───────────────

def test_dehyph_pairs_and_collect():
    """120-R: «Констан-» (строка 21) + «тина» (строка 22) = константина."""
    lines = [
        {"line_n": 21, "text": "лы-Поговки Ива- сынъ военнаго фельдшера Констан-"},
        {"line_n": 22, "text": "тина Иванова, 31 года, православнаго"},
    ]
    pairs = _dehyph_pairs(lines)
    # в строке 21 ДВА дефис-хвоста не считаем: берём посл. слово
    assert (21, 22, "констан", "тина") in pairs


def test_dehyph_no_hyphen_no_pair():
    lines = [{"line_n": 1, "text": "строка без переноса"},
             {"line_n": 2, "text": "продолжение"}]
    assert _dehyph_pairs(lines) == []


# ───────────────────────── F-2/F-3: do_search end-to-end ──────────────

class _FakeIndex:
    def __init__(self, entries):
        self._entries = entries

    def entries(self):
        return self._entries


class _FakeFts:
    def search(self, *a, **kw):
        return []


def _entry(page_id, *, persons=(), places=(), lines=(), tr=""):
    return {
        "book_id": 1, "book": "Test", "book_year": "1908",
        "folder": "test", "doc_type": "метрика", "page_id": page_id,
        "image_n": 1, "file": f"pages/{page_id}.jpg",
        "persons": [{"fn": norm(p[0]), "ni": norm(p[1]), "no": norm(p[2]),
                     "f": p[0], "i": p[1], "o": p[2]} for p in persons],
        "places": [{"kind": "settlement", "value": v, "value_n": norm(v)}
                   for v in places],
        "years": set(),
        "lines": [{"line_n": n, "text": t, "text_n": norm(t)}
                  for n, t in lines],
        "p2": [], "transcription": tr,
    }


def _search(entries, q, fuzzy=80):
    return do_search(_FakeIndex(entries), _FakeFts(),
                     parse_query({"q": q, "fuzzy": fuzzy}))


def test_and_ranking_full_before_partial():
    """F-2: страница с ОБЕИМИ токенами — выше; «Нижне-Петра» (12-L) —
    частичная, в конце, с пометкой."""
    full = _entry("17-L", places=["Нижне-Никиткино"],
                  lines=[(15, "Деревни Нижне-Никиткиной старо-")])
    partial = _entry("12-L", places=["Нижне-Петръ Иларионовъ"],
                     lines=[(3, "Деревни Нижне-Петра Иларионова")])
    res = _search([partial, full], "нижнее никиткино")
    assert res["total"] == 2
    assert res["rows"][0]["page_id"] == "17-L"
    assert res["rows"][0]["partial"] is False
    assert res["rows"][1]["page_id"] == "12-L"
    assert res["rows"][1]["partial"] is True
    assert "не найдено" in res["rows"][1]["match_note"]
    assert "частичных" in res["hint"]


def test_partial_kept_not_dropped():
    """21-L: HTR-опечатка «Никне» — страница остаётся (частичной),
    жёсткий AND не выбрасывает верные страницы."""
    e = _entry("21-L", places=["Никиткиной слободы"],
               lines=[(11, "Агрипина. Деревни Никне Никиткиной слободы")])
    res = _search([e], "нижнее никиткино")
    assert res["total"] == 1
    assert res["rows"][0]["partial"] is True
    assert res["rows"][0]["match_note"]


def test_no_hits_note_explains_source():
    """F-3: страница без слов-квадратов объясняет, откуда совпадение
    (прогон: 28-R место «Утяткино» без строковых улик)."""
    e = _entry("28-R", places=["Утяткино"],
               lines=[(10, "горова Утяткина крестьянина Гри-")])
    res = _search([e], "утяшкино")
    assert res["total"] == 1
    row = res["rows"][0]
    assert all(h["s"] is None for h in row["hits"]) or not row["hits"]
    assert "слово в строках не видно" in row["match_note"]
    assert "Утяткино" in row["match_note"]


def test_word_boxes_now_present():
    """F-1 e2e: страницы прогона, где слово видно, но квадратов не было:
    «Нижне-Никиткиной» и «Утяшкина» получают пословные квадраты."""
    e17 = _entry("17-L", places=["Нижне-Никиткино"],
                 lines=[(15, "Деревни Нижне-Никиткиной старо-")])
    res = _search([e17], "нижнее никиткино")
    word_hits = [h for h in res["rows"][0]["hits"] if h["s"] is not None]
    assert word_hits, "дефис-составное слово должно подсвечиваться"

    e27 = _entry("27-R", places=["Утяшкина"],
                 lines=[(9, "Села Утяшкина крестьяне")])
    res = _search([e27], "утяшкино")
    word_hits = [h for h in res["rows"][0]["hits"] if h["s"] is not None]
    assert word_hits, "fuzzy-слово «Утяшкина» должно подсвечиваться"


def test_dehyph_hits_e2e():
    """120-R e2e: перенос «Констан-/тина» даёт вхождения на обеих строках
    (страница найдена через персону o=«Константинова», как в прогоне)."""
    e = _entry("120-R", persons=(("", "", "Константинова"),),
               lines=[(21, "сынъ военнаго фельдшера Констан-"),
                      (22, "тина Иванова, 31 года")])
    res = _search([e], "константин")
    assert res["total"] == 1
    hit_lines = {h["line_n"] for h in res["rows"][0]["hits"]}
    assert 21 in hit_lines and 22 in hit_lines


def test_match_note_empty_when_clean():
    e = _entry("9-L", lines=[(23, "и законная жена его Ольга Лазарева")],
               tr="и законная жена его Ольга Лазарева; оба православнаго")
    res = _search([e], "ольга")
    assert res["rows"][0]["match_note"] == ""
    assert res["rows"][0]["partial"] is False
    assert res["hint"] == ""


def test_q_match_tokens_map():
    e = _entry("17-L", places=["Нижне-Никиткино"],
               lines=[(15, "Деревни Нижне-Никиткиной старо-")])
    found = _q_match_tokens(e, ["нижнее", "никиткино"], 80)
    assert found is not None
    assert found["нижнее"]["places"], "«нижнее» матчит место (reverse)"
    assert found["никиткино"]["places"]
    e_bad = _entry("12-L", places=["Нижне-Петръ Иларионовъ"])
    found = _q_match_tokens(e_bad, ["нижнее", "никиткино"], 80)
    assert found is not None
    assert found["нижнее"]["places"]
    assert not (found["никиткино"]["places"] or found["никиткино"]["tr"])


def test_match_note_partial_lists_missing():
    e = _entry("12-L", places=["Нижне-Петръ Иларионовъ"])
    found = _q_match_tokens(e, ["нижнее", "никиткино"], 80)
    note = _match_note(parse_query({"q": "нижнее никиткино", "fuzzy": 80}),
                       found, ["никиткино"], [])
    assert "«никиткино»" in note
    assert "частичное" in note
