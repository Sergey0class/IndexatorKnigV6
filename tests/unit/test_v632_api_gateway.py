# -*- coding: utf-8 -*-
"""v6.3.2 (S-3): POST /api/index/gateway — живая смена URL туннеля.

Прогон 2026-11-17: два падения ядра Kaggle = два ручных перезапуска
бэкенда из-за смены адреса trycloudflare (8,9 и 26,9 мин простоя).
Эндпоинт пишет URL в config.yaml и, если индексация жива, — в её
клиент немедленно (job на паузе S-2 продолжится сам).
"""
from __future__ import annotations

import pytest
from fastapi import HTTPException

import app.config as cfgmod
import app.main as main


@pytest.fixture()
def _tmp_config(tmp_path, monkeypatch):
    cfg_file = tmp_path / "config.yaml"
    cfg_file.write_text("ai:\n  base_url: https://old.trycloudflare.com\n",
                        encoding="utf-8")
    monkeypatch.setattr(cfgmod, "CONFIG_PATH", cfg_file)
    return cfg_file


class _StubJob:
    def __init__(self, state="paused"):
        self.updated = None
        self.status = {"state": state}

    def is_alive(self):
        return True

    def update_gateway_url(self, url):
        self.updated = url


def test_gateway_url_updates_config_and_running_job(_tmp_config, monkeypatch):
    stub = _StubJob(state="paused")
    monkeypatch.setattr(main.JOBS, "index_job", stub)
    r = main.api_index_gateway(
        main.GatewayUrlIn(url="https://new-name.trycloudflare.com"))
    assert r["ok"] is True
    assert r["applied_to_running_job"] is True
    assert r["job_state"] == "paused"
    assert stub.updated == "https://new-name.trycloudflare.com"
    # URL записан в config.yaml
    assert "new-name.trycloudflare.com" in _tmp_config.read_text(
        encoding="utf-8")


def test_gateway_url_no_running_job(_tmp_config, monkeypatch):
    monkeypatch.setattr(main.JOBS, "index_job", None)
    r = main.api_index_gateway(
        main.GatewayUrlIn(url="https://fresh.trycloudflare.com"))
    assert r["ok"] is True
    assert r["applied_to_running_job"] is False
    assert "fresh.trycloudflare.com" in _tmp_config.read_text(
        encoding="utf-8")


def test_gateway_url_rejects_bad_input(_tmp_config):
    with pytest.raises(HTTPException) as ei:
        main.api_index_gateway(main.GatewayUrlIn(url="ftp://nope"))
    assert ei.value.status_code == 400
    with pytest.raises(HTTPException) as ei2:
        main.api_index_gateway(main.GatewayUrlIn(url="   "))
    assert ei2.value.status_code == 400
