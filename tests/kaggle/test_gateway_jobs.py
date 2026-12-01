"""Интеграция: /ocr, /ocr/batch -> JobsDB -> /jobs /requeue."""
from __future__ import annotations

import json
from pathlib import Path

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
    # Сброс всех глобалов перед созданием
    old_jobs = getattr(gw, "_JOBS", None)
    if old_jobs is not None:
        try: old_jobs.close()
        except Exception: pass
    monkeypatch.setattr(gw, "EXEC", None)
    monkeypatch.setattr(gw, "_CACHE", None)
    monkeypatch.setattr(gw, "_JOBS", None)
    monkeypatch.setattr(gw, "_INITIALIZED", False)
    gw.STATS.clear()
    gw.STATS.update({"done": 0, "errors": 0, "in_flight": 0,
                      "last": "", "cache_hits": 0})
    gw.reset_vlm_cache()
    gw.init_env()
    yield gw
    if gw.EXEC is not None:
        gw.EXEC.shutdown(wait=False)
    if gw._JOBS is not None:
        try: gw._JOBS.close()
        except Exception: pass


@pytest.fixture()
def client(gateway_mod):
    return TestClient(gateway_mod.app)


def _fake_card(page_id: str = "0037-L") -> dict:
    return {"page_id": page_id, "book": "B", "ok": True,
            "schema_version": "3", "duration_s": 1.0,
            "data": {"transcription": "abc",
                      "meta": {"htr": {"n_lines": 1}, "vlm": {"ok": True,
                                                                "n_records": 1}}}}


# ───────────────────── /ocr создаёт done-job ─────────────────────────────

@pytest.mark.char
def test_ocr_creates_done_job(client, gateway_mod, monkeypatch):
    monkeypatch.setattr(gateway_mod, "pipeline",
                         lambda item, **kw: _fake_card(item.get("page_id", "1")))
    r = client.post("/ocr", json={"image_b64": "AAAA", "page_id": "0037-L"},
                     headers={"X-API-Key": "secret-token"})
    assert r.json()["ok"] is True
    jobs = gateway_mod._JOBS.list()
    assert len(jobs) == 1
    assert jobs[0]["status"] == "done"
    assert jobs[0]["page_id"] == "0037-L"
    assert jobs[0]["card"] is not None


@pytest.mark.char
def test_ocr_pipeline_error_creates_error_job(client, gateway_mod, monkeypatch):
    def boom(item, **kw):
        raise RuntimeError("OOM")
    monkeypatch.setattr(gateway_mod, "pipeline", boom)
    r = client.post("/ocr", json={"image_b64": "AAAA", "page_id": "1"},
                     headers={"X-API-Key": "secret-token"})
    assert r.json()["ok"] is False
    jobs = gateway_mod._JOBS.list(status="error")
    assert len(jobs) == 1
    assert "OOM" in jobs[0]["error"]


@pytest.mark.char
def test_ocr_cache_hit_creates_done_job(client, gateway_mod, monkeypatch):
    calls = {"n": 0}
    def fake_pipeline(item, **kw):
        calls["n"] += 1
        return _fake_card(item.get("page_id", "1"))
    monkeypatch.setattr(gateway_mod, "pipeline", fake_pipeline)
    body = {"image_b64": "AAAA", "page_id": "1"}
    client.post("/ocr", json=body, headers={"X-API-Key": "secret-token"})
    client.post("/ocr", json=body, headers={"X-API-Key": "secret-token"})
    jobs = gateway_mod._JOBS.list(status="done")
    assert len(jobs) == 2                    # обе записи done
    assert calls["n"] == 1                    # pipeline звался 1 раз


# ───────────────────── /ocr/batch создаёт N jobs ────────────────────────

@pytest.mark.char
def test_ocr_batch_creates_jobs(client, gateway_mod, monkeypatch):
    monkeypatch.setattr(gateway_mod, "pipeline",
                         lambda item, **kw: _fake_card(item.get("page_id", "1")))
    body = {"items": [
        {"page_id": "1", "image_b64": "AAAA"},
        {"page_id": "2", "image_b64": "BBBB"},
    ]}
    r = client.post("/ocr/batch", json=body,
                     headers={"X-API-Key": "secret-token"})
    assert r.json()["ok"] is True
    jobs = gateway_mod._JOBS.list()
    assert len(jobs) == 2
    assert {j["page_id"] for j in jobs} == {"1", "2"}


# ──────────────────────────────── /jobs ─────────────────────────────────

@pytest.mark.char
def test_get_jobs_no_auth(client, gateway_mod, monkeypatch):
    """GET /jobs — без ключа (read-only, для UI)."""
    monkeypatch.setattr(gateway_mod, "pipeline",
                         lambda item, **kw: _fake_card(item.get("page_id", "1")))
    client.post("/ocr", json={"image_b64": "AAAA", "page_id": "1"},
                 headers={"X-API-Key": "secret-token"})
    r = client.get("/jobs")
    assert r.status_code == 200
    js = r.json()
    assert len(js["jobs"]) == 1
    assert js["stats"]["total"] == 1


@pytest.mark.char
def test_get_jobs_status_filter(client, gateway_mod, monkeypatch):
    monkeypatch.setattr(gateway_mod, "pipeline",
                         lambda item, **kw: _fake_card(item.get("page_id", "1")))
    client.post("/ocr", json={"image_b64": "AAAA", "page_id": "1"},
                 headers={"X-API-Key": "secret-token"})
    r = client.get("/jobs?status=done")
    assert len(r.json()["jobs"]) == 1
    r2 = client.get("/jobs?status=error")
    assert len(r2.json()["jobs"]) == 0


# ─────────────────────────────── requeue ────────────────────────────────

@pytest.mark.char
def test_requeue_requires_auth(client):
    r = client.post("/jobs/requeue", json={"all_errors": True})
    assert r.status_code == 401


@pytest.mark.char
def test_requeue_by_id(client, gateway_mod, monkeypatch):
    def boom(item, **kw):
        raise RuntimeError("x")
    monkeypatch.setattr(gateway_mod, "pipeline", boom)
    client.post("/ocr", json={"image_b64": "AAAA", "page_id": "1"},
                 headers={"X-API-Key": "secret-token"})
    jid = gateway_mod._JOBS.list()[0]["id"]
    r = client.post("/jobs/requeue", json={"id": jid},
                     headers={"X-API-Key": "secret-token"})
    assert r.json()["requeued"] == 1
    assert gateway_mod._JOBS.get(jid)["status"] == "queued"


@pytest.mark.char
def test_requeue_all_errors(client, gateway_mod, monkeypatch):
    def boom(item, **kw):
        raise RuntimeError("x")
    monkeypatch.setattr(gateway_mod, "pipeline", boom)
    for pid in ("1", "2"):
        client.post("/ocr", json={"image_b64": "AAAA", "page_id": pid},
                     headers={"X-API-Key": "secret-token"})
    r = client.post("/jobs/requeue", json={"all_errors": True},
                     headers={"X-API-Key": "secret-token"})
    assert r.json()["requeued"] == 2


# ────────────────────── /health содержит jobs ──────────────────────────

@pytest.mark.char
def test_health_includes_jobs(client, gateway_mod, monkeypatch):
    monkeypatch.setattr(gateway_mod.requests, "get",
                         lambda *a, **kw: type("R", (), {
                             "json": lambda self: {"ok": False}})())
    js = client.get("/health").json()
    assert "jobs" in js
    assert "by_status" in js["jobs"]