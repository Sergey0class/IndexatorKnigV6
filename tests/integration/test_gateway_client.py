"""Characterization: app/indexer.py::GatewayClient (без сети).

requests.get/post патчатся через monkeypatch — контролируем HTTP-ответы.
Покрывает encode_image (PIL), ocr (v1/v2.1/401/413/ok=False), health.
"""
from __future__ import annotations

from pathlib import Path

import pytest
from PIL import Image

from app.indexer import GatewayClient


CFG = {
    "indexer": {"timeout_sec": 60, "max_image_side": 100, "jpeg_quality": 88},
    "ai": {"api_path": "/ocr", "health_path": "/health", "model": "a",
           "max_tokens": 100, "temperature": 0.0, "seed": 1},
}


@pytest.fixture(autouse=True)
def _fake_session(monkeypatch):
    """OPT-003: GatewayClient теперь ходит через requests.Session (keep-alive).
    Фейковая сессия делегирует .get/.post к модульным requests.get/post —
    все существующие monkeypatch-паттерны продолжают работать."""
    import fsbooks.infra.ai.gateway_http as gh

    class _Sess:
        def post(self, *a, **kw):
            return gh.requests.post(*a, **kw)

        def get(self, *a, **kw):
            return gh.requests.get(*a, **kw)

    monkeypatch.setattr(gh.requests, "Session", lambda: _Sess())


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


# ───────────────────────── encode_image ────────────────────────────────

@pytest.mark.char
def test_encode_image_resizes(tmp_path):
    p = tmp_path / "big.jpg"
    Image.new("RGB", (400, 300), (128, 128, 128)).save(p, "JPEG")
    gc = GatewayClient("http://fake", "", CFG)
    b64 = gc.encode_image(p)
    assert isinstance(b64, str)
    assert len(b64) > 50


@pytest.mark.char
def test_encode_image_small_kept(tmp_path):
    p = tmp_path / "small.jpg"
    Image.new("RGB", (50, 50), (128, 128, 128)).save(p, "JPEG")
    gc = GatewayClient("http://fake", "", CFG)
    b64 = gc.encode_image(p)
    assert isinstance(b64, str)


@pytest.mark.char
def test_encode_image_broken(tmp_path):
    p = tmp_path / "broken.jpg"
    p.write_bytes(b"not a jpeg")
    gc = GatewayClient("http://fake", "", CFG)
    with pytest.raises(Exception):
        gc.encode_image(p)


# ───────────────────────────── ocr ─────────────────────────────────────

@pytest.mark.char
def test_ocr_v21(monkeypatch):
    card = {"ok": True, "schema_version": "2.1", "data": {}}
    resp = _Resp(200, {"ok": True, "card": card})
    monkeypatch.setattr("fsbooks.infra.ai.gateway_http.requests.post", lambda *a, **kw: resp)
    gc = GatewayClient("http://fake", "", CFG)
    r = gc.ocr("b64", "prompt", doc_type="исповедка", mode="htr+vlm",
               page_id="1", book="B")
    assert r["ok"] is True
    assert r["card"] is card


@pytest.mark.char
def test_ocr_v1(monkeypatch):
    resp = _Resp(200, {"ok": True,
                        "a": {"ok": True, "text": "text_a", "elapsed_s": 1.2}})
    monkeypatch.setattr("fsbooks.infra.ai.gateway_http.requests.post", lambda *a, **kw: resp)
    gc = GatewayClient("http://fake", "", CFG)
    r = gc.ocr("b64", "prompt")
    assert r["ok"] is True
    assert r["text"] == "text_a"


@pytest.mark.char
def test_ocr_401(monkeypatch):
    resp = _Resp(401, text="unauthorized")
    monkeypatch.setattr("fsbooks.infra.ai.gateway_http.requests.post", lambda *a, **kw: resp)
    gc = GatewayClient("http://fake", "key", CFG)
    with pytest.raises(RuntimeError, match="401"):
        gc.ocr("b64", "prompt")


@pytest.mark.char
def test_ocr_413(monkeypatch):
    resp = _Resp(413, text="too large")
    monkeypatch.setattr("fsbooks.infra.ai.gateway_http.requests.post", lambda *a, **kw: resp)
    gc = GatewayClient("http://fake", "", CFG)
    with pytest.raises(RuntimeError, match="413"):
        gc.ocr("b64", "prompt")


@pytest.mark.char
def test_ocr_backends_failed(monkeypatch):
    resp = _Resp(200, {"ok": False,
                        "a": {"ok": False, "error": "a_failed"}})
    monkeypatch.setattr("fsbooks.infra.ai.gateway_http.requests.post", lambda *a, **kw: resp)
    gc = GatewayClient("http://fake", "", CFG)
    with pytest.raises(RuntimeError, match="бекенды не ответили"):
        gc.ocr("b64", "prompt")


# ────────────────────────────── health ────────────────────────────────

@pytest.mark.char
def test_health_ok(monkeypatch):
    resp = _Resp(200, {"backends": {"htr": True, "vlm": True},
                        "timeout_s": 1620})
    monkeypatch.setattr("fsbooks.infra.ai.gateway_http.requests.get", lambda *a, **kw: resp)
    gc = GatewayClient("http://fake", "", CFG)
    r = gc.health()
    assert r["ok"] is True
    assert "htr" in r["msg"]
    assert "1620" in r["msg"]


@pytest.mark.char
def test_health_no_url():
    gc = GatewayClient("", "", CFG)
    r = gc.health()
    assert r["ok"] is False
    assert "URL" in r["msg"]


@pytest.mark.char
def test_health_network_error(monkeypatch):
    def boom(*a, **kw):
        raise ConnectionError("no route")
    monkeypatch.setattr("fsbooks.infra.ai.gateway_http.requests.get", boom)
    gc = GatewayClient("http://fake", "", CFG)
    r = gc.health()
    assert r["ok"] is False
    assert "нет связи" in r["msg"]

# ═════════════════════ Problem 2 (v5.0): асинхронный режим ═════════════════════

ASYNC_CFG = {
    "indexer": {"timeout_sec": 30, "max_image_side": 100, "jpeg_quality": 88,
                "poll_interval": 0, "poll_fail_tolerance": 3},
    "ai": {"api_path": "/ocr", "health_path": "/health", "model": "a"},
}


@pytest.mark.char
def test_async_submit_and_poll_done(monkeypatch):
    """POST /ocr/async -> job_id; опросы running -> done с карточкой v2.1."""
    card = {"ok": True, "schema_version": "2.1", "data": {"transcription": "т"},
            "duration_s": 42.0}
    posts, gets = [], []

    def fake_post(url, *a, **kw):
        posts.append(url)
        if url.endswith("/ocr/async"):
            assert kw.get("json", {}).get("page_id") == "7"
            return _Resp(200, {"ok": True, "status": "queued", "job_id": 11})
        raise AssertionError("sync /ocr не должен зваться")

    def fake_get(url, *a, **kw):
        gets.append(url)
        if len(gets) == 1:
            return _Resp(200, {"ok": True, "status": "running", "job_id": 11})
        return _Resp(200, {"ok": True, "status": "done", "job_id": 11,
                           "card": card})

    monkeypatch.setattr("fsbooks.infra.ai.gateway_http.requests.post", fake_post)
    monkeypatch.setattr("fsbooks.infra.ai.gateway_http.requests.get", fake_get)
    gc = GatewayClient("http://fake", "", ASYNC_CFG)
    r = gc.ocr("b64", "prompt", page_id="7", book="B")
    assert r["ok"] is True
    assert r["card"] is card
    assert r["elapsed_s"] == 42.0
    assert posts == ["http://fake/ocr/async"]
    assert len(gets) == 2 and "/ocr/result/11" in gets[1]


@pytest.mark.char
def test_async_cache_hit_returns_card_immediately(monkeypatch):
    card = {"ok": True, "schema_version": "2.1", "data": {}}
    monkeypatch.setattr(
        "fsbooks.infra.ai.gateway_http.requests.post",
        lambda url, *a, **kw: _Resp(200, {"ok": True, "status": "done",
                                          "job_id": 3, "card": card,
                                          "cached": True}))
    gc = GatewayClient("http://fake", "", ASYNC_CFG)
    r = gc.ocr("b64", "prompt")
    assert r["card"] is card


@pytest.mark.char
def test_async_error_status_raises(monkeypatch):
    monkeypatch.setattr(
        "fsbooks.infra.ai.gateway_http.requests.post",
        lambda url, *a, **kw: _Resp(200, {"ok": True, "status": "queued",
                                          "job_id": 5}))
    monkeypatch.setattr(
        "fsbooks.infra.ai.gateway_http.requests.get",
        lambda url, *a, **kw: _Resp(200, {"ok": False, "status": "error",
                                          "job_id": 5,
                                          "error": "OOM на GPU"}))
    gc = GatewayClient("http://fake", "", ASYNC_CFG)
    with pytest.raises(RuntimeError, match="OOM"):
        gc.ocr("b64", "prompt")


@pytest.mark.char
def test_async_404_falls_back_to_sync(monkeypatch):
    """Старый шлюз (4.0.x, без /ocr/async): 404 -> прежний синхронный путь."""
    calls = []

    def fake_post(url, *a, **kw):
        calls.append(url)
        if url.endswith("/ocr/async"):
            return _Resp(404, {"detail": "Not Found"})
        return _Resp(200, {"ok": True,
                           "a": {"ok": True, "text": "sync_text",
                                 "elapsed_s": 1.0}})

    monkeypatch.setattr("fsbooks.infra.ai.gateway_http.requests.post", fake_post)
    gc = GatewayClient("http://fake", "", ASYNC_CFG)
    r = gc.ocr("b64", "prompt")
    assert r["text"] == "sync_text"
    assert calls == ["http://fake/ocr/async", "http://fake/ocr"]
    # решение закэшировано: второй вызов сразу sync, без попытки async
    r2 = gc.ocr("b64", "prompt")
    assert r2["text"] == "sync_text"
    assert calls == ["http://fake/ocr/async", "http://fake/ocr",
                     "http://fake/ocr"]


@pytest.mark.char
def test_async_poll_connection_failures_raise(monkeypatch):
    """Туннель умер: подряд неудачные ОПРОСЫ -> RuntimeError с подсказкой."""
    monkeypatch.setattr(
        "fsbooks.infra.ai.gateway_http.requests.post",
        lambda url, *a, **kw: _Resp(200, {"ok": True, "status": "queued",
                                          "job_id": 9}))
    def boom(url, *a, **kw):
        raise ConnectionError("no route to host")
    monkeypatch.setattr("fsbooks.infra.ai.gateway_http.requests.get", boom)
    gc = GatewayClient("http://fake", "", ASYNC_CFG)   # tolerance=3
    with pytest.raises(RuntimeError, match="туннель"):
        gc.ocr("b64", "prompt")


@pytest.mark.char
def test_async_timeout_deadline(monkeypatch):
    """Шлюз молчит running-ом дольше timeout_sec — честный RuntimeError."""
    monkeypatch.setattr(
        "fsbooks.infra.ai.gateway_http.requests.post",
        lambda url, *a, **kw: _Resp(200, {"ok": True, "status": "queued",
                                          "job_id": 1}))
    monkeypatch.setattr(
        "fsbooks.infra.ai.gateway_http.requests.get",
        lambda url, *a, **kw: _Resp(200, {"ok": True, "status": "running",
                                          "job_id": 1}))
    cfg = dict(ASYNC_CFG)
    cfg["indexer"] = dict(ASYNC_CFG["indexer"], timeout_sec=1,
                          poll_interval=0.2, poll_fail_tolerance=99)
    gc = GatewayClient("http://fake", "", cfg)
    with pytest.raises(RuntimeError, match="не уложился"):
        gc.ocr("b64", "prompt")


@pytest.mark.char
def test_async_disabled_by_config(monkeypatch):
    """indexer.use_async=False — клиент ходит только по sync-пути."""
    def fake_post(url, *a, **kw):
        assert not url.endswith("/async"), "async выключен конфигом"
        return _Resp(200, {"ok": True, "a": {"ok": True, "text": "x"}})
    monkeypatch.setattr("fsbooks.infra.ai.gateway_http.requests.post", fake_post)
    cfg = dict(ASYNC_CFG)
    cfg["indexer"] = dict(ASYNC_CFG["indexer"], use_async=False)
    gc = GatewayClient("http://fake", "", cfg)
    assert gc.ocr("b64", "prompt")["text"] == "x"