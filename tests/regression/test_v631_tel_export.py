# -*- coding: utf-8 -*-
"""v6.3.1 (K-TEL-009, Г-5): экспорт локальной телеметрии из приложения.

  • on_startup активирует телеметрию (event app_start с версией бэкенда);
  • /api/state отдаёт backend_version;
  • /api/telemetry/export собирает zip с jsonl-каналами и логами.
"""
from __future__ import annotations

import io
import json
import zipfile

import pytest


@pytest.fixture()
def app_client(tmp_path, monkeypatch):
    import app.config as cfgmod

    monkeypatch.setattr(cfgmod, "CONFIG_PATH", tmp_path / "config.yaml")
    monkeypatch.setattr(cfgmod, "SECRETS_PATH", tmp_path / "secrets.yaml")
    monkeypatch.setenv("FS_BOOKS_DATA", str(tmp_path / "data"))
    from fsbooks.infra import telemetry
    telemetry.reset_for_tests()
    monkeypatch.delenv("TELEMETRY_DIR", raising=False)
    import app.main as main_mod
    monkeypatch.setattr(main_mod, "DB", None)
    from fastapi.testclient import TestClient
    with TestClient(main_mod.app) as tc:
        yield tc, main_mod, tmp_path
    telemetry.reset_for_tests()


def test_state_has_backend_version(app_client):
    tc, main_mod, _ = app_client
    r = tc.get("/api/state")
    assert r.status_code == 200
    assert r.json()["backend_version"] == "6.3.3"
    assert main_mod.BACKEND_VERSION == "6.3.3"


def test_startup_writes_app_start(app_client):
    tc, main_mod, tmp_path = app_client
    p = tmp_path / "data" / "logs" / "telemetry" / "indexer_telemetry.jsonl"
    assert p.exists(), "on_startup не активировал телеметрию"
    rec = json.loads(p.read_text(encoding="utf-8").strip().splitlines()[0])
    assert rec["event"] == "app_start"
    assert rec["backend_version"] == "6.3.3"


def test_export_endpoint_zip(app_client):
    tc, main_mod, tmp_path = app_client
    # до экспорта: пара событий в разных каналах
    from fsbooks.infra import telemetry
    telemetry.get_writer("search_telemetry").log(
        "search", q="иванов", rows=1, hits=2, elapsed_ms=0.5)
    telemetry.get_writer("client_telemetry").log(
        "submit", page_id="0001-L", mode="async")
    r = tc.get("/api/telemetry/export")
    assert r.status_code == 200
    body = r.json()
    assert body["ok"] is True
    assert body["files"] >= 2
    zp = tmp_path / "data" / "logs" / "telemetry_local.zip"
    assert zp.exists()
    with zipfile.ZipFile(io.BytesIO(zp.read_bytes())) as z:
        names = set(z.namelist())
    assert "telemetry/search_telemetry.jsonl" in names
    assert "telemetry/client_telemetry.jsonl" in names
    assert "telemetry/indexer_telemetry.jsonl" in names  # app_start
