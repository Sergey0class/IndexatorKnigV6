"""Characterization: fsbooks_kaggle.gateway.app (FastAPI /ocr /health).

TestClient без реальных reader/vlm. init_env с tmp WORK и минимальным CFG.
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient


@pytest.fixture()
def gateway_mod(monkeypatch, tmp_path):
    """init_env с WORK=tmp_path; изоляция STATS / VLM cache / EXEC."""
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


# ─────────────────────────────── /health ─────────────────────────────────

@pytest.mark.char
def test_health_no_reader(client, gateway_mod, monkeypatch):
    """reader недоступен, vlm недоступен -> оба False."""
    def boom(*a, **kw):
        raise ConnectionError("no route")
    monkeypatch.setattr(gateway_mod.requests, "get", boom)
    js = client.get("/health").json()
    assert js["ok"] is False
    assert js["backends"] == {"htr": False, "vlm": False}
    from fsbooks_kaggle import VERSION
    assert js["version"] == VERSION
    assert "async" in js["features"]
    # timeout_s = 5+5+120
    assert js["timeout_s"] == 130


@pytest.mark.char
def test_health_with_reader_and_vlm(client, gateway_mod, monkeypatch):
    def fake_get(url, **kw):
        class R:
            def json(self):
                if "/health" in url:
                    return {"ok": True, "ready": True, "model": "Qwen"}
                return {}
        return R()
    monkeypatch.setattr(gateway_mod.requests, "get", fake_get)
    js = client.get("/health").json()
    assert js["ok"] is True
    assert js["backends"] == {"htr": True, "vlm": True}


# ─────────────────────────────── /ocr ────────────────────────────────────

@pytest.mark.char
def test_ocr_requires_auth(client):
    r = client.post("/ocr", json={"image_b64": "x"})
    assert r.status_code == 401


@pytest.mark.char
def test_ocr_ok_via_fake_pipeline(client, gateway_mod, monkeypatch):
    fake_card = {"page_id": "0037-L", "ok": True,
                  "data": {"transcription": "abc", "meta": {}},
                  "duration_s": 5.0}
    monkeypatch.setattr(gateway_mod, "pipeline",
                         lambda item, mode=None, sub="", deadline=None:
                         fake_card)
    r = client.post("/ocr", json={"image_b64": "x", "page_id": "0037-L"},
                     headers={"X-API-Key": "secret-token"})
    js = r.json()
    assert js["ok"] is True
    assert js["card"]["page_id"] == "0037-L"
    assert js["a"]["text"] == "abc"


@pytest.mark.char
def test_ocr_error_when_pipeline_raises(client, gateway_mod, monkeypatch):
    def boom(item, **kw):
        raise RuntimeError("fake OOM")
    monkeypatch.setattr(gateway_mod, "pipeline", boom)
    r = client.post("/ocr", json={"image_b64": "x"},
                     headers={"X-API-Key": "secret-token"})
    js = r.json()
    assert js["ok"] is False
    assert "OOM" in js["error"]


# ─────────────────────────────── /ocr/batch ──────────────────────────────

@pytest.mark.char
def test_batch_empty_items(client):
    r = client.post("/ocr/batch", json={"items": []},
                     headers={"X-API-Key": "secret-token"})
    assert r.status_code == 400


@pytest.mark.char
def test_batch_ok_two_items(client, gateway_mod, monkeypatch):
    def fake_pipeline(item, mode=None, sub="", deadline=None):
        return {"page_id": item.get("page_id"), "ok": True,
                 "data": {"transcription": item.get("page_id"),
                          "meta": {}}, "duration_s": 1.0}

    monkeypatch.setattr(gateway_mod, "pipeline", fake_pipeline)
    r = client.post("/ocr/batch",
                     json={"items": [{"page_id": "1", "image_b64": "x"},
                                      {"page_id": "2", "image_b64": "y"}]},
                     headers={"X-API-Key": "secret-token"})
    js = r.json()
    assert js["ok"] is True
    assert {c["page_id"] for c in js["cards"]} == {"1", "2"}


# ────────────────────────────── pipeline ─────────────────────────────────

def _ok_reader():
    class R:
        def json(self):
            return {"ok": True, "lines": [{"n": 1, "text": "a",
                                             "flag": False}],
                     "meta": {"n_lines": 1, "seg_source": "east",
                               "reader_a": "A"},
                     "page": {"quality": {}}}
    return R()


@pytest.mark.char
def test_pipeline_htr_only(gateway_mod, monkeypatch, tmp_path):
    """mode="htr": VLM не зовётся вообще."""
    called = {"post": [], "get": []}

    def fake_post(url, **kw):
        called["post"].append(url)
        return _ok_reader()

    def fake_get(url, **kw):
        called["get"].append(url)
        raise ConnectionError("should not reach VLM")

    monkeypatch.setattr(gateway_mod.requests, "post", fake_post)
    monkeypatch.setattr(gateway_mod.requests, "get", fake_get)
    item = {"image_b64": "x", "page_id": "1", "book": "B",
             "doc_type": "исповедка"}
    card = gateway_mod.pipeline(item, mode="htr")
    assert card["ok"] is True
    assert card["schema_version"] == "3"
    assert card["data"]["meta"]["vlm"]["ok"] is False
    assert all("/read" in u for u in called["post"])
    assert all("/structure" not in u for u in called["post"])


@pytest.mark.char
def test_pipeline_vlm_skipped_on_deadline(gateway_mod, monkeypatch):
    """deadline < now-5 -> VLM не зовётся, struct.ok=False с пометкой."""
    calls = []

    def fake_post(url, **kw):
        calls.append(url)
        return _ok_reader()

    monkeypatch.setattr(gateway_mod.requests, "post", fake_post)
    item = {"image_b64": "x", "page_id": "1", "book": "B",
             "doc_type": "исповедка"}
    # deadline в прошлом: time.time() > deadline - 5 гарантированно
    past = gateway_mod.time.time() - 100
    card = gateway_mod.pipeline(item, mode="htr+vlm", deadline=past)
    assert card["ok"] is True
    assert all("/structure" not in u for u in calls)
    vlm_meta = card["data"]["meta"]["vlm"]
    assert vlm_meta["ok"] is False


# ─────────────────────────────── /metrics ───────────────────────────────

@pytest.mark.char
def test_metrics_empty(client, gateway_mod):
    js = client.get("/metrics").json()
    assert js["rows"] == []
    assert js["totals"]["pages"] == 0


# ─────────────────────────────── checkpoint ──────────────────────────────

@pytest.mark.char
def test_checkpoint_writes_json_and_jsonl(gateway_mod, tmp_path):
    card = {
        "page_id": "0037-L", "book": "B", "ok": True, "ts": "2026-11-05T12:00:00",
        "duration_s": 5.0, "schema_version": "3",
        "data": {"transcription": "", "meta": {
            "htr": {"n_lines": 1, "elapsed_s": 2.0},
            "vlm": {"ok": True, "n_records": 1, "elapsed_s": 3.0},
        }},
    }
    gateway_mod.checkpoint(card, sub="htr")
    out_dir = gateway_mod.OUT / "htr"
    assert (out_dir / "0037-L.json").exists()
    pages = gateway_mod.OUT / "pages.jsonl"
    metrics = gateway_mod.OUT / "metrics.jsonl"
    assert pages.exists()
    assert metrics.exists()
    line = json.loads(pages.read_text(encoding="utf-8").strip())
    assert line["page_id"] == "0037-L"
    assert line["sub"] == "htr"
    mline = json.loads(metrics.read_text(encoding="utf-8").strip())
    assert mline["htr_s"] == 2.0
    assert mline["vlm_s"] == 3.0