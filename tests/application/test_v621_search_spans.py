# -*- coding: utf-8 -*-
"""v6.2.1 (баги 5/6 из нового списка): подсветка ТОЧНО по искомому слову.

Проблема (боевые карточки v6.2.0, воспроизведена разбором UI):
  • renderPageOverlay рисовал рамку на КАЖДУЮ строку страницы (CSS .lbox
    с рамкой по умолчанию) — «куча квадратов, выделяют всё подряд»;
  • рамки были СТРОЧНЫЕ, а не по слову: искомое слово внутри строки не
    выделялось точнее всей строки;
  • панель «Записи» (#page_records) вываливала все записи страницы —
    «куча всех слов без структуры», не кликабельно к вхождениям.

Решение: /api/search отдаёт hits с ПОЗИЦИЯМИ ВХОЖДЕНИЙ терма в тексте
строки (char-spans по СЫРОМУ тексту, с учётом дореволюционной
нормализации), UI рисует бокс-долю ширины строки по позиции символов.
Здесь: юнит-тесты спанов + интеграционные тесты формы hits.
"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from fsbooks.application.search import _term_spans  # noqa: E402


# ────────────────────────── _term_spans: позиции вхождений ─────────────────

class TestTermSpans:
    def test_full_word_one_occurrence(self):
        """Одно вхождение целого слова — точный спан по слову."""
        spans = _term_spans("Иван да Марья", "марья")
        assert spans == [(8, 13)]

    def test_case_and_yat(self):
        """Дореволюционная орфография: «Андрѣй» ищется как «андрей»."""
        spans = _term_spans("Андрѣй Васильевъ", "Андрей")
        assert spans == [(0, 6)]

    def test_er_removed(self):
        """Ъ удаляется нормализацией, но позиция остаётся по сырым буквам."""
        spans = _term_spans("Савельевъ Пётр", "савельев")
        assert spans == [(0, 9)]

    def test_prefix_inflection(self):
        """Иванов находит Иванова/Иванову (префикс ≥4) — спан по всему слову."""
        spans = _term_spans("Иванова Мария", "Иванов")
        assert spans == [(0, 7)]

    def test_multiple_occurrences(self):
        """Два вхождения в одной строке — ДВА спана, каждый точный."""
        text = "Андрей у Никиткина, Андрей у Попова"
        spans = _term_spans(text, "Андрей")
        assert spans == [(0, 6), (20, 26)]
        for s, e in spans:
            assert text[s:e].lower().startswith("андр")

    def test_punctuation_boundaries(self):
        """Слово с запятой/точкой рядом: спан по буквам слова, без знака."""
        spans = _term_spans("Никиткина, двор 12", "никиткина")
        assert spans == [(0, 9)]
        assert "Никиткина" == "Никиткина, двор 12"[spans[0][0]:spans[0][1]]

    def test_no_match_empty(self):
        assert _term_spans("МЕТРИЧЕСКАЯ КНИГА", "иван") == []

    def test_digit_term(self):
        """Год-терм тоже получает спан."""
        spans = _term_spans("родился 1908 года", "1908")
        assert spans == [(8, 12)]

    def test_hyphen_norm_not_crash(self):
        """Дефис/подчёркивание → пробел в норме: не ломает разметку позиций."""
        spans = _term_spans("село Иваново-Кошкино", "иваново")
        assert spans and spans[0][0] == 5

    def test_empty_inputs(self):
        assert _term_spans("", "x") == []
        assert _term_spans("текст", "") == []


# ───────────────────── do_search: форма hits с позициями ───────────────────

def _mkindex(tmp_path, monkeypatch, entries):
    """Мини-индекс на реальном RamSearchIndex (entries подменяем)."""
    import sqlite3
    from fsbooks.infra.db.repositories_v21 import SQLiteFtsRepo
    from fsbooks.infra.search import RamSearchIndex

    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.executescript("""
        CREATE VIRTUAL TABLE fts_lines USING fts5(
            text_n, tokenize='unicode61');
    """)
    idx = RamSearchIndex(conn)
    # подмена загруженных страниц без похода в БД
    idx._entries = entries
    idx._loaded = True
    idx._dirty = False
    return idx, SQLiteFtsRepo(conn)


def _E(lines=None, transcription="", persons=(), p2=()):
    """Запись индекса одной страницы (минимальные поля do_search)."""
    return {
        "lines": list(lines or []),
        "transcription": transcription,
        "persons": list(persons),
        "p2": list(p2),
        "book_id": 1,
        "page_id": "1-L",
        "book": "Книга",
        "book_year": "1908",
        "folder": "folder",
        "doc_type": "метрика",
        "image_n": 1,
        "file": "1-L.jpg",
        "places": [],
        "years": [],
    }


def _q(query=""):
    from fsbooks.domain.search_query import parse_query
    return parse_query({"q": query, "max_results": 50})


class TestHitsCarrySpans:
    def test_hit_has_char_spans_per_occurrence(self, tmp_path, monkeypatch):
        """Каждое ВХОЖДЕНИЕ терма — отдельный hit с (line_n, t, term, s, e)."""
        lines = [
            {"line_n": 3, "text": "Андрей у Никиткина", "text_n":
             "андрей у никиткина"},
            {"line_n": 7, "text": "Андрей у Попова", "text_n":
             "андрей у попова"},
        ]
        e = _E(lines=lines, transcription="Андрей у Никиткина")
        idx, fts = _mkindex(tmp_path, monkeypatch, [e])
        from fsbooks.application.search import do_search
        r = do_search(idx, fts, _q("Андрей"))
        assert r["rows"], "страница должна найтись"
        hits = r["rows"][0]["hits"]
        # два вхождения на двух строках — 2 хита, у каждого точный спан
        assert {h["line_n"] for h in hits} == {3, 7}
        for h in hits:
            assert h["term"] == "андрей", "терм в нормализованной форме"
            assert isinstance(h["s"], int) and isinstance(h["e"], int)
            text = next(l["text"] for l in lines if l["line_n"] == h["line_n"])
            assert text[h["s"]:h["e"]].lower() == "андрей", \
                "спан обязан указывать точно на искомое слово"

    def test_two_occurrences_in_one_line_two_hits(self, tmp_path, monkeypatch):
        """Два вхождения в ОДНОЙ строке — два отдельных хита (квадратика)."""
        lines = [{"line_n": 2, "text": "Андрей у Никиткина, Андрей у Попова",
                  "text_n": "андрей у никиткина, андрей у попова"}]
        e = _E(lines=lines,
               transcription="Андрей у Никиткина, Андрей у Попова")
        idx, fts = _mkindex(tmp_path, monkeypatch, [e])
        from fsbooks.application.search import do_search
        r = do_search(idx, fts, _q("Андрей"))
        hits = r["rows"][0]["hits"]
        on_line2 = [h for h in hits if h["line_n"] == 2]
        assert len(on_line2) == 2, "по одному хиту на каждое вхождение"
        assert sorted((h["s"], h["e"]) for h in on_line2) == [(0, 6), (20, 26)]

    def test_fallback_hit_without_span(self, tmp_path, monkeypatch):
        """Хит без текстового вхождения (имя из записи VLM): s/e = None,
        UI рисует рамку строки как запасной вариант."""
        lines = [{"line_n": 5, "text": "двор 4 Никиткина",
                  "text_n": "двор 4 никиткина"}]
        p2 = [{"f": "Савельев", "i": "Иван", "o": "",
               "fn": "савельев", "ni": "иван", "no": "", "src": [5]}]
        e = _E(lines=lines, transcription="двор 4",
               persons=[{"f": "Савельев", "i": "Иван", "o": "",
                         "fn": "савельев", "ni": "иван", "no": ""}], p2=p2)
        idx, fts = _mkindex(tmp_path, monkeypatch, [e])
        from fsbooks.application.search import do_search
        r = do_search(idx, fts, _q("Савельев"))
        hits = [h for h in r["rows"][0]["hits"]
                if h["term"] == "савельев"]
        assert hits, "фамилия из записи тоже попадает в hits"
        assert all(h["s"] is None and h["e"] is None for h in hits), \
            "текста нет → честный None, UI рисует рамку строки"

    def test_backward_compat_line_n_t(self, tmp_path, monkeypatch):
        """Старые ключи line_n/t остаются (легенда цветов и строки)."""
        lines = [{"line_n": 1, "text": "Иван", "text_n": "иван"}]
        e = _E(lines=lines, transcription="Иван")
        idx, fts = _mkindex(tmp_path, monkeypatch, [e])
        from fsbooks.application.search import do_search
        r = do_search(idx, fts, _q("Иван"))
        for h in r["rows"][0]["hits"]:
            assert set(h) >= {"line_n", "t"}, "совместимость со старым UI"
            assert h["line_n"] == 1 and h["t"] == 0
