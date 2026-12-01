"""Problem 2 (v5.0): асинхронный режим шлюза — /ocr/async + /ocr/result.

Боевой лог 2026-11-10: длинный синхронный POST /ocr (30–260 с) рвётся
Cloudflare (524), эфемерный туннель умирает (530). Асинхронный контракт:
POST /ocr/async отвечает мгновенно job_id, работа идёт в EXEC, результат —
короткими опросами GET /ocr/result/{id}.
"""
from __future__ import annotations

import json
import time

import pytest
from fastapi.testclient import TestClient


@pytest.fixture()
def gateway_mod(monkeypatch, tmp_path):
    from fsbooks_kaggle.gateway import app as gw
    work = tmp_path / "work"
    work.mkdir()
    (work / "cfg.json").write_text(json.dumps({
        "ports": {"gateway": 8000, "vlm": 9001, "reader": 9002},
        "pipeline": {"mode": "htr+vlm", "workers": 1,
                     "timeout_read_s": 5, "timeout_vlm_s": 5},
        "reader": {"conf_min": 0.6, "disag_max": 0.3},
        "out_dir": str(work / "out"),
    }), encoding="utf-8")
    (work / "api_token.txt").write_text("secret-token\n", encoding="utf-8")
    monkeypatch.setenv("GATEWAY_WORK", str(work))
    monkeypatch.setenv("GATEWAY_PROFILES", "{}")
    monkeypatch.setattr(gw, "EXEC", None)
    monkeypatch.setattr(gw, "_CACHE", None)
    monkeypatch.setattr(gw, "_INITIALIZED", False)
    gw.STATS.clear()
    gw.STATS.update({"done": 0, "errors": 0, "in_flight": 0,
                     "last": "", "cache_hits": 0})
    gw.reset_vlm_cache()
    gw.init_env()
    yield gw
    if gw.EXEC is not None:
        gw.EXEC.shutdown(wait=False)


@pytest.fixture()
def client(gateway_mod):
    return TestClient(gateway_mod.app)


HDR = {"X-API-Key": "secret-token"}


def _fake_card(page_id: str) -> dict:
    return {"page_id": page_id, "ok": True, "schema_version": "3",
            "duration_s": 5.0,
            "data": {"transcription": "текст " + page_id, "meta": {}}}


def _wait_done(client, job_id: int, timeout_s: float = 5.0) -> dict:
    """Опрос результата, как это делает бекенд (короткие запросы)."""
    deadline = time.time() + timeout_s
    while time.time() < deadline:
        r = client.get(f"/ocr/result/{job_id}", headers=HDR)
        assert r.status_code == 200
        js = r.json()
        if js.get("status") in ("done", "error"):
            return js
        time.sleep(0.05)
    pytest.fail("задание не завершилось за " + str(timeout_s) + " с")


# ─────────────────────────────── auth ────────────────────────────────────

@pytest.mark.char
def test_async_requires_auth(client):
    r = client.post("/ocr/async", json={"image_b64": "x"})
    assert r.status_code == 401
    r = client.get("/ocr/result/1")
    assert r.status_code == 401


@pytest.mark.char
def test_async_empty_b64(client):
    r = client.post("/ocr/async", json={"image_b64": ""},
                    headers=HDR)
    assert r.status_code == 400


@pytest.mark.char
def test_result_unknown_job_404(client):
    r = client.get("/ocr/result/999999", headers=HDR)
    assert r.status_code == 404


# ─────────────────────────── happy path ─────────────────────────────────

@pytest.mark.char
def test_async_submit_returns_job_id_and_result_done(client, gateway_mod,
                                                     monkeypatch):
    monkeypatch.setattr(
        gateway_mod, "pipeline",
        lambda item, mode=None, sub="", deadline=None:
            _fake_card(item.get("page_id", "?")))
    t0 = time.time()
    r = client.post("/ocr/async",
                    json={"image_b64": "x", "page_id": "0037-L",
                          "book": "B", "mode": "htr"},
                    headers=HDR)
    submit_s = time.time() - t0
    js = r.json()
    # сабмит мгновенный — в этом весь смысл (Cloudflare не ждёт GPU)
    assert submit_s < 2.0
    assert js["ok"] is True
    assert js["status"] == "queued"
    job_id = js["job_id"]
    assert isinstance(job_id, int)
    res = _wait_done(client, job_id)
    assert res["status"] == "done"
    assert res["card"]["page_id"] == "0037-L"
    assert res["card"]["data"]["transcription"] == "текст 0037-L"
    assert res["a"]["ok"] is True


@pytest.mark.char
def test_async_error_pipeline_marks_error(client, gateway_mod, monkeypatch):
    def boom(item, **kw):
        raise RuntimeError("GPU OOM")
    monkeypatch.setattr(gateway_mod, "pipeline", boom)
    js = client.post("/ocr/async",
                     json={"image_b64": "x", "page_id": "2"},
                     headers=HDR).json()
    res = _wait_done(client, js["job_id"])
    assert res["status"] == "error"
    assert "OOM" in res["error"]


@pytest.mark.char
def test_async_cache_hit_answers_immediately(client, gateway_mod):
    """Второй /ocr/async с той же картинкой — кэш-хит, done без очереди."""
    import base64
    import hashlib
    from fsbooks_kaggle.gateway.app import _cache_key
    raw = b"hello"
    b64 = base64.b64encode(raw).decode()
    sha = hashlib.sha256(raw).hexdigest()
    card = _fake_card("0037-L")
    key = _cache_key(sha, "htr", "", {})
    gateway_mod._CACHE.put(key, card)
    js = client.post("/ocr/async",
                     json={"image_b64": b64, "page_id": "0037-L",
                           "mode": "htr"},
                     headers=HDR).json()
    assert js["status"] == "done"
    assert js["cached"] is True
    assert js["card"]["data"]["transcription"] == "текст 0037-L"
    assert gateway_mod.STATS["cache_hits"] == 1


@pytest.mark.char
def test_async_jobs_persist_in_queue_db(client, gateway_mod, monkeypatch):
    """Асинхронные задания видны в /jobs (audit-trail 4c работает и тут)."""
    monkeypatch.setattr(
        gateway_mod, "pipeline",
        lambda item, mode=None, sub="", deadline=None: _fake_card("5"))
    js = client.post("/ocr/async", json={"image_b64": "x", "page_id": "5"},
                     headers=HDR).json()
    _wait_done(client, js["job_id"])
    jobs = client.get("/jobs?limit=10").json()["jobs"]
    assert any(j["id"] == js["job_id"] and j["status"] == "done"
               for j in jobs)


@pytest.mark.char
def test_health_advertises_async(client, gateway_mod, monkeypatch):
    def boom(*a, **kw):
        raise ConnectionError("no route")
    monkeypatch.setattr(gateway_mod.requests, "get", boom)
    js = client.get("/health").json()
    assert "async" in js["features"]
    assert js["version"] == gateway_mod.VERSION