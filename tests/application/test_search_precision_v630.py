# -*- coding: utf-8 -*-
"""v6.3.0 (K-SRCH-001/002, T2): точность поиска на РЕАЛЬНОМ корпусе.

Фикстура — 88 карточек полного прогона 2026-11-16 (v6.2.9, Казань 1908):
именно на них проба (scripts/v629/search_fp_probe.py) показала ложные
страницы: «владимир» 4/4 (обрубок «в» в отчествах), «димитрий» 5/18
(«ди»), «анна» 2/27 (подстрока в «жалованнаго»), «лет» 27/27 (подстроки).

Контракт v6.3.0:
  • ложные классы убраны (перечисленные токены больше не матчат
    страницы без честного слова);
  • честные находки НЕ потеряны: падежи данных (иван→ивановой), падежи
    запроса (красновидовой→красновидов), нечёткие варианты орфографии.
"""
from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

from fsbooks.application.search import _q_match_tokens
from fsbooks.domain.normalization import _CHAR_MAP, match, norm

FIXTURE = Path(__file__).resolve().parents[1] / "fixtures" / \
    "v630_kazan_run.json"
FUZZY = 80          # дефолт config.yaml search.fuzzy_threshold (UI шлёт его)


def _plain_norm(s: str) -> str:
    t = str(s or "").strip().lower().translate(_CHAR_MAP)
    t = re.sub(r"[-_]+", " ", t)
    return re.sub(r"\s+", " ", t).strip()


@pytest.fixture(scope="module")
def entries():
    data = json.loads(FIXTURE.read_text(encoding="utf-8"))
    out = []
    for p in data["pages"]:
        out.append({
            "page_id": p["page_id"],
            "persons": [{k: norm(str(p2.get(k) or ""))
                         for k in ("fn", "ni", "no")}
                        for p2 in p["persons"]],
            "places": [{"kind": "settlement", "value": s,
                        "value_n": norm(str(s))}
                       for s in p["settlements"]],
            "years": set(),
            "transcription": p["transcription"],
            "lines": p["lines"],
        })
    return out


def _matched_pages(entries, token):
    tok = norm(token)
    res = []
    for e in entries:
        # v6.3.2 (F-2): _q_match_entry → _q_match_tokens; для ОДНОГО
        # токена семантика та же (None = не нашлось ничего)
        qm = _q_match_tokens(e, [tok], FUZZY)
        if qm is not None:
            res.append(e["page_id"])
    return set(res)


def _honest_pages(entries, token):
    """Страницы, где токен есть ЧЕСТНО: целое слово или префикс ≥ 4
    (в строках/транскрипции/персонах/местах) — эталон полноты."""
    tok = norm(token)
    res = set()
    for e in entries:
        words = set()
        for ln in e["lines"]:
            words.update(_plain_norm(ln).split())
        words.update(_plain_norm(e["transcription"]).split())
        for p in e["persons"]:
            for v in p.values():
                words.update(v.split())
        for pl in e["places"]:
            words.update(pl["value_n"].split())
        if any(w == tok or (len(tok) >= 4 and w.startswith(tok))
               for w in words):
            res.add(e["page_id"])
    return res


# ── классы ложных срабатываний прогона 2026-11-16 ─────────────────────

class TestFalsePositivesKilled:
    def test_vladimir_stub_v(self, entries):
        """«владимир»: все 4 находки были обрубком «в» — теперь 0."""
        assert _matched_pages(entries, "владимир") == set()

    def test_anna_inside_word(self, entries):
        """«анна» не находит страницы, где слово только внутри
        «жалованнаго» (33-L был главным примером)."""
        m = _matched_pages(entries, "анна")
        assert "33-L" not in m
        # честные «анна» остаются: ни одна честная страница не потеряна
        assert _honest_pages(entries, "анна") <= m, "потеря честных анн"

    def test_let_substring(self, entries):
        """«лет»: 27/27 страниц были подстрочными совпадениями — теперь
        короткий токен не матчит подстроки вовсе."""
        assert _matched_pages(entries, "лет") == set()


# ── полнота: падежи и словарные варианты не потеряны ──────────────────

class TestRecallKept:
    def test_ivan_prefix_declension(self, entries):
        """«иван» находит все страницы с честным иван/иванов*/иванович."""
        m = _matched_pages(entries, "иван")
        h = _honest_pages(entries, "иван")
        assert h <= m, f"потеряно: {sorted(h - m)[:6]}"
        assert len(m) >= 45, "масштаб корпуса: ~49 страниц с иван*"

    def test_krasnovidovaya_inflected_query(self, entries):
        """Падеж запроса: «красновидовой» (как в книге) находит
        каноническое значение «красновидов» в данных."""
        m = _matched_pages(entries, "красновидовой")
        h = _honest_pages(entries, "красновидовой")
        assert h <= m, f"потеряно: {sorted(h - m)[:6]}"
        assert len(m) >= 10, f"ожидали ≥10 страниц, получили {len(m)}"

    def test_krasnovidov_canonical_query(self, entries):
        m = _matched_pages(entries, "красновидов")
        h = _honest_pages(entries, "красновидов")
        assert h <= m

    def test_sidorov_surname(self, entries):
        m = _matched_pages(entries, "сидоров")
        h = _honest_pages(entries, "сидоров")
        assert h <= m
        assert len(m) >= 60, "фамилия священника — на большинстве страниц"

    def test_word_substring_no_longer_fuzzy_trap(self, entries):
        """Нечёткие варианты орфографии живы: страницы с «марья/марие»
        остаются в выдаче «мария» (fuzzy=80, обе стороны ≥ 4)."""
        m = _matched_pages(entries, "мария")
        assert len(m) >= 25


# ── пословное правило match() — юнит-уровень (K-SRCH-001) ─────────────

class TestWordMatchRule:
    def test_declension_data_side(self):
        assert match("иванова мария", "иван", 0) is True      # префикс ≥4
        assert match("иванович", "иван", 0) is True

    def test_declension_query_side(self):
        # значение-канон против падежного запроса (len(w) ≥ 5)
        assert match("красновидов", "красновидовой", 0) is True
        assert match("никиткина", "д нижняя никиткина", 0) is True

    def test_stubs_do_not_match(self):
        assert match("в", "владимир", 80) is False            # обрубок
        assert match("ди", "димитрий", 80) is False
        assert match("ла", "лариса", 80) is False

    def test_no_substring_inside_word(self):
        assert match("жалованнаго", "анна", 80) is False
        assert match("жилетъ", "лет", 80) is False
        assert match("ванна", "анна", 0) is False

    def test_fuzzy_orthography_alive(self):
        assert match("марья", "мария", 80) is True     # ratio=80 — на пороге
        # «димитрея» vs «димитрий» = 75: на дефолтном пороге 80 НЕ
        # матчится (осознанно — порог двигается слайдером в UI),
        # на 75 — матчится
        assert match("димитрея", "димитрий", 80) is False
        assert match("димитрея", "димитрий", 75) is True

    def test_multiword_word_to_word(self):
        assert match("д нижняя никиткина", "никиткин", 0) is True
        assert match("д нижняя никиткина", "никиткино", 0) is False
        assert match("д нижняя никиткина", "никиткино", 80) is True
