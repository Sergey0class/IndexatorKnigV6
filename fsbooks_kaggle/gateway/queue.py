# -*- coding: utf-8 -*-
"""Durable audit-trail заданий: SQLite `/kaggle/working/queue.db`.

Каждый вызов /ocr или /ocr/batch создаёт запись `jobs`:
  queued → running → done | error

На старте сервера `running` (умерли вместе с прошлой сессией) → `error`
с пометкой — чтобы `GET /jobs` показывал правду, а не висящие `running`.

Auto-requeue через фоновый worker — 4c2 в бэклоге; здесь только
ручной `POST /jobs/requeue` (id или all_errors).

Все операции потокобезопасны (RLock). Ошибки не поднимаются наружу —
queue не должен ломать пайплайн.
"""
from __future__ import annotations

import json
import logging
import sqlite3
import threading
from pathlib import Path

log = logging.getLogger("fsbooks_kaggle.queue")

_SCHEMA = """
CREATE TABLE IF NOT EXISTS jobs(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  sha256 TEXT,
  page_id TEXT,
  book TEXT,
  doc_type TEXT,
  mode TEXT,
  sub TEXT,
  status TEXT NOT NULL DEFAULT 'queued',
  attempts INTEGER NOT NULL DEFAULT 0,
  card_json TEXT,
  error TEXT,
  ts TEXT NOT NULL,
  started_at TEXT,
  finished_at TEXT
);
CREATE INDEX IF NOT EXISTS idx_jobs_status ON jobs(status, id);
CREATE INDEX IF NOT EXISTS idx_jobs_sha ON jobs(sha256);
"""

_STATUSES = ("queued", "running", "done", "error")


class JobsDB:
    def __init__(self, path: Path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(str(self.path), check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        with self._lock:
            self._conn.executescript(_SCHEMA)
            self._conn.commit()

    def close(self) -> None:
        with self._lock:
            try:
                self._conn.close()
            except Exception:                           # pragma: no cover
                pass

    # ───────────────────────────── public ──────────────────────────────
    def push(self, *, sha256: str = "", page_id: str = "", book: str = "",
             doc_type: str = "", mode: str = "", sub: str = "") -> int:
        with self._lock:
            cur = self._conn.execute(
                "INSERT INTO jobs(sha256,page_id,book,doc_type,mode,sub,"
                "status,attempts,ts) VALUES(?,?,?,?,?,?, 'queued', 0, "
                "datetime('now'))",
                (sha256 or "", page_id or "", book or "", doc_type or "",
                 mode or "", sub or ""))
            self._conn.commit()
            return int(cur.lastrowid)

    def mark_running(self, job_id: int) -> None:
        with self._lock:
            self._conn.execute(
                "UPDATE jobs SET status='running', attempts=attempts+1,"
                " started_at=datetime('now') WHERE id=? AND status='queued'",
                (int(job_id),))
            self._conn.commit()

    def mark_done(self, job_id: int, card: dict) -> None:
        with self._lock:
            self._conn.execute(
                "UPDATE jobs SET status='done', card_json=?, error=NULL,"
                " finished_at=datetime('now') WHERE id=?",
                (json.dumps(card, ensure_ascii=False), int(job_id)))
            self._conn.commit()

    def mark_error(self, job_id: int, error: str) -> None:
        with self._lock:
            self._conn.execute(
                "UPDATE jobs SET status='error', error=?,"
                " finished_at=datetime('now') WHERE id=?",
                ((error or "")[:300], int(job_id)))
            self._conn.commit()

    def get(self, job_id: int) -> dict | None:
        with self._lock:
            r = self._conn.execute(
                "SELECT * FROM jobs WHERE id=?", (int(job_id),)).fetchone()
        return _row_to_dict(r) if r else None

    def list(self, *, status: str | None = None,
             limit: int = 200) -> list[dict]:
        with self._lock:
            if status:
                rows = self._conn.execute(
                    "SELECT * FROM jobs WHERE status=? ORDER BY id DESC"
                    " LIMIT ?", (status, int(limit))).fetchall()
            else:
                rows = self._conn.execute(
                    "SELECT * FROM jobs ORDER BY id DESC LIMIT ?",
                    (int(limit),)).fetchall()
        return [_row_to_dict(r) for r in rows]

    def stats(self) -> dict:
        with self._lock:
            by: dict[str, int] = {s: 0 for s in _STATUSES}
            for r in self._conn.execute(
                    "SELECT status, COUNT(*) c FROM jobs GROUP BY status"):
                if r["status"] in by:
                    by[r["status"]] = int(r["c"])
            total = sum(by.values())
        return {"total": total, "by_status": by}

    def requeue(self, job_id: int) -> bool:
        """error → queued (attempts сохранён, ++ будет на mark_running)."""
        with self._lock:
            cur = self._conn.execute(
                "UPDATE jobs SET status='queued', error=NULL,"
                " started_at=NULL, finished_at=NULL"
                " WHERE id=? AND status IN ('error','running')",
                (int(job_id),))
            self._conn.commit()
            return cur.rowcount > 0

    def requeue_all_errors(self) -> int:
        with self._lock:
            cur = self._conn.execute(
                "UPDATE jobs SET status='queued', error=NULL,"
                " started_at=NULL, finished_at=NULL"
                " WHERE status IN ('error','running')")
            self._conn.commit()
            return int(cur.rowcount or 0)

    def recover_running(self) -> int:
        """На старте сервера: running -> error (умерли с прошлой сессией)."""
        with self._lock:
            cur = self._conn.execute(
                "UPDATE jobs SET status='error',"
                " error=COALESCE(error,'crashed (session ended)'),"
                " finished_at=COALESCE(finished_at, datetime('now'))"
                " WHERE status='running'")
            self._conn.commit()
            n = int(cur.rowcount or 0)
            if n:
                log.warning("recover_running: %d jobs -> error", n)
            return n

    def clear(self) -> int:
        with self._lock:
            cur = self._conn.execute("DELETE FROM jobs")
            self._conn.commit()
            return int(cur.rowcount or 0)


def _row_to_dict(r: sqlite3.Row) -> dict:
    d = dict(r)
    if d.get("card_json"):
        try:
            d["card"] = json.loads(d["card_json"])
        except Exception:
            d["card"] = None
    else:
        d["card"] = None
    d.pop("card_json", None)
    return d