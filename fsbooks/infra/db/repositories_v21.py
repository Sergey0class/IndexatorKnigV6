# -*- coding: utf-8 -*-
"""SQLite-реализации v2.1 репозиториев.

Семантика 1:1 с app/db.py (Phase 2e сможет заменить Database на эти репо):
  LineRepo         ≈ INSERT INTO lines + fts_lines + _clear_page_v21 (lines/fts)
  RecordRepo       ≈ INSERT INTO records
  Person2Repo      ≈ INSERT INTO persons2
  FtsRepo          ≈ fts_search (FTS5 + LIKE)
"""
from __future__ import annotations

import json
import logging
import re
from typing import Any

from fsbooks.domain.card import Person2, RawLine, Record
from fsbooks.domain.normalization import norm
from fsbooks.ports.connection import Connection

log = logging.getLogger("fsbooks.infra.db.repositories_v21")


def _f2(v):
    """round(x, 4) или None — 1:1 с app/db.py::_f2."""
    if v is None or isinstance(v, bool):
        return None
    try:
        return round(float(v), 4)
    except (TypeError, ValueError):
        return None


# ───────────────────────────── LineRepo ────────────────────────────────

class SQLiteLineRepo:
    def __init__(self, conn: Connection):
        self.conn = conn

    def bulk_insert(self, book_id: int, page_id: str,
                    lines: list[RawLine]) -> int:
        n = 0
        for ln in lines:
            text = ln.text or ""
            text_n = norm(text)
            bb = ln.bbox_norm or ln.bbox or []
            bbox_json = json.dumps(bb, ensure_ascii=False) if bb else None
            reasons_json = json.dumps(ln.flag_reasons or [], ensure_ascii=False)
            cur = self.conn.execute(
                "INSERT INTO lines(book_id,page_id,line_n,text,text_n,"
                "conf,conf_b,disagreement,bbox,flag,flag_reasons)"
                " VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                (int(book_id), str(page_id), int(ln.n), text, text_n,
                 _f2(ln.conf), _f2(ln.conf_b), _f2(ln.disagreement), bbox_json,
                 1 if ln.flag else 0, reasons_json))
            if text.strip():
                self.conn.execute(
                    "INSERT INTO fts_lines(rowid, text_n) VALUES(?,?)",
                    (cur.lastrowid, text_n))
            n += 1
        return n

    def delete_by_page(self, book_id: int, page_id: str) -> None:
        # FS-BUG-003: FTS first — rowid=lines.id, пока lines живы
        self.conn.execute(
            "DELETE FROM fts_lines WHERE rowid IN"
            " (SELECT id FROM lines WHERE book_id=? AND page_id=?)",
            (int(book_id), str(page_id)))
        self.conn.execute(
            "DELETE FROM lines WHERE book_id=? AND page_id=?",
            (int(book_id), str(page_id)))

    def delete_by_book(self, book_id: int) -> None:
        self.conn.execute(
            "DELETE FROM fts_lines WHERE rowid IN"
            " (SELECT id FROM lines WHERE book_id=?)", (int(book_id),))
        self.conn.execute("DELETE FROM lines WHERE book_id=?", (int(book_id),))

    def list_by_page(self, book_id: int, page_id: str) -> list[dict]:
        rows = self.conn.query(
            "SELECT line_n, text, conf, conf_b, disagreement, bbox, flag,"
            " flag_reasons FROM lines WHERE book_id=? AND page_id=?"
            " ORDER BY line_n",
            (int(book_id), str(page_id)))
        for r in rows:
            try:
                r["bbox"] = json.loads(r["bbox"] or "null")
            except Exception:
                r["bbox"] = None
            try:
                r["flag_reasons"] = json.loads(r["flag_reasons"] or "[]")
            except Exception:
                r["flag_reasons"] = []
        return rows

    def count_by_book(self, book_id: int) -> int:
        rows = self.conn.query(
            "SELECT COUNT(*) c FROM lines WHERE book_id=?", (int(book_id),))
        return int(rows[0]["c"]) if rows else 0

    def count_flagged_by_book(self, book_id: int) -> int:
        rows = self.conn.query(
            "SELECT COUNT(*) c FROM lines WHERE book_id=? AND flag=1",
            (int(book_id),))
        return int(rows[0]["c"]) if rows else 0


# ──────────────────────────── RecordRepo ────────────────────────────────

class SQLiteRecordRepo:
    def __init__(self, conn: Connection):
        self.conn = conn

    def bulk_insert(self, book_id: int, page_id: str,
                    records: list[Record]) -> int:
        n = 0
        for r in records:
            self.conn.execute(
                "INSERT INTO records(book_id,page_id,rec_n,household_no,"
                "settlement,event_type,date,source_lines,flag)"
                " VALUES(?,?,?,?,?,?,?,?,?)",
                (int(book_id), str(page_id), int(r.n),
                 r.household_no or "", r.settlement or "",
                 r.event_type or "", r.date or "",
                 json.dumps(list(r.source_lines or [])),
                 1 if r.flag else 0))
            n += 1
        return n

    def delete_by_page(self, book_id: int, page_id: str) -> None:
        self.conn.execute(
            "DELETE FROM records WHERE book_id=? AND page_id=?",
            (int(book_id), str(page_id)))

    def delete_by_book(self, book_id: int) -> None:
        self.conn.execute("DELETE FROM records WHERE book_id=?", (int(book_id),))

    def list_by_page(self, book_id: int, page_id: str) -> list[dict]:
        rows = self.conn.query(
            "SELECT rec_n, household_no, settlement, event_type, date,"
            " source_lines, flag FROM records WHERE book_id=? AND page_id=?"
            " ORDER BY rec_n",
            (int(book_id), str(page_id)))
        for r in rows:
            try:
                r["source_lines"] = json.loads(r["source_lines"] or "[]")
            except Exception:
                r["source_lines"] = []
        return rows

    def count_by_book(self, book_id: int) -> int:
        rows = self.conn.query(
            "SELECT COUNT(*) c FROM records WHERE book_id=?", (int(book_id),))
        return int(rows[0]["c"]) if rows else 0


# ──────────────────────────── Person2Repo ──────────────────────────────

class SQLitePerson2Repo:
    def __init__(self, conn: Connection):
        self.conn = conn

    def bulk_insert(self, book_id: int, page_id: str, rec_n: int,
                    persons: list[Person2]) -> int:
        n = 0
        for pos, p in enumerate(persons, 1):
            f_, i_, o_ = (p.f or "").strip(), (p.i or "").strip(), (p.o or "").strip()
            src = list(p.source_lines or [])
            self.conn.execute(
                "INSERT INTO persons2(book_id,page_id,rec_n,pos,f,i,o,fn,ni,no,"
                "age,age_prev,relation,role,source_lines,flag)"
                " VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (int(book_id), str(page_id), int(rec_n), pos,
                 f_, i_, o_, norm(f_), norm(i_), norm(o_),
                 p.age, p.age_prev, p.relation or "", p.role or "",
                 json.dumps(src),
                 (1 if not src else 0) if p.flag is None
                 else (1 if p.flag else 0)))
            n += 1
        return n

    def delete_by_page(self, book_id: int, page_id: str) -> None:
        self.conn.execute(
            "DELETE FROM persons2 WHERE book_id=? AND page_id=?",
            (int(book_id), str(page_id)))

    def delete_by_book(self, book_id: int) -> None:
        self.conn.execute("DELETE FROM persons2 WHERE book_id=?", (int(book_id),))

    def list_by_page(self, book_id: int, page_id: str) -> list[dict]:
        rows = self.conn.query(
            "SELECT rec_n, pos, f, i, o, age, age_prev, relation, role,"
            " source_lines, flag FROM persons2 WHERE book_id=? AND page_id=?"
            " ORDER BY rec_n, pos",
            (int(book_id), str(page_id)))
        for r in rows:
            try:
                r["source_lines"] = json.loads(r["source_lines"] or "[]")
            except Exception:
                r["source_lines"] = []
        return rows


# ───────────────────────────── FtsRepo ─────────────────────────────────

class SQLiteFtsRepo:
    def __init__(self, conn: Connection):
        self.conn = conn

    def search(self, query_n: str, book_ids: list[int] | None,
               limit: int = 200) -> list[dict]:
        """FTS5 + LIKE-fallback; фильтр book_ids в SQL до LIMIT (FS-BUG-004)."""
        terms = [t for t in re.split(r"\s+", (query_n or "").strip()) if t]
        if not terms:
            return []
        bids: list[int] = []
        for b in (book_ids or []):
            try:
                bids.append(int(b))
            except (TypeError, ValueError):
                pass
        cond_sql = ""
        cond_like = ""
        cond_params: list[Any] = []
        if bids:
            marks = ",".join("?" * len(bids))
            cond_sql = f" AND l.book_id IN ({marks})"
            cond_like = f" AND book_id IN ({marks})"
            cond_params = list(bids)

        rows: list[dict] = []
        try:
            # v6.3.0 (K-SRCH-003): префикс «t*» — только для термов от 4
            # символов (падежи: иванов→ивановой); короткие термы идут
            # точным совпадением — «лет*» больше не ловит «летописи»
            fts_q = " AND ".join(
                '"' + t.replace('"', "") + ('"*' if len(t) >= 4 else '"')
                for t in terms)
            sql = ("SELECT l.book_id, l.page_id, l.line_n, l.text"
                   " FROM fts_lines f JOIN lines l ON l.id = f.rowid"
                   " WHERE fts_lines MATCH ?" + cond_sql +
                   " ORDER BY l.book_id, l.page_id, l.line_n LIMIT ?")
            rows = self.conn.query(sql, [fts_q] + cond_params + [int(limit)])
        except Exception as e:
            # FIX ERR-2 (аудит 2026-11-07): было log.info — реальный сбой FTS
            # (включая database is locked) маскировался под штатный фолбэк
            log.warning("FTS5 недоступен (%s) — LIKE-фолбэк", e)

        if not rows:
            conds = " AND ".join(["text_n LIKE ?"] * len(terms))
            sql = (f"SELECT book_id, page_id, line_n, text FROM lines"
                   f" WHERE {conds}" + cond_like +
                   " ORDER BY book_id, page_id, line_n LIMIT ?")
            rows = self.conn.query(
                sql, [f"%{t}%" for t in terms] + cond_params + [int(limit)])

        if bids:
            allow = set(bids)
            rows = [r for r in rows if r["book_id"] in allow]
        return rows