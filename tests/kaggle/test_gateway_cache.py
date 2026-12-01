"""Интеграция: ShaCache + /ocr в gateway.app (без реального pipeline)."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient


def _sha_b64(b64: str) -> str:
    import base64
    return hashlib.sha256(base64.b64decode(b64)).hexdigest()


@pytest.fixture()
def gateway_mod(monkeypatch, tmp_path):
    """Изолированный gateway с tmp WORK/cache. Сбрасываем STATS/EXEC."""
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


def _fake_card(page_id: str = "0037-L") -> dict:
    return {
        "page_id": page_id, "book": "B", "ok": True,
        "schema_version": "3", "duration_s": 1.0,
        "data": {"transcription": "abc",
                  "meta": {"htr": {"n_lines": 1, "elapsed_s": 0.5},
                            "vlm": {"ok": True, "n_records": 1,
                                     "elapsed_s": 0.5}}},
    }


# ─────────────────────── первый /ocr пишет в кэш ─────────────────────────

@pytest.mark.char
def test_ocr_first_call_pipeline_runs(client, gateway_mod, monkeypatch):
    calls = {"n": 0}

    def fake_pipeline(item, mode=None, sub="", deadline=None):
        calls["n"] += 1
        return _fake_card(item.get("page_id", "1"))

    monkeypatch.setattr(gateway_mod, "pipeline", fake_pipeline)
    r = client.post("/ocr", json={"image_b64": "AAAA", "page_id": "0037-L"},
                     headers={"X-API-Key": "secret-token"})
    js = r.json()
    assert js["ok"] is True
    assert calls["n"] == 1
    # в кэше есть запись (K-BUG-2: ключ составной — sha × mode × doc_type × profile)
    key = gateway_mod._cache_key(_sha_b64("AAAA"),
                                 gateway_mod.PIPE.get("mode", "htr+vlm"), "", {})
    assert gateway_mod._CACHE.get(key) is not None


@pytest.mark.char
def test_ocr_second_call_cache_hit(client, gateway_mod, monkeypatch):
    calls = {"n": 0}

    def fake_pipeline(item, mode=None, sub="", deadline=None):
        calls["n"] += 1
        return _fake_card(item.get("page_id", "1"))

    monkeypatch.setattr(gateway_mod, "pipeline", fake_pipeline)
    # 1-й
    client.post("/ocr", json={"image_b64": "AAAA", "page_id": "0037-L"},
                 headers={"X-API-Key": "secret-token"})
    assert calls["n"] == 1
    # 2-й с теми же данными — cache hit
    r = client.post("/ocr", json={"image_b64": "AAAA", "page_id": "0037-L"},
                     headers={"X-API-Key": "secret-token"})
    js = r.json()
    assert js["ok"] is True
    assert js["card"]["page_id"] == "0037-L"
    assert calls["n"] == 1                       # pipeline больше не звался
    assert gateway_mod.STATS["cache_hits"] == 1


@pytest.mark.char
def test_ocr_force_bypasses_cache(client, gateway_mod, monkeypatch):
    calls = {"n": 0}

    def fake_pipeline(item, mode=None, sub="", deadline=None):
        calls["n"] += 1
        return _fake_card(item.get("page_id", "1"))

    monkeypatch.setattr(gateway_mod, "pipeline", fake_pipeline)
    client.post("/ocr", json={"image_b64": "AAAA", "page_id": "0037-L"},
                 headers={"X-API-Key": "secret-token"})
    # force=True — pipeline зовётся ещё раз
    client.post("/ocr", json={"image_b64": "AAAA", "page_id": "0037-L",
                                "force": True},
                 headers={"X-API-Key": "secret-token"})
    assert calls["n"] == 2
    assert gateway_mod.STATS["cache_hits"] == 0


# ───────────────────── card["image_sha256"] ──────────────────────────────

@pytest.mark.char
def test_ocr_card_has_image_sha256(client, gateway_mod, monkeypatch):
    monkeypatch.setattr(gateway_mod, "pipeline",
                         lambda item, **kw: _fake_card(item.get("page_id", "1")))
    r = client.post("/ocr", json={"image_b64": "AAAA", "page_id": "0037-L"},
                     headers={"X-API-Key": "secret-token"})
    js = r.json()
    sha = _sha_b64("AAAA")
    assert js["card"]["image_sha256"] == sha


# ─────────────────────────── /ocr/batch кэш ──────────────────────────────

@pytest.mark.char
def test_ocr_batch_uses_cache(client, gateway_mod, monkeypatch):
    calls = {"n": 0}

    def fake_pipeline(item, mode=None, sub="", deadline=None):
        calls["n"] += 1
        return _fake_card(item.get("page_id", "1"))

    monkeypatch.setattr(gateway_mod, "pipeline", fake_pipeline)
    body = {"items": [
        {"page_id": "1", "image_b64": "AAAA"},
        {"page_id": "2", "image_b64": "BBBB"},
    ]}
    client.post("/ocr/batch", json=body,
                 headers={"X-API-Key": "secret-token"})
    assert calls["n"] == 2
    # второй раз всё из кэша
    r = client.post("/ocr/batch", json=body,
                     headers={"X-API-Key": "secret-token"})
    assert r.json()["ok"] is True
    assert calls["n"] == 2
    assert gateway_mod.STATS["cache_hits"] == 2


@pytest.mark.char
def test_ocr_batch_force(client, gateway_mod, monkeypatch):
    calls = {"n": 0}

    def fake_pipeline(item, mode=None, sub="", deadline=None):
        calls["n"] += 1
        return _fake_card(item.get("page_id", "1"))

    monkeypatch.setattr(gateway_mod, "pipeline", fake_pipeline)
    body = {"items": [{"page_id": "1", "image_b64": "AAAA"}]}
    client.post("/ocr/batch", json=body,
                 headers={"X-API-Key": "secret-token"})
    body["force"] = True
    client.post("/ocr/batch", json=body,
                 headers={"X-API-Key": "secret-token"})
    assert calls["n"] == 2


# ───────────────────────── /cache/stats, /clear ─────────────────────────

@pytest.mark.char
def test_cache_stats_endpoint(client, gateway_mod):
    js = client.get("/cache/stats").json()
    assert "entries" in js
    assert "size_bytes" in js
    assert js["dir"].endswith("cache")


@pytest.mark.char
def test_cache_clear_endpoint_requires_auth(client):
    r = client.post("/cache/clear")
    assert r.status_code == 401


@pytest.mark.char
def test_cache_clear_endpoint(client, gateway_mod, monkeypatch):
    monkeypatch.setattr(gateway_mod, "pipeline",
                         lambda item, **kw: _fake_card(item.get("page_id", "1")))
    client.post("/ocr", json={"image_b64": "AAAA", "page_id": "1"},
                 headers={"X-API-Key": "secret-token"})
    assert gateway_mod._CACHE.stats()["entries"] == 1
    r = client.post("/cache/clear",
                     headers={"X-API-Key": "secret-token"})
    js = r.json()
    assert js["cleared"] == 1
    assert gateway_mod._CACHE.stats()["entries"] == 0


# ─────────────────── cache-hit перезаписывает файл, не jsonl ─────────────

@pytest.mark.char
def test_cache_hit_does_not_append_metrics(client, gateway_mod, monkeypatch):
    def fake_pipeline(item, mode=None, sub="", deadline=None):
        card = _fake_card(item.get("page_id", "1"))
        # эмулируем checkpoint (часть контракта pipeline): без этого
        # pages.jsonl/metrics.jsonl не создаются, и тест бессмысленен
        gateway_mod.checkpoint(card, sub=sub or "")
        return card
    monkeypatch.setattr(gateway_mod, "pipeline", fake_pipeline)
    body = {"image_b64": "AAAA", "page_id": "1", "sub": "test"}
    client.post("/ocr", json=body,
                 headers={"X-API-Key": "secret-token"})
    pages1 = (gateway_mod.OUT / "pages.jsonl").read_text(encoding="utf-8")
    metrics1 = (gateway_mod.OUT / "metrics.jsonl").read_text(encoding="utf-8")
    client.post("/ocr", json=body,
                 headers={"X-API-Key": "secret-token"})
    pages2 = (gateway_mod.OUT / "pages.jsonl").read_text(encoding="utf-8")
    metrics2 = (gateway_mod.OUT / "metrics.jsonl").read_text(encoding="utf-8")
    # При cache-hit jsonl НЕ дописывается
    assert pages1 == pages2
    assert metrics1 == metrics2


# ───────────────────── переживание рестарта (persistence) ────────────────

@pytest.mark.char
def test_cache_persists_between_instances(tmp_path):
    """Новый ShaCache в том же каталоге видит записи предыдущего."""
    from fsbooks_kaggle.gateway.cache import ShaCache
    c1 = ShaCache(tmp_path / "cache")
    sha = _sha_b64("AAAA")
    c1.put(sha, {"page_id": "1", "data": {}})
    c2 = ShaCache(tmp_path / "cache")
    assert c2.get(sha) == {"page_id": "1", "data": {}}

# ──────────────── v4: бамп версии ключа инвалидирует старый кэш ──────────

@pytest.mark.char
def test_cache_key_version_bumped(gateway_mod):
    """Пакет 4.0.0 сменил движок чтения (v3), 4.0.4 — структурировщика на T4
    (fp16-лестница) и запрет кэширования карточек с упавшим VLM (v5).

    K-BUG-2: ключ включает CACHE_KEY_VERSION; бамп гарантирует, что
    карточки старых конвейеров не будут выданы за новые на тех же
    картинках.
    """
    # v6.1.1 (аудит 2026-11-14): кэш-ключ v9 — фиксы HTR-01 (кропы
    # без ложного поворота на 90°) и BUG-01 (нумерация записей
    # плотных страниц) меняют содержимое карточек → пересборка
    assert gateway_mod.CACHE_KEY_VERSION == "v9"


@pytest.mark.char
def test_cache_key_changes_with_version(gateway_mod, monkeypatch):
    """Ключ с текущей версией ≠ ключа с соседней при прочих равных (старый
    кэш мимо)."""
    import hashlib
    import json as _json
    sha = _sha_b64("AAAA")
    args = ("htr+vlm", "исповедка", {"unit": "семья"})

    def _key_for(version: str) -> str:
        payload = _json.dumps([version, sha, *args],
                              ensure_ascii=False, sort_keys=True)
        return hashlib.sha256(payload.encode("utf-8")).hexdigest()

    cur = gateway_mod._cache_key(sha, *args)
    assert cur == _key_for(gateway_mod.CACHE_KEY_VERSION)
    assert cur != _key_for("v3")
    assert cur != _key_for("v2")