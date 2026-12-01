# -*- coding: utf-8 -*-
"""v6.1: бекендные фичи — профили (P0-3), умная резка (P1-4), дедуп шва,
поисковые hits (P3), словарь книги (P2-10)."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

pytest.importorskip("PIL")
from PIL import Image, ImageDraw  # noqa: E402

from fsbooks.application.ingest_card import _drop_seam_duplicates  # noqa: E402
from fsbooks.application.prepare_pages import _find_spine, prepare_book  # noqa: E402
from fsbooks.application.search import _collect_hits, _line_hit  # noqa: E402
from fsbooks.application.lexicon import (  # noqa: E402
    book_lexicon_hints, page_entities_from_records)
from fsbooks.domain.card import RawLine  # noqa: E402
from fsbooks.domain.normalization import norm  # noqa: E402
from fsbooks_kaggle.config import PROFILES as KAGGLE_PROFILES  # noqa: E402
from fsbooks_kaggle.gateway.assemble import profile_for  # noqa: E402


# ─────────────────────── P0-3: профили не затираются ───────────────────────

def test_backend_defaults_mirror_kaggle_profiles():
    """P0-3a: DEFAULTS бекенда = зеркало PROFILES шлюза (A3: раньше
    голый default [f,i,o,settlement] с бекенда вытирал профиль
    исповедки на шлюзе — инструкция до VLM не доходила)."""
    import app.config as cfgmod
    for doc_type in ("исповедка", "метрика", "ревизия"):
        mine = cfgmod.DEFAULTS["profiles"][doc_type]
        assert mine["fields"] == KAGGLE_PROFILES[doc_type]["fields"], doc_type
        assert mine["unit"] == KAGGLE_PROFILES[doc_type]["unit"], doc_type
        assert norm(mine["instruction"]) == norm(
            KAGGLE_PROFILES[doc_type]["instruction"]), doc_type


def test_gateway_bare_default_does_not_wipe_profile():
    """P0-3b: голый дефолт [f,i,o,settlement] без инструкции НЕ вытирает
    профиль исповедки на шлюзе; обогащённый override — побеждает."""
    prof = profile_for("исповедка",
                       {"unit": "запись",
                        "fields": ["f", "i", "o", "settlement"],
                        "instruction": ""},
                       KAGGLE_PROFILES)
    assert "age" in prof["fields"]
    assert "возраст" in prof["instruction"].lower()
    assert prof["unit"] == "семья/двор"

    custom = profile_for("исповедка",
                         {"fields": ["f", "i"], "instruction": "своя"},
                         KAGGLE_PROFILES)
    assert custom["fields"] == ["f", "i"]
    assert custom["instruction"] == "своя"
    assert custom["unit"] == "семья/двор"   # unit дополнен из встроенного


def test_index_book_profile_override_is_rich():
    """P0-5c (profile-e2e, первая половина): index_book._profile_for на
    ДЕФОЛТНОМ конфиге бекенда готовит override с инструкцией исповедки
    (вторая половина — test_profile_e2e_prompt ниже)."""
    import app.config as cfgmod
    from fsbooks.application.index_book import IndexJob
    job = IndexJob.__new__(IndexJob)
    job.cfg = cfgmod._deep_merge(cfgmod.DEFAULTS, {})
    prof = job._profile_for("исповедка")
    assert "age" in prof["fields"] and "age_prev" in prof["fields"]
    assert "два столбца возрастов" in prof["instruction"]


def test_profile_e2e_prompt():
    """P0-5c: СКВОЗНАЯ цепочка A3 — дефолтный конфиг бекенда → профиль
    index_book → profile_for шлюза → промпт VLM содержит поля и
    инструкцию исповедки (age/age_prev/household_no/relation)."""
    import app.config as cfgmod
    from fsbooks.application.index_book import IndexJob
    from fsbooks_kaggle.services.structurer_logic import build_prompt

    job = IndexJob.__new__(IndexJob)
    job.cfg = cfgmod._deep_merge(cfgmod.DEFAULTS, {})
    override = job._profile_for("исповедка")
    # шлюз: override (обогращённый) против встроенных профилей
    prof = profile_for("исповедка", override, KAGGLE_PROFILES)
    prompt, _schema = build_prompt("исповедка", prof, [
        {"n": 1, "text": "1. Иван Петров 45", "flag": False}])
    for token in ("household_no", "age", "age_prev", "relation"):
        assert token in prompt, token
    assert "два столбца возрастов" in prompt


# ─────────────────────── P1-4: умная резка разворота ───────────────────────

def _spread(w=2400, h=1600, spine_x=1220, band_w=70):
    """Разворот с тёмным корешком в spine_x (не по центру!)."""
    img = Image.new("RGB", (w, h), (235, 232, 225))
    d = ImageDraw.Draw(img)
    d.rectangle([spine_x - band_w, 0, spine_x + band_w, h], fill=(60, 58, 55))
    # текст на обеих половинах
    for i in range(12):
        y = 60 + i * 120
        d.rectangle([100, y, spine_x - 150, y + 14], fill=(30, 30, 30))
        d.rectangle([spine_x + 150, y, w - 100, y + 14], fill=(30, 30, 30))
    return img


def test_find_spine_detects_shadow():
    img = _spread(spine_x=1220)         # корешок на 0.508 ширины
    frac = _find_spine(img, 0.5, 0.08, 15.0)
    assert abs(frac - 1220 / 2400) < 0.02


def test_find_spine_no_shadow_fallback():
    """Нет глубокой тени — откат к fraction (самокоррекция аудита B1:
    пустые поля не должны уводить резку)."""
    img = Image.new("RGB", (2400, 1600), (235, 232, 225))
    d = ImageDraw.Draw(img)
    for i in range(12):
        y = 60 + i * 120
        d.rectangle([100, y, 2300, y + 14], fill=(30, 30, 30))
    assert _find_spine(img, 0.5, 0.08, 15.0) == 0.5


def test_prepare_book_smart_split_with_overlap(tmp_path):
    """Сквозная нарезка: корешок найден, перекрытие 2.5% у обеих
    половин, статистика smart_cut."""
    book = tmp_path / "book"
    (book / "images").mkdir(parents=True)
    img = _spread()
    img.save(book / "images" / "0001.jpg", "JPEG", quality=90)
    (book / "manifest.json").write_text(json.dumps(
        {"images": {"1": {"status": "ok", "file": "images/0001.jpg"}}}),
        encoding="utf-8")

    class _Storage:
        def load(self, d):
            return json.loads((d / "manifest.json").read_text())

    cfg = {"prepare": {"aspect_min": 1.15, "no_split_first": 0,
                       "smart_split": True, "split_window": 0.08,
                       "spine_min_depth": 15.0, "split_overlap": 0.025,
                       "split_fraction": 0.5, "jpeg_quality": 90}}
    stats = prepare_book(book, _Storage(), cfg)
    assert stats["split"] == 1
    assert stats["smart_cut"] == 1
    L = Image.open(book / "pages" / "0001-L.jpg")
    R = Image.open(book / "pages" / "0001-R.jpg")
    # перекрытие: ширины суммарно БОЛЬШЕ исходной (каждая заходит за шов)
    assert L.width + R.width > img.width
    assert abs((L.width + R.width) - img.width
               - 2 * int(img.width * 0.025)) <= 4


# ─────────────────────── P1-4: дедуп шва при ingest ───────────────────────

def _raw(n, text, bbox):
    return RawLine(n=n, text=text, bbox_norm=bbox, conf=0.9)


def test_drop_seam_duplicates_exact_and_fuzzy():
    """Строка у шва, найденная у обеих половин — гасим у -R: и точное
    совпадение, и то же чтение с большим контекстом («Никиткиной» у
    «Нижне Никиткиной») — partial_ratio при ОБЕИХ строках у шва."""
    new = [_raw(1, "Никиткиной", [0.01, 0.30, 0.06, 0.34]),
           _raw(2, "Нижне Никиткиной", [0.01, 0.40, 0.07, 0.44]),
           _raw(3, "Евстафий", [0.10, 0.30, 0.50, 0.34])]
    twin = [{"text": "Деревни Нижне Никиткиной", "bbox": [0.3, 0.3, 0.99, 0.34]},
            {"text": "точный дубль текст", "bbox": [0.3, 0.5, 0.99, 0.54]}]
    # точный кейс
    new2 = [_raw(1, "точный дубль текст", [0.01, 0.50, 0.07, 0.54])]
    out2 = _drop_seam_duplicates(new2, twin)
    assert [l.n for l in out2] == []
    # нечёткий кейс: обе строки у шва, одна — с контекстом
    out = _drop_seam_duplicates(new, twin)
    assert [l.n for l in out] == [3]


def test_drop_seam_duplicates_conservative():
    """Не у шва / короткий текст / нет близнеца — НЕ дропаем."""
    new = [_raw(1, "Никиткиной", [0.10, 0.3, 0.50, 0.34]),   # не у края
           _raw(2, "Ив", [0.01, 0.3, 0.05, 0.34]),           # короткий
           _raw(3, "Другой текст", [0.01, 0.3, 0.06, 0.34])]  # нет совпадения
    twin = [{"text": "Деревни Нижне Никиткиной", "bbox": [0.3, 0.3, 0.99, 0.34]}]
    out = _drop_seam_duplicates(new, twin)
    assert [l.n for l in out] == [1, 2, 3]


# ─────────────────────── P3: поисковые hits ───────────────────────

def test_line_hit_substring_and_prefix():
    assert _line_hit("иван петров женат", "петров")
    assert _line_hit("иванова дочь", "иван")          # префикс >= 4
    assert not _line_hit("иван", "петров")
    assert not _line_hit("ив", "иван")                # терм < 4 символов
    assert not _line_hit("", "иван")


def test_collect_hits_lines_and_persons():
    e = {
        "lines": [
            {"line_n": 3, "text_n": "деревня нижне никиткиной старокрещен"},
            {"line_n": 7, "text_n": "иван петров 45 лет"},
        ],
        "p2": [{"fn": "петров", "ni": "иван", "no": "",
                "src": [7, 8]}],
    }
    hits = _collect_hits(e, ["никиткиной", "петров"], 80, set())
    by_line = {h["line_n"]: h["t"] for h in hits}
    assert by_line.get(3) == 0        # никиткиной
    assert by_line.get(7) == 1        # петров (и строка, и source_lines)


def test_collect_hits_cap():
    e = {"lines": [{"line_n": i, "text_n": "иван"} for i in range(1, 60)],
         "p2": []}
    hits = _collect_hits(e, ["иван"], 80, set())
    assert len(hits) == 30


# ─────────────────────── P2-10: словарь книги ───────────────────────

class _FakeConn:
    def __init__(self, persons2, records, places):
        self._data = {"persons2": persons2, "records": records,
                      "places": places}

    def query(self, sql, params=()):
        key = next(k for k in self._data if k in sql)
        return list(self._data[key])


def test_lexicon_hints_rare_vs_frequent():
    """«нижне никиткиной» (1×) против «нижне никитинской» (5×) —
    подсказка, не правка (целевой кейс патчноута, d=3)."""
    conn = _FakeConn(
        persons2=[],
        records=[{"settlement": "Нижне Никитинской"}] * 5
        + [{"settlement": "Нижне Никиткиной"}],
        places=[])
    ents = [{"kind": "settlement", "value": "Нижне Никиткиной"}]
    hints = book_lexicon_hints(conn, 1, ents)
    assert len(hints) == 1
    assert hints[0]["suggestion"] == "нижне никитинской"
    assert hints[0]["freq"] == 5


def test_lexicon_hints_surname_typo():
    """Однобуквенная опечатка фамилии: «Афонасьев» → «афанасьев» (5×)."""
    conn = _FakeConn(
        persons2=[{"fn": "афанасьев"}] * 5 + [{"fn": "афонасьев"}],
        records=[], places=[])
    ents = [{"kind": "surname", "value": "Афонасьев"}]
    hints = book_lexicon_hints(conn, 1, ents)
    assert len(hints) == 1
    assert hints[0]["suggestion"] == "афанасьев"


def test_lexicon_hints_frequent_not_touched():
    """Частая сущность (>= 3) — не «опечатка», уверенное не трогаем."""
    conn = _FakeConn(
        persons2=[{"fn": "петров"}] * 7, records=[], places=[])
    ents = [{"kind": "surname", "value": "Петров"}]
    assert book_lexicon_hints(conn, 1, ents) == []


def test_lexicon_hints_short_guard():
    """Guard len>=4: короткие сущности не сравниваем (rapidfuzz-грабля)."""
    conn = _FakeConn(persons2=[{"fn": "иван"}] * 5,
                     records=[], places=[])
    ents = [{"kind": "surname", "value": "Иван"}]
    assert book_lexicon_hints(conn, 1, ents) == []


def test_page_entities_from_records():
    records = [{"settlement": "деревня Гриб"}, {"settlement": ""}]
    persons2 = [{"f": "Петров"}, {"f": ""}]
    ents = page_entities_from_records(records, persons2)
    assert {"kind": "settlement", "value": "деревня Гриб"} in ents
    assert {"kind": "surname", "value": "Петров"} in ents
    assert len(ents) == 2
