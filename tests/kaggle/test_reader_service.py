"""Characterization: fsbooks_kaggle.services.reader (FastAPI /read).

TestClient без torch/manuscript — патчим do_read/load_models/STATE.
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient


@pytest.fixture()
def reader_mod(monkeypatch):
    """Свежий импорт с чистым STATE и без тяжёлых зависимостей."""
    from fsbooks_kaggle.services import reader
    monkeypatch.setattr(reader, "READER_A", None)
    monkeypatch.setattr(reader, "READER_B", None)
    reader.STATE.ready = False
    reader.STATE.error = ""
    reader.STATE.reader_b = False
    reader.STATE.t_load_s = 0.0
    reader.STATE.vram_gb = 0.0
    reader.DEV = "cpu"
    return reader


@pytest.fixture()
def client(reader_mod):
    return TestClient(reader_mod.app)


# ─────────────────────────────── /health ─────────────────────────────────

@pytest.mark.char
def test_health_before_load(client, reader_mod):
    r = client.get("/health")
    assert r.status_code == 200
    js = r.json()
    assert js["ok"] is False
    assert js["ready"] is False
    assert js["device"] == "cpu"


@pytest.mark.char
def test_health_after_fake_load(client, reader_mod):
    reader_mod.STATE.ready = True
    reader_mod.STATE.reader_b = True
    r = client.get("/health")
    js = r.json()
    assert js["ok"] is True
    assert js["ready"] is True
    assert js["reader_b"] is True


# ─────────────────────────────── /read ───────────────────────────────────

@pytest.mark.char
def test_read_not_ready(client):
    r = client.post("/read", json={"image_b64": "x"})
    js = r.json()
    assert js["ok"] is False
    assert "ещё загружается" in js["error"]


@pytest.mark.char
def test_read_ok_via_fake_do_read(client, reader_mod, monkeypatch):
    reader_mod.STATE.ready = True
    fake = {
        "ok": True,
        "page": {"width": 100, "height": 50, "quality": {}},
        "lines": [{"n": 1, "text": "abc", "conf": 0.9,
                    "bbox": [0, 0, 100, 20], "flag": False,
                    "flag_reasons": []}],
        "meta": {"reader_a": "A", "n_lines": 1, "elapsed_s": 0.1},
    }
    monkeypatch.setattr(reader_mod, "do_read", lambda b64, p: fake)
    r = client.post("/read", json={"image_b64": "x", "params": {}})
    js = r.json()
    assert js["ok"] is True
    assert js["lines"][0]["text"] == "abc"
    assert js["meta"]["n_lines"] == 1


@pytest.mark.char
def test_read_catches_exception(client, reader_mod, monkeypatch):
    reader_mod.STATE.ready = True

    def boom(b64, p):
        raise RuntimeError("fake OOM")

    monkeypatch.setattr(reader_mod, "do_read", boom)
    r = client.post("/read", json={"image_b64": "x", "params": {}})
    js = r.json()
    assert js["ok"] is False
    assert "OOM" in js["error"]


# ───────────────────────────── load_models ───────────────────────────────

@pytest.mark.char
def test_load_models_fake(reader_mod, monkeypatch, tmp_path):
    """init_env + load_models с фейковым ReaderA: STATE.ready=True."""
    monkeypatch.setenv("FSBOOKS_KAGGLE_WORK", str(tmp_path))
    monkeypatch.setattr(reader_mod, "init_env", lambda: {})
    monkeypatch.setattr(reader_mod, "DEV", "cpu")

    class FakeA:
        def __init__(self, *a, **kw):
            pass

        def transcribe(self, _img):
            return "abc", 0.9

    monkeypatch.setattr(reader_mod, "ReaderA", FakeA)
    monkeypatch.setattr(reader_mod, "ReaderB", None)
    reader_mod.load_models()
    assert reader_mod.STATE.ready is True
    assert reader_mod.READER_A is not None
    assert reader_mod.STATE.reader_b is False


# ─────────────────────────────── smoke ───────────────────────────────────

@pytest.mark.char
def test_smoke_writes_json(reader_mod, monkeypatch, tmp_path):
    """smoke() с фейковыми load_models + do_read пишет smoke_reader.json."""
    monkeypatch.setenv("SMOKE_OUT", str(tmp_path))
    monkeypatch.setenv("FSBOOKS_KAGGLE_WORK", str(tmp_path))

    def fake_load():
        reader_mod.STATE.ready = True
        reader_mod.STATE.t_load_s = 0.1

    def fake_do_read(b64, p):
        return {
            "ok": True,
            "page": {"width": 1, "height": 1, "quality": {}},
            "lines": [{"n": 1, "text": "x", "conf": 0.8,
                        "bbox": [0, 0, 1, 1], "flag": False,
                        "flag_reasons": []}],
            "meta": {"n_lines": 1, "seg_source": "east"},
        }

    monkeypatch.setattr(reader_mod, "load_models", fake_load)
    monkeypatch.setattr(reader_mod, "do_read", fake_do_read)
    reader_mod.smoke()
    p = tmp_path / "smoke_reader.json"
    assert p.exists()
    out = json.loads(p.read_text(encoding="utf-8"))
    assert out["ok"] is True
    assert out["n_lines"] == 1
    assert out["seg_source"] == "east"