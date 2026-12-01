# -*- coding: utf-8 -*-
"""v6.2.1 (баг 4): ошибки ИИ при индексации — резать при обрезке вывода.

Боевые карточки v6.2.0 (index.zip, 19 страниц): почти на каждой плотной
странице заметка «ответ VLM обрезан лимитом токенов — сохранены целые
записи (salvage)» — записи ТЕРЯЮТСЯ; 0010-R: «BadJSON: JSON не парсится
и не чинится salvage» → vlm.ok=false, страница без записей вовсе.

Причины (по коду structurer.py):
  • _max_tokens_cap на T4 даёт 2048, промпт+2048 ≥ 4096 → vLLM режет
    ответ по лимиту (finish_reason='length') → salvage сохраняет только
    ЦЕЛЫЕ записи, хвост теряется;
  • «умный повтор с расширенным лимитом» имеет условие
    headroom > tok_cap + 256 — на T4 (max_len=4096, промпт ≥ 2000)
    невыполнимо НИКОГДА: мёртвый код;
  • BadJSON после ретрая поднимается наружу → страница без записей.

Фикс v6.2.1 (K-OUT-001): обрезка с потерей записей и BadJSON на куске
> _MIN_CTX_CHUNK_LINES строк → кусок РЕЖЕТСЯ ПОПОЛАМ (та же механика,
    что K-CTX-001 у промпт-переполнения); повтор с расширенным лимитом
выпрямлен (headroom > 256). Ниже — тесты с фейковым _generate.
"""
from __future__ import annotations

import base64
import io
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO_ROOT / "fsbooks_kaggle"))

from services import structurer as S  # noqa: E402


def _img_b64(w=200, h=300) -> str:
    """Настоящая картинка: prepare_image/_crop декодируют b64."""
    from PIL import Image
    buf = io.BytesIO()
    Image.new("RGB", (w, h), (250, 250, 250)).save(
        buf, "JPEG", quality=85)
    return base64.b64encode(buf.getvalue()).decode()


def _lines(n, text="строка"):
    return [{"n": i + 1, "text": f"{text} {i + 1}",
             "bbox": [0, i * 10, 100, i * 10 + 8],
             "bbox_norm": [0.0, (i) / max(n, 1), 0.1, (i + 1) / max(n, 1)]}
            for i in range(n)]


@pytest.fixture(autouse=True)
def _fast_image(monkeypatch):
    """Кроп/ресайз не трогаем — тяжёлой PIL-математики в тестах нет."""
    monkeypatch.setattr(S, "prepare_image", lambda b64: b64)


class _GenScript:
    """Подмена S._generate: сценарий вызовов по количеству строк."""

    def __init__(self, script):
        self.script = list(script)   # список (text, finish, plen)
        self.calls = []

    def __call__(self, messages, schema, max_tokens=None):
        self.calls.append({"schema": schema is not None,
                           "max_tokens": max_tokens})
        text, finish, plen = self.script.pop(0)
        return text, None, finish, plen


class _BatchScript:
    """v6.2.2 (K-BAT-1): подмена S._generate_batch — ОДИН вызов на
    раунд, возвращает len(reqs) генераций по сценарию (половины сплита
    идут батчем, а не по одному)."""

    def __init__(self, script):
        self.script = list(script)   # список (text, finish, plen)
        self.rounds: list[int] = []

    def __call__(self, reqs):
        self.rounds.append(len(reqs))
        out = []
        for _ in reqs:
            text, finish, plen = self.script.pop(0)
            out.append((text, None, finish, plen))
        return out


# JSON-ответы
GOOD = '{"records": [{"n": 1, "source_lines": [1]}]}'
GOOD2 = '{"records": [{"n": 1, "source_lines": [1]}, {"n": 2, "source_lines": [2]}]}'
# обрезанный JSON: вторая запись потеряна, salvage вернёт первую
TRUNC = '{"records": [{"n": 1, "source_lines": [1]}, {"n": 2, "source_'


class TestExtendedLimitRetry:
    def test_retry_uses_real_headroom(self, monkeypatch):
        """Повтор при обрезке берёт реальный остаток контекста
        (headroom = max_len - промпт - 64), а не мёртвое условие
        headroom > tok_cap + 256."""
        state = S.STATE = type("St", (), {"max_len": 8192,
                                          "vram_gb": 0})()
        gen = _GenScript([
            (TRUNC, "length", 4000),          # первый ответ обрезан
            (GOOD2, "stop", 4000),             # повтор с расширенным
        ])
        monkeypatch.setattr(S, "_generate", gen)
        S.V = {"max_tokens": 4096}
        try:
            data, kind, note = S._generate_records(
                "метрика", {}, _lines(4), _img_b64())
        finally:
            del S.V
        assert data and len(data["records"]) == 2
        assert gen.calls[1]["max_tokens"] == 8192 - 4000 - 64, \
            "повтор должен получить РЕАЛЬНЫЙ остаток контекста"

    def test_no_retry_when_no_headroom(self, monkeypatch):
        """Остатка нет (промпт уже у потолка) → повтора нет; маленький
        кусок (≤12 строк) отдаёт спасённые записи честной заметкой."""
        S.STATE = type("St", (), {"max_len": 4096, "vram_gb": 0})()
        gen = _GenScript([(TRUNC, "length", 4020)])
        monkeypatch.setattr(S, "_generate", gen)
        S.V = {"max_tokens": 4096}
        try:
            data, kind, note = S._records_for_lines(
                "метрика", {}, _lines(4), _img_b64())
        finally:
            del S.V
        assert len(gen.calls) == 1, "повтора быть не должно (нет места)"
        assert data and data.get("records"), \
            "маленький кусок: salvage остаётся страховкой"
        assert "salvage" in note and "порог" in note, \
            f"заметка о salvage на маленьком куске: {note!r}"


class TestOutputOverflowSplits:
    def test_truncated_salvage_splits_in_halves(self, monkeypatch):
        """Обрезка ответа с потерей записей на куске 40 строк →
        КУСОК РЕЖЕТСЯ ПОПОЛАМ, обе половины идут ОДНИМ БАТЧЕМ (v6.2.2
        K-BAT-1), записи сливаются: 1 (salvage) → 2+2 (половины)."""
        S.STATE = type("St", (), {"max_len": 4096, "vram_gb": 0})()
        S.V = {"max_tokens": 4096, "chunk_lines": 65}
        calls = {"n": 0}

        # первый вызов (одиночный): обрезка, потеря записи
        gen = _GenScript([(TRUNC, "length", 4000)])
        monkeypatch.setattr(S, "_generate", gen)
        # раунд 1 (батч из двух половин): обе чисто
        batch = _BatchScript([(GOOD2, "stop", 800),
                              (GOOD2, "stop", 800)])
        monkeypatch.setattr(S, "_generate_batch", batch)
        try:
            data, kind, notes = S._records_for_lines(
                "метрика", {}, _lines(40), _img_b64())
        finally:
            del S.V
        recs = data["records"]
        assert len(recs) >= 3, \
            f"записи потеряны: {len(recs)}; notes={notes}"
        assert any("разбит" in str(notes) or "разрез" in str(notes)
                   or "пополам" in str(notes) for n in
                   (notes if isinstance(notes, list) else [notes])), \
            f"нет заметки о нарезке: {notes}"
        # v6.2.2: половины — ОДНИМ батчем (один раунд), не двумя вызовами
        assert batch.rounds == [2], batch.rounds

    def test_badjson_splits_instead_of_losing_page(self, monkeypatch):
        """BadJSON на большом куске → нарезка пополам, а НЕ «страница
        без записей» (инцидент 0010-R)."""
        S.STATE = type("St", (), {"max_len": 4096, "vram_gb": 0})()
        S.V = {"max_tokens": 4096, "chunk_lines": 65}
        # одиночный путь: BadJSON + ретрай честным JSON — тоже мусор
        gen = _GenScript([
            ("{\nсломанный мусор", "stop", 2000),   # BadJSON путь
            ("{\nсломанный мусор", "stop", 2000),  # ретрай честным JSON
        ])
        monkeypatch.setattr(S, "_generate", gen)
        # раунд половин: обе чисто (одним батчем)
        batch = _BatchScript([(GOOD2, "stop", 800),
                              (GOOD2, "stop", 800)])
        monkeypatch.setattr(S, "_generate_batch", batch)
        try:
            data, kind, notes = S._records_for_lines(
                "метрика", {}, _lines(39), _img_b64())
        finally:
            del S.V
        assert data and data.get("records"), \
            f"BadJSON съел страницу: data={data}"

    def test_small_chunk_badjson_stays_honest(self, monkeypatch):
        """Кусок ≤ _MIN_CTX_CHUNK_LINES строк: резать некуда —
        честный BadJSON наверх (заметка vlm_notes), не цикл."""
        S.STATE = type("St", (), {"max_len": 4096, "vram_gb": 0})()
        S.V = {"max_tokens": 4096}
        script = _GenScript([
            ("мусор", "stop", 2000),
            ("мусор2", "stop", 2000),
        ])
        monkeypatch.setattr(S, "_generate", script)
        try:
            with pytest.raises(S.BadJSON):
                S._records_for_lines("метрика", {}, _lines(10), _img_b64())
        finally:
            del S.V

    def test_split_depth_bounded(self, monkeypatch):
        """Глубина нарезки ограничена (_MAX_CTX_SPLITS): на исчерпании —
        честная ошибка, не бесконечная рекурсия."""
        S.STATE = type("St", (), {"max_len": 4096, "vram_gb": 0})()
        S.V = {"max_tokens": 4096, "chunk_lines": 65}

        def always_bad(messages, schema, max_tokens=None):
            return "мусор", None, "stop", 1500

        monkeypatch.setattr(S, "_generate", always_bad)
        monkeypatch.setattr(
            S, "_generate_batch",
            lambda reqs: [("мусор", None, "stop", 1500)] * len(reqs))
        try:
            with pytest.raises((S.BadJSON, S._CtxOverflow, ValueError)):
                S._records_for_lines("метрика", {}, _lines(64), _img_b64())
        finally:
            del S.V


class TestCtxOverflowRegression:
    def test_prompt_overflow_still_splits(self, monkeypatch):
        """Регресс: переполнение ПРОМПТА (K-CTX-001) продолжает
        резаться пополам — прежний боевой случай."""

        def gen(messages, schema, max_tokens=None):
            raise ValueError(
                "decoder prompt (length 4745) is longer than the "
                "maximum model length of 4096")

        monkeypatch.setattr(S, "_generate", gen)
        S.STATE = type("St", (), {"max_len": 4096, "vram_gb": 0})()
        S.V = {"max_tokens": 4096, "chunk_lines": 65}
        batch = _BatchScript([(GOOD2, "stop", 900), (GOOD2, "stop", 900)])
        monkeypatch.setattr(S, "_generate_batch", batch)
        try:
            data, kind, notes = S._records_for_lines(
                "метрика", {}, _lines(48), _img_b64())
        finally:
            del S.V
        assert data["records"]


def _first_bad_then_good(bad_gen, good_script, messages, schema,
                         max_tokens=None):
    """Первый вызов падает переполнением промпта, дальше — хорошие."""
    if not getattr(_first_bad_then_good, "fired", False):
        _first_bad_then_good.fired = True
        return bad_gen(messages, schema, max_tokens)
    return good_script(messages, schema, max_tokens)
