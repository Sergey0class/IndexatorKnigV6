# -*- coding: utf-8 -*-
"""SQLite-реализации репозиториев Phase 2b1.

Все методы — семантика 1:1 с app/db.py:
  BookRepo.upsert       ≡ INSERT/UPDATE books
  ImageRepo.bulk_insert ≡ INSERT OR REPLACE images
  PageRepo.bulk_insert  ≡ INSERT OR REPLACE pages
  CardRepo.*            ≡ _ingest_card (v1-часть) + _clear_page_common

norm() для fn/ni/no/value_n вызывается здесь (infra → domain разрешено).
"""
from __future__ import annotations

from fsbooks.domain.normalization import norm
from fsbooks.ports.connection import Connection


# ───────────────────────────── Book ────────────────────────────────────

class SQLiteBookRepo:
    def __init__(self, conn: Connection):
        self.conn = conn

    def upsert(self, folder: str, name: str, year: str, doc_type: str,
               link: str, wc: str, cc: str, image_count: int) -> int:
        rows = self.conn.query("SELECT id FROM books WHERE folder=?", (folder,))
        if rows:
            book_id = int(rows[0]["id"])
            self.conn.execute(
                "UPDATE books SET name=?, year=?, doc_type=?, link=?, wc=?, cc=?,"
                " image_count=? WHERE id=?",
                (name, str(year), doc_type, link, wc, str(cc),
                 int(image_count), book_id))
            return book_id
        cur = self.conn.execute(
            "INSERT INTO books(folder,name,year,doc_type,link,wc,cc,"
            "image_count,created_at)"
            " VALUES(?,?,?,?,?,?,?,?, datetime('now'))",
            (folder, name, str(year), doc_type, link, wc, str(cc),
             int(image_count)))
        return int(cur.lastrowid)

    def get_by_folder(self, folder: str) -> dict | None:
        rows = self.conn.query("SELECT * FROM books WHERE folder=?", (folder,))
        return rows[0] if rows else None

    def get_by_id(self, book_id: int) -> dict | None:
        rows = self.conn.query("SELECT * FROM books WHERE id=?", (int(book_id),))
        return rows[0] if rows else None

    def list_all(self) -> list[dict]:
        return self.conn.query("SELECT * FROM books ORDER BY folder")

    def stats_for_all(self) -> dict[int, dict]:
        out: dict[int, dict] = {}
        for b in self.list_all():
            out[int(b["id"])] = {
                "book": b, "images": 0, "images_ok": 0, "images_broken": 0,
                "pages": 0, "cards": 0, "cards_ok": 0, "records": 0,
                "flagged_lines": 0,
            }
        for r in self.conn.query(
                "SELECT book_id, COUNT(*) c,"
                " SUM(CASE WHEN status='ok' THEN 1 ELSE 0 END) ok,"
                " SUM(CASE WHEN status='broken' THEN 1 ELSE 0 END) broken"
                " FROM images GROUP BY book_id"):
            bid = int(r["book_id"])
            if bid in out:
                out[bid]["images"] = int(r["c"] or 0)
                out[bid]["images_ok"] = int(r["ok"] or 0)
                out[bid]["images_broken"] = int(r["broken"] or 0)
        for r in self.conn.query(
                "SELECT book_id, COUNT(*) c FROM pages GROUP BY book_id"):
            if int(r["book_id"]) in out:
                out[int(r["book_id"])]["pages"] = int(r["c"] or 0)
        for r in self.conn.query(
                "SELECT book_id, COUNT(*) c, SUM(ok) ok FROM cards GROUP BY book_id"):
            bid = int(r["book_id"])
            if bid in out:
                out[bid]["cards"] = int(r["c"] or 0)
                out[bid]["cards_ok"] = int(r["ok"] or 0)
        for r in self.conn.query(
                "SELECT book_id, COUNT(*) c FROM records GROUP BY book_id"):
            if int(r["book_id"]) in out:
                out[int(r["book_id"])]["records"] = int(r["c"] or 0)
        for r in self.conn.query(
                "SELECT book_id, COUNT(*) c FROM lines WHERE flag=1"
                " GROUP BY book_id"):
            if int(r["book_id"]) in out:
                out[int(r["book_id"])]["flagged_lines"] = int(r["c"] or 0)
        # v6.2.0 (UI-REM-1): review_open больше не считается — раздел
        # «Проверка» удалён
        return out


# ───────────────────────────── Image ───────────────────────────────────

class SQLiteImageRepo:
    def __init__(self, conn: Connection):
        self.conn = conn

    def delete_by_book(self, book_id: int) -> None:
        self.conn.execute("DELETE FROM images WHERE book_id=?", (int(book_id),))

    def bulk_insert(self, book_id: int, images: dict[str, dict]) -> int:
        n_ok = 0
        for k, rec in images.items():
            try:
                n = int(k)
            except (TypeError, ValueError):
                continue
            self.conn.execute(
                "INSERT OR REPLACE INTO images"
                "(book_id,n,file,sha256,size,status) VALUES(?,?,?,?,?,?)",
                (int(book_id), n, rec.get("file", ""),
                 rec.get("sha256", ""), int(rec.get("size", 0) or 0),
                 rec.get("status", "")))
            n_ok += 1
        return n_ok


# ───────────────────────────── Page ────────────────────────────────────

class SQLitePageRepo:
    def __init__(self, conn: Connection):
        self.conn = conn

    def delete_by_book(self, book_id: int) -> None:
        self.conn.execute("DELETE FROM pages WHERE book_id=?", (int(book_id),))

    def bulk_insert(self, book_id: int, pages: list[dict]) -> int:
        n = 0
        for p in pages:
            self.conn.execute(
                "INSERT OR REPLACE INTO pages"
                "(book_id,page_id,image_n,half,file) VALUES(?,?,?,?,?)",
                (int(book_id), str(p["page_id"]), int(p["image_n"]),
                 p.get("half"), str(p["file"])))
            n += 1
        return n

    def list_by_book(self, book_id: int) -> list[dict]:
        return self.conn.query(
            "SELECT p.*, c.ok AS card_ok, c.schema_version AS card_ver"
            " FROM pages p"
            " LEFT JOIN cards c ON c.book_id=p.book_id AND c.page_id=p.page_id"
            " WHERE p.book_id=? ORDER BY p.image_n, p.half",
            (int(book_id),))

    def get(self, book_id: int, page_id: str) -> dict | None:
        rows = self.conn.query(
            "SELECT * FROM pages WHERE book_id=? AND page_id=?",
            (int(book_id), str(page_id)))
        return rows[0] if rows else None


# ───────────────────────────── Card ────────────────────────────────────

class SQLiteCardRepo:
    def __init__(self, conn: Connection):
        self.conn = conn

    def upsert_card(self, book_id: int, page_id: str, ok: bool, error: str,
                    transcription: str, ts: str, schema_version: str) -> None:
        # 1:1 с app/db.py::_ingest_card INSERT INTO cards
        self.conn.execute(
            "INSERT INTO cards(book_id,page_id,ok,error,transcription,ts,"
            "schema_version) VALUES(?,?,?,?,?,?,?)",
            (int(book_id), str(page_id), 1 if ok else 0, error or "",
             (transcription or "")[:200000], ts or "",
             str(schema_version)))

    def get(self, book_id: int, page_id: str) -> dict | None:
        rows = self.conn.query(
            "SELECT * FROM cards WHERE book_id=? AND page_id=?",
            (int(book_id), str(page_id)))
        return rows[0] if rows else None

    def delete_page(self, book_id: int, page_id: str) -> None:
        for t in ("cards", "persons", "places", "years_v"):
            self.conn.execute(
                f"DELETE FROM {t} WHERE book_id=? AND page_id=?",
                (int(book_id), str(page_id)))

    def delete_by_book(self, book_id: int) -> None:
        for t in ("cards", "persons", "places", "years_v"):
            self.conn.execute(
                f"DELETE FROM {t} WHERE book_id=?", (int(book_id),))

    def insert_person_v1(self, book_id: int, page_id: str,
                         f: str, i: str, o: str) -> None:
        f_, i_, o_ = (f or "").strip(), (i or "").strip(), (o or "").strip()
        self.conn.execute(
            "INSERT INTO persons(book_id,page_id,f,i,o,fn,ni,no)"
            " VALUES(?,?,?,?,?,?,?,?)",
            (int(book_id), str(page_id), f_, i_, o_,
             norm(f_), norm(i_), norm(o_)))

    def insert_place(self, book_id: int, page_id: str,
                     kind: str, value: str) -> None:
        self.conn.execute(
            "INSERT INTO places(book_id,page_id,kind,value,value_n)"
            " VALUES(?,?,?,?,?)",
            (int(book_id), str(page_id), str(kind), str(value), norm(value)))

    def insert_year(self, book_id: int, page_id: str, year: int) -> None:
        self.conn.execute(
            "INSERT INTO years_v(book_id,page_id,value) VALUES(?,?,?)",
            (int(book_id), str(page_id), int(year)))

    def get_persons_by_page(self, book_id: int, page_id: str) -> list[dict]:
        return self.conn.query(
            "SELECT * FROM persons WHERE book_id=? AND page_id=?"
            " ORDER BY rowid",
            (int(book_id), str(page_id)))

    def get_places_by_page(self, book_id: int, page_id: str) -> list[dict]:
        return self.conn.query(
            "SELECT * FROM places WHERE book_id=? AND page_id=?"
            " ORDER BY kind",
            (int(book_id), str(page_id)))

    def get_years_by_page(self, book_id: int, page_id: str) -> list[int]:
        rows = self.conn.query(
            "SELECT value FROM years_v WHERE book_id=? AND page_id=?"
            " ORDER BY value",
            (int(book_id), str(page_id)))
        return [int(r["value"]) for r in rows]