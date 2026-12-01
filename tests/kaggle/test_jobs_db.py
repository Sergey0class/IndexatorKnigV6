"""Юнит-тесты JobsDB (SQLite, без FastAPI)."""
from __future__ import annotations

from pathlib import Path

import pytest

from fsbooks_kaggle.gateway.queue import JobsDB


@pytest.fixture()
def db(tmp_path: Path):
    j = JobsDB(tmp_path / "queue.db")
    yield j
    j.close()


def _push(db, **kw):
    defaults = dict(sha256="a" * 64, page_id="1", book="B",
                    doc_type="исповедка", mode="htr+vlm", sub="")
    defaults.update(kw)
    return db.push(**defaults)


@pytest.mark.char
def test_push_creates_queued(db):
    jid = _push(db)
    r = db.get(jid)
    assert r["status"] == "queued"
    assert r["attempts"] == 0
    assert r["card"] is None


@pytest.mark.char
def test_mark_running_increments_attempts(db):
    jid = _push(db)
    db.mark_running(jid)
    r = db.get(jid)
    assert r["status"] == "running"
    assert r["attempts"] == 1
    assert r["started_at"] is not None


@pytest.mark.char
def test_mark_done_sets_card(db):
    jid = _push(db)
    db.mark_running(jid)
    card = {"page_id": "1", "data": {"transcription": "x"}}
    db.mark_done(jid, card)
    r = db.get(jid)
    assert r["status"] == "done"
    assert r["card"] == card
    assert r["finished_at"] is not None


@pytest.mark.char
def test_mark_error_sets_error(db):
    jid = _push(db)
    db.mark_running(jid)
    db.mark_error(jid, "OOM")
    r = db.get(jid)
    assert r["status"] == "error"
    assert r["error"] == "OOM"


@pytest.mark.char
def test_list_filters_by_status(db):
    j1 = _push(db, page_id="1")
    j2 = _push(db, page_id="2")
    j3 = _push(db, page_id="3")
    db.mark_running(j1); db.mark_done(j1, {})
    db.mark_running(j2); db.mark_error(j2, "x")
    # j3 остаётся queued
    assert {r["page_id"] for r in db.list(status="done")} == {"1"}
    assert {r["page_id"] for r in db.list(status="error")} == {"2"}
    assert {r["page_id"] for r in db.list(status="queued")} == {"3"}
    assert len(db.list()) == 3


@pytest.mark.char
def test_stats_counts(db):
    for i in range(3):
        _push(db, page_id=str(i))
    j = _push(db)
    db.mark_running(j); db.mark_done(j, {})
    s = db.stats()
    assert s["total"] == 4
    assert s["by_status"]["queued"] == 3
    assert s["by_status"]["done"] == 1


@pytest.mark.char
def test_requeue_error_to_queued(db):
    j = _push(db)
    db.mark_running(j); db.mark_error(j, "boom")
    assert db.requeue(j) is True
    r = db.get(j)
    assert r["status"] == "queued"
    assert r["error"] is None


@pytest.mark.char
def test_requeue_done_returns_false(db):
    j = _push(db)
    db.mark_running(j); db.mark_done(j, {})
    assert db.requeue(j) is False


@pytest.mark.char
def test_requeue_all_errors(db):
    for i in range(3):
        j = _push(db, page_id=str(i))
        db.mark_running(j)
        db.mark_error(j, "e")
    assert db.requeue_all_errors() == 3
    assert all(r["status"] == "queued" for r in db.list())


@pytest.mark.char
def test_recover_running_to_error(db):
    j1 = _push(db, page_id="1"); db.mark_running(j1)
    j2 = _push(db, page_id="2"); db.mark_running(j2); db.mark_done(j2, {})
    n = db.recover_running()
    assert n == 1
    assert db.get(j1)["status"] == "error"
    assert db.get(j2)["status"] == "done"       # done не тронут


@pytest.mark.char
def test_clear(db):
    for _ in range(3):
        _push(db)
    assert db.clear() == 3
    assert db.stats()["total"] == 0


@pytest.mark.char
def test_persistence_reopen(tmp_path):
    path = tmp_path / "queue.db"
    j1 = JobsDB(path)
    jid = j1.push(page_id="1")
    j1.mark_running(jid)
    j1.mark_done(jid, {"x": 1})
    j1.close()
    j2 = JobsDB(path)
    try:
        r = j2.get(jid)
        assert r["status"] == "done"
        assert r["card"] == {"x": 1}
    finally:
        j2.close()