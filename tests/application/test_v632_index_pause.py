# -*- coding: utf-8 -*-
"""v6.3.2 (S-2/S-3): пауза вместо рубильника + авто-восстановление.

Сценарии реального прогона 2026-11-17 (2 смерти ядра Kaggle, потери
8,9 и 26,9 минут на ручные перезапуски):
  • серия ошибок связи → ПАУЗА (state=paused), НЕ error;
  • health-watcher видит живой шлюз → resume → индексация завершается
    done, страницы, упавшие от связи в паузе, дозапущены волной;
  • смена URL шлюза на лету (S-3) → watcher проверяет новый адрес;
  • пауза истекла → error (как в v6.3.1, но только после таймаута).
"""
from __future__ import annotations

import json
import threading
import time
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


class FlakyGateway:
    """Шлюз, умирающий на N вызовов, потом оживающий.

    health_seq: список ответов health() по порядку вызовов (True/False);
    если короче — повторяем последний. Все ocr до оживания — 530.
    """

    def __init__(self, fail_calls: int, health_seq: list[bool]):
        self.base_url = "https://old.trycloudflare.com"
        self.fail_calls = fail_calls
        self.calls = 0
        self.health_calls = 0
        self._health_seq = health_seq
        self.ocr_calls: list[str] = []

    def encode_image(self, path):
        return "fake_b64"

    def health(self):
        idx = min(self.health_calls, len(self._health_seq) - 1)
        self.health_calls += 1
        ok = self._health_seq[idx]
        return {"ok": ok, "msg": "fake" if ok else "нет связи"}

    def ocr(self, image_b64, prompt, doc_type="", mode="",
            profile=None, page_id="", book=""):
        self.ocr_calls.append(page_id)
        self.calls += 1
        # шлюз «ожил», если health хотя бы раз вернул ok
        if self.calls > self.fail_calls:
            return {"ok": True, "card": {"ok": True, "schema_version": "2.1",
                                         "data": {}, "duration_s": 5.0,
                                         "page_id": page_id}}
        raise RuntimeError("HTTP 530: origin unreachable")


class PauseAwareGateway:
    """Сценарный шлюз для теста requeue (concurrency=2):
      • fast_fail      — сразу 530 (толкает streak рубильника);
      • wait_pause_fail — ЖДЁТ паузы (долгий poll, как реальный клиент
        с толерантностью), потом 530 — падает УЖЕ в паузе → requeue;
      • ok             — карточка ok, НО только после того, как health
        хоть раз вернул ok (до этого — 530).
    """

    def __init__(self, page_modes: dict[str, str], health_seq: list[bool]):
        self.base_url = "https://old.trycloudflare.com"
        self.page_modes = page_modes
        self._health_seq = health_seq
        self.health_calls = 0
        self.recovered = False
        self.pause_is_set = lambda: False   # подменяется после создания job

    def encode_image(self, path):
        return "fake_b64"

    def health(self):
        idx = min(self.health_calls, len(self._health_seq) - 1)
        self.health_calls += 1
        ok = self._health_seq[idx]
        if ok:
            self.recovered = True
        return {"ok": ok, "msg": "fake" if ok else "нет связи"}

    def ocr(self, image_b64, prompt, doc_type="", mode="",
            profile=None, page_id="", book=""):
        mode_ = self.page_modes.get(page_id, "ok")
        if mode_ == "fast_fail":
            raise RuntimeError("HTTP 530: origin unreachable")
        if mode_ == "wait_pause_fail" and not self.recovered:
            # до восстановления шлюза: долгий poll, падение в паузе;
            # после восстановления (волна дозапуска) — обычный ok
            deadline = time.time() + 20
            while time.time() < deadline and not self.pause_is_set():
                time.sleep(0.02)
            raise RuntimeError("HTTP 530: origin unreachable")
        if not self.recovered:
            raise RuntimeError("HTTP 530: origin unreachable")
        return {"ok": True, "card": {"ok": True, "schema_version": "2.1",
                                     "data": {}, "duration_s": 5.0,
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


def _make_job(tmp_path, client, n_pages=4, **cfg_over):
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
                       "bad_json_retries": 0, "fail_streak_stop": 2,
                       "health_poll_s": 0.05, "pause_timeout_s": 30},
           "ai": {"model": "both", "mode": "htr+vlm"}, "prompts": {},
           "profiles": {}}
    cfg["indexer"].update(cfg_over)
    job = IndexJob(db, [{"id": 1, "folder": "Kazan1908",
                         "doc_type": "метрика"}],
                   client, cfg, mode="force", ranges="",
                   stop_event=threading.Event(), ai_mode="htr+vlm")
    return job, db


def test_pause_then_resume_completes(tmp_path):
    """Смерть ядра Kaggle → пауза → шлюз ожил (health ok) → resume →
    state=done. Страница, упавшая от связи УЖЕ В ПАУЗЕ (долгий poll
    через умирающий туннель), дозапускается волной: page_requeued,
    ok=False для неё НЕ пишется, после resume — ok."""
    client = PauseAwareGateway(
        page_modes={"0000-L": "fast_fail", "0001-L": "wait_pause_fail",
                    "0002-L": "fast_fail", "0003-L": "ok"},
        health_seq=[False, False, True])
    job, db = _make_job(tmp_path, client, n_pages=4, concurrency=2)
    client.pause_is_set = job._pause_evt.is_set
    job.start()
    job.join(timeout=60)
    assert not job.is_alive(), "IndexJob завис"
    st = job.status
    assert st["state"] == "done", st
    # v6.3.3 (FIX-B1): 0000/0002 (fast_fail) мигают и в волнах дозапуска —
    # их карточки ошибок пишутся только на 3-й попытке; 0001 (упала в
    # паузе) и 0003 — ok после resume. Итог прежний: 2 ok / 2 ошибки,
    # но путь другой: страницы не теряются при краткой смерти туннеля.
    assert st["ok"] == 2, st
    assert st["errors"] == 2, st
    ok_pages = {pid for bid, pid, c in db.upserted if c.get("ok")}
    assert ok_pages == {"0001-L", "0003-L"}
    # ok=False карточки — только для исчерпавших попытки (волна 3)
    err_pages = {pid for bid, pid, c in db.upserted if not c.get("ok")}
    assert err_pages == {"0000-L", "0002-L"}
    ev = _events(tmp_path)
    kinds = [e["event"] for e in ev]
    assert "pause" in kinds and "resume" in kinds
    # v6.3.3 (FIX-B1): requeue теперь и ВНЕ паузы: 0000/0002/0001 в
    # волне 1 + 0000/0002 в волне 2 (после resume) = 5 отложений
    requeued = [e for e in ev if e["event"] == "page_requeued"]
    assert {e["page_id"] for e in requeued} == {"0000-L", "0001-L",
                                                "0002-L"}
    assert len(requeued) == 5, [e["page_id"] for e in requeued]
    waves = [e for e in ev if e["event"] == "wave"]
    assert len(waves) == 2, [(w["wave"], w["n"]) for w in waves]
    fin = [e for e in ev if e["event"] == "finish"][0]
    assert fin["state"] == "done"
    assert fin["requeued_done"] == 5


def test_pause_state_visible_while_waiting(tmp_path):
    """Во время паузы state=paused (UI показывает «пауза — ждём шлюз»)."""
    client = FlakyGateway(fail_calls=2, health_seq=[False] * 200)
    job, db = _make_job(tmp_path, client, n_pages=3)
    job.start()
    try:
        deadline = time.time() + 10
        saw_paused = False
        while time.time() < deadline:
            if job.status["state"] == "paused":
                saw_paused = True
                break
            time.sleep(0.02)
        assert saw_paused, "state=paused должен быть виден во время паузы"
        assert "ПАУЗА" in "\n".join(job.status["log"])
    finally:
        job.stop.set()
        job.join(timeout=10)
    assert job.status["state"] == "stopped"


def test_gateway_url_live_update(tmp_path):
    """S-3: смена URL на лету — watcher просыпается и проверяет новый
    адрес немедленно (прогон 2026-11-17: перезапуск ядра = новый URL)."""
    client = FlakyGateway(fail_calls=2, health_seq=[False] * 200)
    job, db = _make_job(tmp_path, client, n_pages=3)
    job.start()
    try:
        deadline = time.time() + 10
        while time.time() < deadline and job.status["state"] != "paused":
            time.sleep(0.02)
        assert job.status["state"] == "paused"
        # пользователь вставил новый URL туннеля
        job.update_gateway_url("https://new-name.trycloudflare.com")
        assert client.base_url == "https://new-name.trycloudflare.com"
        # теперь шлюз «оживает»: health вернёт ok после смены URL
        client._health_seq = [True]
        client.health_calls = 0
        deadline = time.time() + 10
        while time.time() < deadline and job.status["state"] == "paused":
            time.sleep(0.02)
        assert job.status["state"] == "running", "resume после смены URL"
    finally:
        job.stop.set()
        job.join(timeout=10)


def test_pause_expiry_stops_with_error(tmp_path):
    """Пауза истекла (шлюз не ожил) → state=error, недостающие страницы
    не обработаны (mode=new подберёт при следующем старте)."""
    client = FlakyGateway(fail_calls=99, health_seq=[False] * 500)
    job, db = _make_job(tmp_path, client, n_pages=3,
                        pause_timeout_s=0.4, health_poll_s=0.05)
    job.start()
    job.join(timeout=30)
    assert not job.is_alive()
    st = job.status
    assert st["state"] == "error"
    assert st["ok"] == 0
    ev = _events(tmp_path)
    kinds = [e["event"] for e in ev]
    assert "pause_expired" in kinds
    assert [e for e in ev if e["event"] == "finish"][0]["state"] == "error"


def test_manual_stop_during_pause_is_stopped(tmp_path):
    """Ручной «Стоп» во время паузы — это stopped, не error."""
    client = FlakyGateway(fail_calls=99, health_seq=[False] * 500)
    job, db = _make_job(tmp_path, client, n_pages=3,
                        pause_timeout_s=60, health_poll_s=0.05)
    job.start()
    try:
        deadline = time.time() + 10
        while time.time() < deadline and job.status["state"] != "paused":
            time.sleep(0.02)
        assert job.status["state"] == "paused"
    finally:
        job.stop.set()
        job.join(timeout=10)
    assert job.status["state"] == "stopped"
