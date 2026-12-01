# -*- coding: utf-8 -*-
"""v6.3.2 (S-1): 5xx на poll/submit — транзиентные, а не фатальные.

Прогон 2026-11-17: ядро Kaggle умирало дважды → cloudflared
поднимался медленнее, чем шёл опрос → 502/530 СЕРИЯМИ роняли страницы
(12 упавших), хотя соседние опросы проходили. Теперь 5xx на poll
терпится с общим счётчиком fails (poll_fail_tolerance), 404/401 —
по-прежнему фатальны.
"""
from __future__ import annotations

import pytest

from fsbooks.infra.ai import gateway_http as gh
from fsbooks.infra.ai.gateway_http import GatewayClient

CFG = {
    "indexer": {"timeout_sec": 30, "poll_interval": 0.01,
                "poll_fail_tolerance": 8, "use_async": True},
    "ai": {"api_path": "/ocr", "health_path": "/health", "model": "a",
           "max_tokens": 100, "temperature": 0.0, "seed": 1},
}


class _Resp:
    def __init__(self, status_code: int, json_data=None, text=""):
        self.status_code = status_code
        self._json = json_data
        self.text = text
        self.headers = {"content-type": "application/json"}

    def json(self):
        if self._json is None:
            raise ValueError("no json")
        return self._json


def _client(monkeypatch, responses):
    """GatewayClient с фейковой сессией: responses — список (method,
    url_suffix) -> _Resp; вызовы по порядку."""
    calls = []

    class _Sess:
        def post(self, url, **kw):
            calls.append(("POST", url))
            return responses["post"](len(calls))

        def get(self, url, **kw):
            calls.append(("GET", url))
            return responses["get"](len(calls))

    monkeypatch.setattr(gh.requests, "Session", lambda: _Sess())
    gc = GatewayClient("http://fake", "", CFG)
    gc._sess = _Sess()
    return gc, calls


def test_poll_5xx_series_tolerated(monkeypatch):
    """502×3 на poll → затем 200 done: страница НЕ падает (прогон
    2026-11-17: именно так терялись страницы при смерти ядра)."""
    done = _Resp(200, {"status": "done", "ok": True, "card":
                       {"ok": True, "data": {}, "duration_s": 1.0}})
    seq = {"post": lambda n: _Resp(200, {"ok": True, "job_id": "j1",
                                         "status": "queued"}),
           "get": lambda n: _Resp(502, None, "bad gateway")
           if n <= 4 else done}
    gc, _ = _client(monkeypatch, seq)
    res = gc.ocr("img", "prompt", page_id="0001-L")
    assert res["ok"] is True


def test_poll_5xx_over_tolerance_raises(monkeypatch):
    """Серия 5xx длиннее poll_fail_tolerance — внятная ошибка связи
    (рубильник индексации уйдёт в ПАУЗУ S-2, не в мгновенный fail)."""
    seq = {"post": lambda n: _Resp(200, {"ok": True, "job_id": "j1",
                                         "status": "queued"}),
           "get": lambda n: _Resp(530, None, "origin down")}
    gc, _ = _client(monkeypatch, seq)
    with pytest.raises(RuntimeError, match="530"):
        gc.ocr("img", "prompt", page_id="0001-L")


def test_poll_404_still_fatal(monkeypatch):
    """404 = задание исчезло (перезапуск сервиса) — это НЕ транзиентное."""
    seq = {"post": lambda n: _Resp(200, {"ok": True, "job_id": "j1",
                                         "status": "queued"}),
           "get": lambda n: _Resp(404, None, "no job")}
    gc, _ = _client(monkeypatch, seq)
    with pytest.raises(RuntimeError, match="исчезло"):
        gc.ocr("img", "prompt", page_id="0001-L")


def test_submit_5xx_one_retry(monkeypatch):
    """530 на submit → короткий повтор → 200: пережили мигание туннеля."""
    state = {"n": 0}

    def post(n):
        state["n"] += 1
        if state["n"] == 1:
            return _Resp(530, None, "tunnel down")
        return _Resp(200, {"ok": True, "job_id": "j2", "status": "queued"})

    done = _Resp(200, {"status": "done", "ok": True, "card":
                       {"ok": True, "data": {}, "duration_s": 1.0}})
    seq = {"post": post, "get": lambda n: done}
    gc, _ = _client(monkeypatch, seq)
    res = gc.ocr("img", "prompt", page_id="0002-R")
    assert res["ok"] is True
    assert state["n"] == 2


def test_submit_401_immediate(monkeypatch):
    seq = {"post": lambda n: _Resp(401, None, "unauthorized"),
           "get": lambda n: _Resp(200, {})}
    gc, _ = _client(monkeypatch, seq)
    with pytest.raises(RuntimeError, match="401"):
        gc.ocr("img", "prompt", page_id="0001-L")
