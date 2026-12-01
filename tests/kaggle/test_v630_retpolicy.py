# -*- coding: utf-8 -*-
"""v6.3.0 (K-RET-001/002/003): политика «умного повтора» при обрезке.

Разбор полного прогона 2026-11-16: страница 17-R (finish=length) ушла в
расширенный повтор с лимитом headroom≈5300 ток — 263,1 с монополии
_ENGINE_LOCK (мета карточки), следующие циклы стояли в очереди замка
(99,2 с и 193,1 с), стена страницы 385 с. Здесь фиксируем новую политику:

  • K-RET-001: очередь диспетчера непуста → повтора НЕТ, кусок уходит
    в сплит (_OutputOverflow);
  • K-RET-002: кап повтора min(headroom, max_tokens+1024);
  • K-RET-003 (v6.3.2/Q-3 ОТМЕНЁН): refs-обрезка — НЕ патология
    декодера, а плотная страница (прогон 2026-11-17: 16 страниц с
    gen_len=2048 ушли в сплит по 92–136 с); расширенный повтор теперь
    разрешён и в refs — guard живой очереди сохранён.
"""
from __future__ import annotations

import json

import pytest

from fsbooks_kaggle.services import structurer as S

GOOD = '{"records": [{"n": 1, "persons": []}]}'
TRUNC = '{"records": [{"n": 1, "persons": []}, {"n": 2, "per'


def _lines(n):
    return [{"n": i, "bbox": [0, i, 10, i + 1], "text": f"строка {i}",
             "conf": 0.9} for i in range(1, n + 1)]


def _body(n_lines=30, page_id="17-R"):
    return S.StructureIn(image_b64="img-b64-t1", doc_type="метрика",
                         lines=_lines(n_lines), page_id=page_id, book="B")


class _VEnv:
    """Свой V/STATE (как test_v625_batch): тесты до нас ломают модуль."""

    def __init__(self, monkeypatch, out_style="refs", max_tokens=2048):
        self.saved_v = getattr(S, "V", {})
        self.saved_state = getattr(S, "STATE", None)
        v = {"max_num_seqs": 2, "batch_wait_s": 0.4, "chunk_lines": 65,
             "max_tokens": max_tokens, "out_style": out_style}
        S.V = v
        S.STATE = S._State()
        S.STATE.max_len = 8192
        S.STATE.ok = True
        S.STATE.ready = True

    def __enter__(self):
        return self

    def __exit__(self, *a):
        S.V = self.saved_v
        S.STATE = self.saved_state


@pytest.fixture()
def tel_tmp(tmp_path, monkeypatch):
    """Телеметрия — во временный каталог (иначе no-op)."""
    monkeypatch.setenv("TELEMETRY_DIR", str(tmp_path))
    from fsbooks_kaggle.services import telemetry
    telemetry.reset_for_tests()
    yield tmp_path
    telemetry.reset_for_tests()


def _run_generate_records(monkeypatch, *, finish="length", plen=2800,
                          retry_text=GOOD, parse=None):
    """_generate_records с pregen-обрезкой; возвращает (результат|исключение,
    список вызовов _generate). v6.3.3: счётчик расширенных повторов —
    на вызов (как в бою — на кусок верхнего уровня)."""
    calls = []
    S._PG_TLS.extended_used = 0   # v6.3.3 (FIX-A2): чистый бюджет

    def fake_generate(messages, schema, max_tokens=None):
        calls.append(max_tokens)
        return (retry_text, "structured_outputs", "stop", plen)

    monkeypatch.setattr(S, "_generate", fake_generate)
    if parse is not None:
        monkeypatch.setattr(S, "_parse_json_lenient", parse)
    pg = ([{"role": "user", "content": [
        {"type": "image_url", "image_url": {"url": "data:image/jpeg;base64,x"}},
        {"type": "text", "text": "промпт"}]}], {"schema": 1},
          TRUNC, "structured_outputs", finish, plen)
    return S._generate_records("метрика", {}, _lines(30), "b64",
                               pregen=pg), calls


class TestRefsExtendedRetry:
    """v6.3.2 (Q-3): refs-обрезка получает расширенный повтор при
    ПУСТОЙ очереди (прежний K-RET-003 «refs → только сплит» отменён
    по телеметрии прогона 2026-11-17: 16 плотных страниц по 92–136 с
    сплита). Guard живой очереди сохранён (см. test_refs_busy_queue)."""

    def test_refs_truncation_retries_with_cap(self, monkeypatch, tel_tmp):
        """Salvageable-обрезка в refs + пустая очередь → повтор с капом
        3072, полный ответ, сплита НЕТ."""
        def parse(text):
            # обрезанный JSON спасается частично → salvaged=True
            return ({"records": [{"n": 1}]}, True) \
                if text is TRUNC else ({"records": [1, 2, 3]}, False)

        with _VEnv(monkeypatch, out_style="refs"):
            assert S._JOB_Q.qsize() == 0, "очередь пуста — чистый кейс"
            res, calls = _run_generate_records(monkeypatch, parse=parse)
        assert calls == [3072], f"ожидан расширенный повтор с капом: {calls}"
        assert res[0]["records"] == [1, 2, 3]
        tel = list((tel_tmp / "vlm_telemetry.jsonl").read_text(
            encoding="utf-8").splitlines())
        evs = [json.loads(x)["event"] for x in tel]
        assert "retry_extended" in evs, evs

    def test_refs_unrecoverable_json_retries(self, monkeypatch):
        """Неспасаемый JSON в refs + пустая очередь → расширенный повтор
        (не «ПРЕЖНИЙ ОТВЕТ»-повтор, как в v6.3.0)."""
        def parse(text):
            return (None, False) if text is TRUNC else \
                ({"records": [1, 2, 3]}, False)

        with _VEnv(monkeypatch, out_style="refs"):
            assert S._JOB_Q.qsize() == 0, "очередь пуста — чистый кейс"
            res, calls = _run_generate_records(
                monkeypatch, parse=parse, retry_text=GOOD)
        assert calls == [3072], calls
        assert res[0]["records"] == [1, 2, 3]

    def test_refs_busy_queue_skips_retry(self, monkeypatch, tel_tmp):
        """Guard живой очереди (K-RET-001) работает и в refs: повтор
        держит _ENGINE_LOCK — соседям нельзя вставать стеной."""
        def parse(text):
            return ({"records": [{"n": 1}]}, True) \
                if text is TRUNC else ({"records": [1, 2, 3]}, False)

        monkeypatch.setattr(S._JOB_Q, "qsize", lambda: 1)
        with _VEnv(monkeypatch, out_style="refs"):
            with pytest.raises(S._OutputOverflow):
                _run_generate_records(monkeypatch, parse=parse)
        tel = list((tel_tmp / "vlm_telemetry.jsonl").read_text(
            encoding="utf-8").splitlines())
        evs = [json.loads(x) for x in tel]
        skipped = [e for e in evs if e["event"] == "retry_skipped"]
        assert skipped and skipped[0]["queue_busy"] is True, evs


class TestQueueAwareRetry:
    """K-RET-001: при живой очереди повтора нет — сплит."""

    def test_full_mode_empty_queue_retries_capped(self, monkeypatch, tel_tmp):
        """K-RET-002: full-режим, очередь пуста → повтор с капом 3072
        (не полный headroom 8192-2800-64=5328)."""
        def parse(text):
            return (None, False) if text is TRUNC else \
                ({"records": [1, 2, 3]}, False)

        with _VEnv(monkeypatch, out_style="full"):
            assert S._JOB_Q.qsize() == 0
            res, calls = _run_generate_records(
                monkeypatch, parse=parse, retry_text=GOOD)
        assert 3072 in calls, f"кап max_tokens+1024 не применён: {calls}"
        assert all(c is None or c <= 3072 for c in calls), calls
        assert res[0]["records"] == [1, 2, 3]
        tel = list((tel_tmp / "vlm_telemetry.jsonl").read_text(
            encoding="utf-8").splitlines())
        evs = [json.loads(x)["event"] for x in tel]
        assert "retry_extended" in evs, evs

    def test_full_mode_busy_queue_skips_retry(self, monkeypatch, tel_tmp):
        """K-RET-001: в очереди есть страницы → расширенного повтора нет,
        обрезанный salvage уходит в _OutputOverflow (сплит). qsize
        патчится напрямую: в общем прогоне чужие тесты поднимают
        диспетчер, и реальная заглушка очереди не гарантирована."""
        def parse(text):
            return ({"records": [{"n": 1}]}, True) \
                if text is TRUNC else ({"records": [1, 2, 3]}, False)

        monkeypatch.setattr(S._JOB_Q, "qsize", lambda: 1)
        with _VEnv(monkeypatch, out_style="full"):
            with pytest.raises(S._OutputOverflow):
                _run_generate_records(monkeypatch, parse=parse)
        tel = list((tel_tmp / "vlm_telemetry.jsonl").read_text(
            encoding="utf-8").splitlines())
        evs = [json.loads(x) for x in tel]
        skipped = [e for e in evs if e["event"] == "retry_skipped"]
        assert skipped and skipped[0]["queue_busy"] is True, evs


class TestEngineStats:
    """K-OBS-003: busy/lock_wait раздельно."""

    def test_chat_records_engine_stat(self, monkeypatch):
        class _Out:
            outputs = [type("O", (), {"text": "x", "finish_reason": "stop",
                                      "token_ids": [1]})()]
            prompt_token_ids = [1, 2, 3]

        monkeypatch.setattr(S, "LLM", type("L", (), {
            "chat": staticmethod(lambda *a, **kw: _Out())}))
        before = S._engine_snapshot()
        S._chat([{"role": "user", "content": []}], None)
        after = S._engine_snapshot()
        assert after["calls"] == before["calls"] + 1
        assert after["busy_s"] >= before["busy_s"]
        assert after["lock_wait_s"] >= before["lock_wait_s"]
