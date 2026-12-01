# -*- coding: utf-8 -*-
"""v6.3.1 (K-TEL-006, Г-2): телеметрия IndexJob — прогон 123 листов.

Эмуляции проблем по этапу 4 процесса:
  • «штатный прогон» — 3 страницы ok → session/page(ok)×3/finish(done);
  • «туннель умер» (повторение инцидента 2026-11-16: Error Starting
    Kernel → HTTP 530 серией) — все ocr падают ошибкой СВЯЗИ →
    рубильник: breaker + finish(state=error); page(ok=False, error);
  • «картинка не читается» — page(ok=False, error=картинка…);
  • no-op без init: прогон не пишет НИ ОДНОГО события и не падает.
"""
from __future__ import annotations

import json
import threading
from pathlib import Path

import pytest
from PIL import Image

from app.indexer import IndexJob
from fsbooks.infra import telemetry


@pytest.fixture(autouse=True)
def _isolate(tmp_path, monkeypatch):
    monkeypatch.delenv("TELEMETRY_DIR", raising=False)
    monkeypatch.delenv("TELEMETRY_MAX_BYTES", raising=False)
    telemetry.reset_for_tests()
    telemetry.init(tmp_path / "tel")
    yield
    telemetry.reset_for_tests()


def _events(tmp_path, channel="indexer_telemetry") -> list[dict]:
    p = tmp_path / "tel" / f"{channel}.jsonl"
    if not p.exists():
        return []
    return [json.loads(x) for x in
            p.read_text(encoding="utf-8").strip().splitlines() if x]


class FakeGateway:
    def __init__(self, behaviour="ok"):
        self.behaviour = behaviour
        self.base_url = "https://xxx.trycloudflare.com"
        self.calls = 0

    def encode_image(self, path):
        if self.behaviour == "encode_fail":
            raise RuntimeError("битый файл")
        return "fake_b64"

    def ocr(self, image_b64, prompt, doc_type="", mode="",
            profile=None, page_id="", book=""):
        self.calls += 1
        if self.behaviour == "tunnel_dead":
            raise RuntimeError("HTTP 530: origin unreachable")
        return {"ok": True, "card": {"ok": True, "schema_version": "2.1",
                                     "data": {}, "duration_s": 25.0,
                                     "page_id": page_id}}


class FakeDB:
    def __init__(self, books_dir: Path, pages: list[dict]):
        self.books_dir = books_dir
        self._pages = pages
        self.upserted: list[tuple[int, str, dict]] = []

    def book_pages(self, book_id):
        return list(self._pages)

    def upsert_card(self, book_id, page_id, card):
        self.upserted.append((book_id, page_id, card))

    def book_id_by_folder(self, folder):
        return 1


def _make_job(tmp_path, client, n_pages=3, **cfg_over):
    bd = tmp_path / "books" / "Kazan1908"
    (bd / "pages").mkdir(parents=True, exist_ok=True)
    (bd / "index").mkdir(exist_ok=True)
    pages = []
    for i in range(n_pages):
        pid = f"{i:04d}-L"
        Image.new("RGB", (40, 60), (90, 90, 90)).save(
            bd / "pages" / f"{pid}.jpg", "JPEG")
        pages.append({"page_id": pid, "file": f"pages/{pid}.jpg"})
    db = FakeDB(bd, pages)
    cfg = {"indexer": {"concurrency": 1, "retries": 0,
                       "bad_json_retries": 0, "fail_streak_stop": 2},
           "ai": {"model": "both", "mode": "htr+vlm"}, "prompts": {},
           "profiles": {}}
    cfg["indexer"].update(cfg_over)
    job = IndexJob(db, [{"id": 1, "folder": "Kazan1908",
                         "doc_type": "метрика"}],
                   client, cfg, mode="force", ranges="",
                   stop_event=threading.Event(), ai_mode="htr+vlm")
    return job, db


def _run(job):
    job.start()
    job.join(timeout=30)
    assert not job.is_alive(), "IndexJob завис"
    return job.status


# ───────────────────── штатный прогон ─────────────────────────────────

def test_happy_run_events(tmp_path):
    job, db = _make_job(tmp_path, FakeGateway("ok"))
    st = _run(job)
    assert st["state"] == "done"
    ev = _events(tmp_path)
    kinds = [e["event"] for e in ev]
    assert kinds[0] == "session"
    assert kinds.count("page") == 3
    assert kinds[-1] == "finish"
    sess = ev[0]
    assert sess["mode"] == "force"
    assert sess["n_tasks"] == 3
    assert sess["concurrency"] == 1
    assert sess["gateway_host"] == "xxx.trycloudflare.com"
    assert sess["books"] == ["Kazan1908"]
    pages = [e for e in ev if e["event"] == "page"]
    assert all(p["ok"] is True for p in pages)
    assert {p["page_id"] for p in pages} == {"0000-L", "0001-L", "0002-L"}
    assert all(p["dur_s"] >= 0 for p in pages)
    assert all(p.get("dur_vlm_s") == 25.0 for p in pages)
    fin = ev[-1]
    assert fin["state"] == "done"
    assert fin["ok"] == 3 and fin["errors"] == 0
    assert fin["wall_s"] >= 0


# ───────────────────── эмуляция: туннель умер ─────────────────────────

def test_tunnel_death_breaker_events(tmp_path):
    """Инцидент 2026-11-16: серия 530 → рубильник → ПАУЗА (S-2, v6.3.2).

    Шлюз так и не ожил (у FakeGateway нет health → всегда не-ok),
    пауза истекает → state=error (продолжение — «только новые»).
    v6.3.3 (FIX-B1): связные ошибки больше не пишутся карточками —
    страницы уходят в page_requeued (ошибка в событии), финиш
    заканчивается с errors=0: недоделанное подберёт «только новые».
    В телеметрии должны остаться: page_requeued(err≈HTTP 530),
    breaker(streak), pause, pause_expired, finish(state=error).
    """
    job, db = _make_job(tmp_path, FakeGateway("tunnel_dead"), n_pages=4,
                        pause_timeout_s=0.5, health_poll_s=0.05)
    st = _run(job)
    assert st["state"] == "error"
    ev = _events(tmp_path)
    rq = [e for e in ev if e["event"] == "page_requeued"]
    assert rq and all("530" in (e.get("err") or "") for e in rq), rq
    brk = [e for e in ev if e["event"] == "breaker"]
    assert len(brk) == 1
    assert brk[0]["streak"] == 2
    assert "туннель" in brk[0]["msg"]
    # v6.3.2 (S-2): пауза и её истечение — вместо мгновенного error
    kinds = [e["event"] for e in ev]
    assert "pause" in kinds
    assert "pause_expired" in kinds
    fin = [e for e in ev if e["event"] == "finish"]
    assert fin and fin[0]["state"] == "error"
    # v6.3.3 (FIX-B1): карточек ошибок нет — все страницы отложены
    assert fin[0]["errors"] == 0, fin


# ───────────────────── эмуляция: битая картинка ───────────────────────

def test_encode_fail_page_event(tmp_path):
    job, db = _make_job(tmp_path, FakeGateway("encode_fail"), n_pages=1)
    st = _run(job)
    assert st["errors"] == 1
    ev = _events(tmp_path)
    pages = [e for e in ev if e["event"] == "page"]
    assert len(pages) == 1
    assert pages[0]["ok"] is False
    assert "картинка не читается" in pages[0]["error"]


# ───────────────────── no-op без init ─────────────────────────────────

def test_noop_without_init(tmp_path, monkeypatch):
    monkeypatch.delenv("TELEMETRY_DIR", raising=False)
    telemetry.reset_for_tests()           # БЕЗ init → no-op
    job, db = _make_job(tmp_path, FakeGateway("ok"), n_pages=2)
    st = _run(job)
    assert st["state"] == "done"
    assert _events(tmp_path) == []        # ни одного события — и не упало
