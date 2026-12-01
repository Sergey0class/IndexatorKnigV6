# -*- coding: utf-8 -*-
"""v6.2.2 (K-BAT-1/K-BAT-2): скорость VLM-структурировщика на T4.

Боевые карточки 2026-11-15: VLM занимает 91% времени страницы
(110 с/стр в среднем, до 246 с на 0004-R) при здоровом HTR (8.8 с/стр).
Причины по коду structurer.py v6.2.1:
  • половины сплита генерировались ПОСЛЕДОВАТЕЛЬНО (по 60–90 с каждая),
    хотя max_num_seqs=2 и vLLM умеет батчить;
  • «умный повтор» при обрезке запускался и тогда, когда новый лимит
    КОРОЧЕ уже сгенерированного ответа (headroom ≤ gen_len): повтор с
    temperature=0 выдавал ПРЕФИКС имеющегося — 50–90 с впустую.

Фикс v6.2.2:
  • _chat_many/_generate_batch: первый проход всех кусков раунда —
    ОДНИМ вызовом LLM.chat (батч, порядок ответов = порядок запросов);
    разжимание на одиночные — только по _CtxOverflow (виновник в батче
    неизвестен) и отказу structured outputs;
  • _generate_records(pregen=...): батч-результат доезжает до общей
    retry/salvage-логики — одиночный путь не изменился;
  • guard повтора: headroom > gen_len, gen_len = min(кап,
    max_len − plen) — точно вычислимая длина уже сгенерированного
    ответа при finish="length".

Тесты мокают LLM/_generate и НЕ требуют vllm/torch.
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
    from PIL import Image
    buf = io.BytesIO()
    Image.new("RGB", (w, h), (250, 250, 250)).save(
        buf, "JPEG", quality=85)
    return base64.b64encode(buf.getvalue()).decode()


def _lines(n):
    return [{"n": i + 1, "text": f"строка {i + 1}",
             "bbox": [0, i * 10, 100, i * 10 + 8],
             "bbox_norm": [0.0, i / max(n, 1), 0.1, (i + 1) / max(n, 1)]}
            for i in range(n)]


class _FakeOutput:
    def __init__(self, text, finish):
        self.text = text
        self.finish_reason = finish
        self.token_ids = list(range(len(text)))


class _FakeRequestOutput:
    def __init__(self, text, finish, plen):
        self.outputs = [_FakeOutput(text, finish)]
        self.prompt_token_ids = list(range(plen))


class _FakeLLM:
    """Считает вызовы chat; на каждый диалог — свой ответ по порядку."""

    def __init__(self, answers):
        self.answers = list(answers)      # [(text, finish, plen)]
        self.calls = []                   # список переданных диалогов

    def chat(self, messages, sampling_params=None, use_tqdm=False, **kw):
        self.calls.append(messages)
        if isinstance(messages, list) and messages and isinstance(
                messages[0], list):
            n = len(messages)
        else:
            n = 1
        out = []
        for _ in range(n):
            text, finish, plen = self.answers.pop(0)
            out.append(_FakeRequestOutput(text, finish, plen))
        return out if n > 1 else out[0]


# ────────────────────────────── _chat_many ────────────────────────────────

class TestChatMany:
    def test_single_call_for_batch(self):
        """Батч из 2 диалогов — РОВНО один вызов LLM.chat (не два)."""
        llm = _FakeLLM([("a", "stop", 10), ("b", "stop", 20)])
        S.LLM = llm
        try:
            outs = S._chat_many([[{"role": "user", "content": "1"}],
                                 [{"role": "user", "content": "2"}]], None)
            assert len(llm.calls) == 1, "батч должен уйти одним вызовом"
            assert len(outs) == 2
            assert outs[0].outputs[0].text == "a"
            assert outs[1].outputs[0].text == "b", "порядок сохранён"
        finally:
            S.LLM = None

    def test_ctx_overflow_converted(self):
        """ValueError о переполнении из батча → _CtxOverflow (виновник
        неизвестен — разжимает _generate_batch)."""

        class _Boom:
            def chat(self, *a, **kw):
                raise ValueError(
                    "decoder prompt (length 4745) is longer than the "
                    "maximum model length of 4096")

        S.LLM = _Boom()
        try:
            with pytest.raises(S._CtxOverflow):
                S._chat_many([[{"role": "user", "content": "1"}],
                              [{"role": "user", "content": "2"}]], None)
        finally:
            S.LLM = None


# ──────────────────────────── _generate_batch ─────────────────────────────

class TestGenerateBatch:
    def test_single_request_goes_through_generate(self, monkeypatch):
        """Один запрос — прежний одиночный путь (_generate), без LLM."""
        seen = []

        def fake_gen(messages, schema, max_tokens=None):
            seen.append(messages)
            return ("ok", "sp", "stop", 100)

        monkeypatch.setattr(S, "_generate", fake_gen)
        out = S._generate_batch([([{"role": "u", "content": "x"}], None)])
        assert out == [("ok", "sp", "stop", 100)]
        assert len(seen) == 1

    def test_batch_one_llm_call(self, monkeypatch):
        """Два запроса с одной schema — ОДИН LLM.chat, результаты в
        порядке запросов, structured_output отмечен."""
        llm = _FakeLLM([("a", "stop", 10), ("b", "stop", 20)])
        monkeypatch.setattr(S, "LLM", llm)
        # _sampling требует vllm — подменяем на минимальный спарс
        monkeypatch.setattr(
            S, "_sampling",
            lambda max_tokens=None, schema=None, cap=True: ("sp", "spkind"))
        S.STATE = type("St", (), {"max_len": 4096, "vram_gb": 0,
                                  "structured_output": False})()
        try:
            reqs = [([{"role": "u", "content": "1"}], {"type": "object"}),
                    ([{"role": "u", "content": "2"}], {"type": "object"})]
            out = S._generate_batch(reqs)
            assert len(llm.calls) == 1, "должен быть один вызов vLLM"
            assert [r[0] for r in out] == ["a", "b"]
            assert out[0][2] == "stop" and out[1][3] == 20
            assert S.STATE.structured_output is True
        finally:
            S.LLM = None

    def test_ctx_overflow_unrolls_to_single(self, monkeypatch):
        """Батч отклонён целиком (контекст) → разжимание: каждый кусок
        идёт одиночным _generate (каждый сам решает свою судьбу)."""
        single_calls = []

        def fake_gen(messages, schema, max_tokens=None):
            single_calls.append(messages[0]["content"][0]["text"]
                                if isinstance(messages[0]["content"], list)
                                else str(messages))
            return ("ok", None, "stop", 100)

        monkeypatch.setattr(S, "_generate", fake_gen)

        class _Boom:
            def chat(self, *a, **kw):
                raise ValueError(
                    "decoder prompt (length 4745) is longer than the "
                    "maximum model length of 4096")

        monkeypatch.setattr(S, "LLM", _Boom())
        monkeypatch.setattr(
            S, "_sampling",
            lambda max_tokens=None, schema=None, cap=True: ("sp", "spkind"))
        reqs = [([{"role": "u", "content": [
            {"type": "text", "text": "первый"}]}], None),
                ([{"role": "u", "content": [
                    {"type": "text", "text": "второй"}]}], None)]
        out = S._generate_batch(reqs)
        assert len(single_calls) == 2, "разжатие на одиночные вызовы"
        assert [r[0] for r in out] == ["ok", "ok"]


# ───────────────────── K-BAT-2: guard полезности повтора ──────────────────

class TestRetryGuard:
    GOOD = '{"records": [{"n": 1, "source_lines": [1]}]}'
    TRUNC = ('{"records": [{"n": 1, "source_lines": [1]}, '
             '{"n": 2, "source_')

    def test_no_retry_when_headroom_below_generated(self, monkeypatch):
        """T4-боевой случай: промпт 3000, max_len 4096, кап 2048 →
        сгенерировано 1096, headroom 1032 < 1096: повтор вернул бы
        ПРЕФИКС — НЕ запускается (одна генерация, не две)."""
        S.STATE = type("St", (), {"max_len": 4096, "vram_gb": 0})()
        S.V = {"max_tokens": 4096}
        calls = []

        def fake_gen(messages, schema, max_tokens=None):
            calls.append(max_tokens)
            return self.TRUNC, None, "length", 3000

        monkeypatch.setattr(S, "_generate", fake_gen)
        monkeypatch.setattr(S, "prepare_image", lambda b64: b64)
        try:
            # обрезанный salvage → _OutputOverflow (кусок уйдёт в сплит —
            # это правильно); здесь проверяем ТОЛЬКО число генераций
            with pytest.raises(S._OutputOverflow):
                S._generate_records("метрика", {}, _lines(4), _img_b64())
        finally:
            del S.V
        assert calls == [None], \
            f"повтор не должен запускаться (одна генерация): {calls}"

    def test_retry_runs_when_it_can_extend(self, monkeypatch):
        """Большой контекст (8k): промпт 4000, кап 4096 → сгенерировано
        4096, headroom 4128 > 4096 — повтор МОЖЕТ удлинить: запускается
        с max_tokens=headroom (регресс-фикс v6.2.1 сохранён)."""
        S.STATE = type("St", (), {"max_len": 8192, "vram_gb": 0})()
        S.V = {"max_tokens": 4096}
        calls = []

        def fake_gen(messages, schema, max_tokens=None):
            calls.append(max_tokens)
            if len(calls) == 1:
                return self.TRUNC, None, "length", 4000
            return self.GOOD, None, "stop", 4000

        monkeypatch.setattr(S, "_generate", fake_gen)
        monkeypatch.setattr(S, "prepare_image", lambda b64: b64)
        try:
            data, kind, note = S._generate_records(
                "метрика", {}, _lines(4), _img_b64())
        finally:
            del S.V
        assert calls[1] == 8192 - 4000 - 64, calls
        assert data and data["records"]


# ──────────────────── K-BAT-1: раунды в _solve_parts_rounds ───────────────

class TestRounds:
    GOOD2 = ('{"records": [{"n": 1, "source_lines": [1]}, '
             '{"n": 2, "source_lines": [2]}]}')

    def test_second_round_batches_new_splits(self, monkeypatch):
        """Обе половины раунда 1 снова обрезаны → их половины (4 куска)
        идут ОДНИМ батчем раунда 2 (не четырьмя вызовами)."""
        S.STATE = type("St", (), {"max_len": 4096, "vram_gb": 0})()
        S.V = {"max_tokens": 4096, "chunk_lines": 65}
        rounds = []

        # первый одиночный вызов (целая страница) — обрезка
        monkeypatch.setattr(
            S, "_generate",
            lambda m, s, mt=None: (self.GOOD2[:-60], None, "length", 4000))
        monkeypatch.setattr(S, "prepare_image", lambda b64: b64)

        def fake_batch(reqs):
            rounds.append(len(reqs))
            # раунд 1 (2 половины): обе обрезаны → сплит;
            # раунд 2 (4 четверти): чисто
            if len(rounds) == 1:
                return [(self.GOOD2[:-60], None, "length", 4000)] * len(reqs)
            return [(self.GOOD2, None, "stop", 800)] * len(reqs)

        monkeypatch.setattr(S, "_generate_batch", fake_batch)
        try:
            data, kind, notes = S._records_for_lines(
                "метрика", {}, _lines(60), _img_b64())
        finally:
            del S.V
        assert rounds == [2, 4], \
            f"раунды: {rounds} (ожидаются [2, 4] — батч на каждый)"
        assert data and data["records"], notes
