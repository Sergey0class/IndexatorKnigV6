# -*- coding: utf-8 -*-
"""v6.3.1 (K-TEL-007, Г-3): телеметрия GatewayClient — HTTP-детали.

Эмуляции проблем по этапу 4:
  • async happy path → submit(async)+done(async);
  • кэш-хит → submit(cache)+done(cache);
  • «туннель мигнул» → серия poll_fail(fails=1..N) + done;
  • HTTP 530 на submit (инцидент 2026-11-16) → http_error + RuntimeError;
  • 401 неверный ключ → http_error(status=401);
  • старый шлюз 404 на /ocr/async → fallback_sync + синхронный путь;
  • health → health_probe(ok, version).
"""
from __future__ import annotations

import json

import pytest
import requests as _requests

from fsbooks.infra import telemetry
from fsbooks.infra.ai.gateway_http import GatewayClient


@pytest.fixture(autouse=True)
def _isolate(tmp_path, monkeypatch):
    monkeypatch.delenv("TELEMETRY_DIR", raising=False)
    monkeypatch.delenv("TELEMETRY_MAX_BYTES", raising=False)
    telemetry.reset_for_tests()
    telemetry.init(tmp_path / "tel")
    yield
    telemetry.reset_for_tests()


CFG = {
    "indexer": {"timeout_sec": 30, "use_async": True, "poll_interval": 0.001,
                "poll_fail_tolerance": 8, "max_image_side": 100,
                "jpeg_quality": 88},
    "ai": {"api_path": "/ocr", "health_path": "/health", "model": "a",
           "max_tokens": 100, "temperature": 0.0, "seed": 1},
}

CARD = {"ok": True, "schema_version": "2.1", "data": {},
        "duration_s": 20.0}


class _Resp:
    def __init__(self, status_code=200, json_data=None, text=""):
        self.status_code = status_code
        self._json = json_data
        self.text = text
        self.headers = {"content-type": "application/json"}

    def json(self):
        if self._json is None:
            raise ValueError("no json")
        return self._json

    def raise_for_status(self):
        if self.status_code >= 400:
            raise _requests.HTTPError(f"{self.status_code}")


class FakeSession:
    """Скриптованная сессия: ответы выдаются ПО ПОРЯДКУ на каждый
    (method, fragment); последний сценарий фрагмента повторяется."""

    def __init__(self, script):
        self.script = script
        self.calls: list[tuple[str, str]] = []
        self._cursors: dict[tuple[str, str], int] = {}
        self._seq: dict[tuple[str, str], list] = {}
        for m, frag, val in script:
            self._seq.setdefault((m, frag), []).append(val)

    def _match(self, method, url):
        self.calls.append((method, url))
        for key in self._seq:
            m, frag = key
            if m == method and frag in url:
                seq = self._seq[key]
                i = self._cursors.get(key, 0)
                val = seq[min(i, len(seq) - 1)]
                self._cursors[key] = i + 1
                if isinstance(val, Exception):
                    raise val
                return val
        raise AssertionError(f"нет сценария для {method} {url}")

    def post(self, url, **kw):
        return self._match("POST", url)

    def get(self, url, **kw):
        return self._match("GET", url)


def _client(script) -> GatewayClient:
    gc = GatewayClient("https://tun.example.com", "", CFG)
    gc._sess = FakeSession(script)
    return gc


def _events(tmp_path):
    p = tmp_path / "tel" / "client_telemetry.jsonl"
    if not p.exists():
        return []
    return [json.loads(x) for x in
            p.read_text(encoding="utf-8").strip().splitlines() if x]


def _kinds(tmp_path):
    return [e["event"] for e in _events(tmp_path)]


# ───────────────────── async happy path ───────────────────────────────

def test_async_happy_path(tmp_path):
    gc = _client([
        ("POST", "/ocr/async", _Resp(200, {"ok": True, "job_id": "j1"})),
        ("GET", "/ocr/result", _Resp(200, {"status": "queued"})),
        ("GET", "/ocr/result", _Resp(200, {"status": "running"})),
        ("GET", "/ocr/result", _Resp(200, {"status": "done", "ok": True,
                                           "card": CARD})),
    ])
    r = gc.ocr("b64", "p", page_id="0007-R", book="B")
    assert r["ok"] is True
    ev = _events(tmp_path)
    assert _kinds(tmp_path) == ["submit", "done"]
    sub, done = ev
    assert sub["mode"] == "async" and sub["job_id"] == "j1"
    assert sub["page_id"] == "0007-R" and sub["book"] == "B"
    assert done["mode"] == "async" and done["elapsed_s"] >= 0


def test_cache_hit(tmp_path):
    gc = _client([
        ("POST", "/ocr/async", _Resp(200, {"ok": True, "status": "done",
                                           "card": CARD})),
    ])
    r = gc.ocr("b64", "p", page_id="0005-L", book="B")
    assert r["ok"] is True
    ev = _events(tmp_path)
    assert [e["mode"] for e in ev] == ["cache", "cache"]
    assert ev[0]["event"] == "submit" and ev[1]["event"] == "done"


# ───────────────────── эмуляция: туннель мигнул ───────────────────────

def test_poll_fail_series(tmp_path):
    gc = _client([
        ("POST", "/ocr/async", _Resp(200, {"ok": True, "job_id": "j2"})),
        ("GET", "/ocr/result", _requests.ConnectionError("reset by peer")),
        ("GET", "/ocr/result", _requests.ConnectionError("reset by peer")),
        ("GET", "/ocr/result", _requests.ConnectionError("reset by peer")),
        ("GET", "/ocr/result", _Resp(200, {"status": "done", "ok": True,
                                           "card": CARD})),
    ])
    r = gc.ocr("b64", "p", page_id="0010-R", book="B")
    assert r["ok"] is True
    fails = [e for e in _events(tmp_path) if e["event"] == "poll_fail"]
    assert [f["fails"] for f in fails] == [1, 2, 3]
    assert all("reset by peer" in f["err"] for f in fails)
    assert _kinds(tmp_path)[-1] == "done"


# ───────────────────── эмуляция: HTTP 530 / 401 ───────────────────────

def test_http_530_on_submit(tmp_path):
    """v6.3.2 (S-1): 530 на submit — один короткий повтор, затем
    внятная ошибка; телеметрия — http_transient (это мигание туннеля,
    не фатальный http_error, как в v6.3.1)."""
    gc = _client([
        ("POST", "/ocr/async", _Resp(530, text="origin unreachable")),
    ])
    with pytest.raises(RuntimeError, match="530"):
        gc.ocr("b64", "p", page_id="0042-R", book="B")
    ev = _events(tmp_path)
    tr = [e for e in ev if e["event"] == "http_transient"]
    assert len(tr) == 1
    assert tr[0]["status"] == 530
    assert tr[0]["where"] == "async-submit"
    assert tr[0]["page_id"] == "0042-R"
    # жёсткий http_error больше не пишется — 5xx транзиентны
    assert not [e for e in ev if e["event"] == "http_error"]


def test_401_bad_key(tmp_path):
    gc = _client([
        ("POST", "/ocr/async", _Resp(401, text="unauthorized")),
    ])
    with pytest.raises(RuntimeError, match="401"):
        gc.ocr("b64", "p", page_id="X", book="B")
    errs = [e for e in _events(tmp_path) if e["event"] == "http_error"]
    assert errs and errs[0]["status"] == 401


# ───────────────────── старый шлюз: fallback на sync ──────────────────

def test_fallback_sync_on_404(tmp_path):
    gc = _client([
        ("POST", "/ocr/async", _Resp(404, text="not found")),
        ("POST", "/ocr", _Resp(200, {"ok": True, "card": CARD})),
    ])
    r = gc.ocr("b64", "p", page_id="0011-L", book="B")
    assert r["ok"] is True
    kinds = _kinds(tmp_path)
    assert "fallback_sync" in kinds
    fb = [e for e in _events(tmp_path) if e["event"] == "fallback_sync"][0]
    assert "старый шлюз" in fb["reason"]
    assert kinds[-2:] == ["submit", "done"]
    sub = [e for e in _events(tmp_path) if e["event"] == "submit"][0]
    assert sub["mode"] == "sync"


# ───────────────────── health ─────────────────────────────────────────

def test_health_probe(tmp_path):
    gc = _client([
        ("GET", "/health", _Resp(200, {"version": "6.3.1",
                                       "backends": {"vlm": True,
                                                    "htr": True}})),
    ])
    h = gc.health()
    assert h["ok"] is True
    ev = _events(tmp_path)
    assert len(ev) == 1 and ev[0]["event"] == "health_probe"
    assert ev[0]["ok"] is True and ev[0]["version"] == "6.3.1"


def test_health_probe_fail(tmp_path):
    gc = _client([
        ("GET", "/health", _requests.ConnectionError("no route")),
    ])
    h = gc.health()
    assert h["ok"] is False
    ev = _events(tmp_path)
    assert ev[0]["event"] == "health_probe" and ev[0]["ok"] is False
    assert "no route" in ev[0]["msg"]


# ───────────────────── no-op без init ─────────────────────────────────

def test_noop_without_init(tmp_path, monkeypatch):
    monkeypatch.delenv("TELEMETRY_DIR", raising=False)
    telemetry.reset_for_tests()
    gc = _client([
        ("POST", "/ocr/async", _Resp(200, {"ok": True, "status": "done",
                                           "card": CARD})),
    ])
    assert gc.ocr("b64", "p", page_id="Z", book="B")["ok"] is True
    assert _events(tmp_path) == []
