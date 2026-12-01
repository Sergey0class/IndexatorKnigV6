# -*- coding: utf-8 -*-
"""v6.3.1 (K-TEL-005, Г-1): телеметрия приёмочного стенда (ячейка 5b).

Эмуляции по этапу 4:
  • PASS-сценарий: живой /health с эталонной конфигурацией + 2 карточки
    ok → события session/check/page×2/verdict(PASS);
  • FAIL-сценарий: карточка ok=False → C.<pid>.ok падает, verdict(FAIL)
    с списком упавших чеков;
  • телеметрия не роняет стенд: каталог недоступен → no-op, отчёт пишется.
"""
from __future__ import annotations

import json

import pytest

from fsbooks_kaggle.deploy import acceptance
from fsbooks_kaggle.services import telemetry


@pytest.fixture(autouse=True)
def _isolate(tmp_path, monkeypatch):
    monkeypatch.setenv("TELEMETRY_DIR", str(tmp_path))
    monkeypatch.delenv("TELEMETRY_MAX_BYTES", raising=False)
    telemetry.reset_for_tests()
    yield
    telemetry.reset_for_tests()


HEALTH_OK = {
    "version": "6.3.3",
    "backends": {"vlm": True, "htr": True},
    "vlm_details": {"model": "Qwen3-VL-4B-Instruct", "max_len": 32768},
    "vlm_effective": {"out_style": "refs", "max_tokens": 2048,
                      "batch_wait_s": 12, "kv_budget": 14128,
                      "kv_source": "engine",
                      # v6.3.3 (FIX-A): антицикловые рычаги в effective
                      "page_deadline_s": 780,
                      "extended_retry_per_page": 1,
                      "loop_temperature": 0.2},
    "vlm_dispatch": {"cycles": 0, "batched": 0, "pages": 0},
    "pair_gate": {"paired": 0},
    "vlm_admission": {"admit_ok": 0, "admit_reject": 0},
}


def _health_after(pages=2, batched=1):
    h = json.loads(json.dumps(HEALTH_OK))
    h["vlm_dispatch"] = {"cycles": pages, "batched": batched,
                         "pages": pages}
    h["pair_gate"] = {"paired": pages}
    h["vlm_admission"] = {"admit_ok": pages, "admit_reject": 0}
    return h


def _card_ok(page_id: str) -> dict:
    return {
        "ok": True, "schema_version": "2.1", "duration_s": 21.0,
        "page_id": page_id,
        "data": {
            "raw_lines": [{"line_n": i, "text": f"строка {i}"}
                          for i in range(1, 6)],
            "records": [
                {"source_lines": [1], "persons": []},
                {"source_lines": [2], "persons": []},
            ],
            "meta": {"vlm": {"ok": True, "wait_s": 4.0, "cyc_s": 20.0,
                             "gen_s": 0.1, "elapsed_s": 24.5}},
            "review": {"vlm_notes": []},
        },
    }


class _Resp:
    def __init__(self, status_code=200, json_data=None):
        self.status_code = status_code
        self._json = json_data
        self.text = ""
        self.headers = {"content-type": "application/json"}

    def json(self):
        return self._json

    def raise_for_status(self):
        if self.status_code >= 400:
            raise RuntimeError(f"HTTP {self.status_code}")


class _Router:
    """Скриптованный requests: GET /health и POST /ocr по счётчику."""

    def __init__(self, health_seq, ocr_seq):
        self.health_seq = list(health_seq)
        self.ocr_seq = list(ocr_seq)
        self._h = 0
        self._o = 0

    def get(self, url, **kw):
        val = self.health_seq[min(self._h, len(self.health_seq) - 1)]
        self._h += 1
        if isinstance(val, Exception):
            raise val
        return val

    def post(self, url, **kw):
        val = self.ocr_seq[min(self._o, len(self.ocr_seq) - 1)]
        self._o += 1
        return val


def _patch_http(monkeypatch, router):
    monkeypatch.setattr(acceptance.requests, "get", router.get)
    monkeypatch.setattr(acceptance.requests, "post", router.post)


def _images(tmp_path, n=2):
    imgs = []
    for i in range(n):
        p = tmp_path / f"00{i}0-L.jpg"
        p.write_bytes(b"\xff\xd8fakejpeg")
        imgs.append((p.stem, str(p)))
    return imgs


def _events(tmp_path):
    p = tmp_path / "acceptance_telemetry.jsonl"
    if not p.exists():
        return []
    return [json.loads(x) for x in
            p.read_text(encoding="utf-8").strip().splitlines() if x]


def _kinds(tmp_path):
    return [e["event"] for e in _events(tmp_path)]


# ───────────────────── PASS-сценарий ──────────────────────────────────

def test_pass_run_full_trace(tmp_path, monkeypatch):
    router = _Router(
        health_seq=[_Resp(200, HEALTH_OK),          # A: до прогона
                    _Resp(200, _health_after(2))],  # E: после
        ocr_seq=[_Resp(200, {"ok": True, "card": _card_ok("0000-L")}),
                 _Resp(200, {"ok": True, "card": _card_ok("0001-L")})],
    )
    _patch_http(monkeypatch, router)
    rep = acceptance.run_acceptance(
        _images(tmp_path), "метрика", "Kazan 1908",
        report_path=str(tmp_path / "rep.json"))
    assert rep["verdict"] == "PASS", [c for c in rep["checks"] if not c["ok"]]

    kinds = _kinds(tmp_path)
    assert kinds[0] == "session"
    assert kinds[-1] == "verdict"
    assert kinds.count("check") == len(rep["checks"])
    assert kinds.count("page") == 2

    sess = _events(tmp_path)[0]
    # v6.3.2 (репак 18.11): метка приёмки поднята вместе с релизом
    assert sess["acceptance"] == "6.3.3"
    assert sess["n_pages"] == 2
    assert sess["health"]["out_style"] == "refs"
    assert sess["health"]["max_tokens"] == 2048
    assert sess["health"]["kv_budget"] == 14128

    pages = [e for e in _events(tmp_path) if e["event"] == "page"]
    assert all(p["ok"] is True for p in pages)
    assert all(p["wall_s"] >= 0 for p in pages)
    assert all(p["records"] == 2 for p in pages)
    assert all(p["cyc_s"] == 20.0 for p in pages)

    verdict = _events(tmp_path)[-1]
    assert verdict["verdict"] == "PASS"
    assert verdict["failed"] == []
    assert verdict["n_checks"] == len(rep["checks"])
    assert verdict["pages"] == 2


# ───────────────────── FAIL-сценарий ──────────────────────────────────

def test_fail_run_verdict_events(tmp_path, monkeypatch):
    bad = _card_ok("0000-L")
    bad["ok"] = False
    bad["error"] = "VLM не ответил"
    router = _Router(
        health_seq=[_Resp(200, HEALTH_OK), _Resp(200, _health_after(2, 0))],
        ocr_seq=[_Resp(200, {"ok": True, "card": bad}),
                 _Resp(200, {"ok": True, "card": _card_ok("0001-L")})],
    )
    _patch_http(monkeypatch, router)
    rep = acceptance.run_acceptance(
        _images(tmp_path), "метрика", "Kazan 1908",
        report_path=str(tmp_path / "rep.json"))
    assert rep["verdict"] == "FAIL"
    verdict = _events(tmp_path)[-1]
    assert verdict["verdict"] == "FAIL"
    assert any(c.startswith("C.") for c in verdict["failed"])
    # упавшая страница видна в телеметрии с ошибкой
    pages = [e for e in _events(tmp_path) if e["event"] == "page"]
    assert any(p["ok"] is False and "VLM" in (p.get("error") or "")
               for p in pages)


# ───────────────────── шлюз недоступен ────────────────────────────────

def test_gateway_down_still_logs_checks(tmp_path, monkeypatch):
    router = _Router(
        health_seq=[RuntimeError("нет связи")],
        ocr_seq=[])
    _patch_http(monkeypatch, router)
    rep = acceptance.run_acceptance(
        _images(tmp_path), "метрика", "Kazan 1908",
        report_path=str(tmp_path / "rep.json"))
    assert rep["verdict"] == "FAIL"
    ev = _events(tmp_path)
    kinds = [e["event"] for e in ev]
    assert "check" in kinds
    assert kinds[-1] == "verdict"
    assert ev[-1]["verdict"] == "FAIL"
    assert "A.gateway" in ev[-1]["failed"]


# ───────────────────── no-op: каталог недоступен ──────────────────────

def test_noop_telemetry_does_not_break_acceptance(tmp_path, monkeypatch):
    monkeypatch.setenv("TELEMETRY_DIR", "/proc/not/writable")
    telemetry.reset_for_tests()
    router = _Router(
        health_seq=[_Resp(200, HEALTH_OK), _Resp(200, _health_after(2))],
        ocr_seq=[_Resp(200, {"ok": True, "card": _card_ok("0000-L")}),
                 _Resp(200, {"ok": True, "card": _card_ok("0001-L")})],
    )
    _patch_http(monkeypatch, router)
    rep = acceptance.run_acceptance(
        _images(tmp_path), "метрика", "Kazan 1908",
        report_path=str(tmp_path / "rep.json"))
    assert rep["verdict"] == "PASS"          # стенд не заметил отсутствия
    assert _events(tmp_path) == []           # (старый каталог пуст)
