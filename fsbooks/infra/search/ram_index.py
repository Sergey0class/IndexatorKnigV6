"""RAM-копия страниц для поиска. 1:1 с app.search.SearchIndex.

Пересобирается из БД по флагу dirty. Хранит для каждой страницы persons,
places, years, transcription — всё, что нужно do_search без JOIN'ов на лету.
"""
from __future__ import annotations

import logging
import threading

from fsbooks.ports.connection import Connection

log = logging.getLogger("fsbooks.infra.search")


class RamSearchIndex:
    def __init__(self, conn: Connection):
        self.conn = conn
        self._lock = threading.Lock()
        self._entries: list[dict] = []
        self._loaded = False
        self._dirty = True

    @property
    def dirty(self) -> bool:
        return self._dirty

    @dirty.setter
    def dirty(self, value: bool) -> None:
        # FIX-1 (аудит 2026-11-07): фасад app/main.py в 7 местах пишет
        # SEARCH.dirty = True; без сеттера каждое из них — AttributeError
        # ПОСЛЕ успешного выполнения действия (500 на /api/config и т.д.).
        self._dirty = bool(value)

    def mark_dirty(self) -> None:
        self._dirty = True

    def reload_if_needed(self, force: bool = False) -> None:
        with self._lock:
            if self._loaded and not self._dirty and not force:
                return
            import json as _json
            entries: list[dict] = []
            for b in self.conn.query("SELECT * FROM books"):
                bid = b["id"]
                pages = {p["page_id"]: p for p in self.conn.query(
                    "SELECT * FROM pages WHERE book_id=?", (bid,))}
                persons: dict[str, list] = {}
                for r in self.conn.query(
                        "SELECT page_id,f,i,o,fn,ni,no FROM persons"
                        " WHERE book_id=?", (bid,)):
                    persons.setdefault(r["page_id"], []).append(r)
                # v6.1 (P3): строки HTR (line_n, text_n) и persons2 с их
                # source_lines — для подсветки найденного на странице
                # v6.2.1 (баг 5): text — СЫРОЙ текст строки: подсветка
                # вхождений ищет точные позиции слов в исходном
                # написании («Андрѣй»/«Савельевъ»), text_n их не хранит
                lines_by_page: dict[str, list] = {}
                for r in self.conn.query(
                        "SELECT page_id, line_n, text, text_n FROM lines"
                        " WHERE book_id=?", (bid,)):
                    lines_by_page.setdefault(r["page_id"], []).append(
                        {"line_n": int(r["line_n"]),
                         "text": r["text"] or "",
                         "text_n": r["text_n"] or ""})
                p2_by_page: dict[str, list] = {}
                for r in self.conn.query(
                        "SELECT page_id, fn, ni, no, source_lines"
                        " FROM persons2 WHERE book_id=?", (bid,)):
                    try:
                        src = _json.loads(r["source_lines"] or "[]")
                    except Exception:                     # noqa: BLE001
                        src = []
                    p2_by_page.setdefault(r["page_id"], []).append(
                        {"fn": r["fn"], "ni": r["ni"], "no": r["no"],
                         "src": [int(x) for x in src if x]})
                places: dict[str, list] = {}
                for r in self.conn.query(
                        "SELECT page_id,kind,value,value_n FROM places"
                        " WHERE book_id=?", (bid,)):
                    places.setdefault(r["page_id"], []).append(r)
                years_map: dict[str, set] = {}
                for r in self.conn.query(
                        "SELECT page_id,value FROM years_v WHERE book_id=?",
                        (bid,)):
                    years_map.setdefault(r["page_id"], set()).add(int(r["value"]))
                for c in self.conn.query(
                        "SELECT page_id,ok,transcription FROM cards"
                        " WHERE book_id=? AND ok=1", (bid,)):
                    pid = c["page_id"]
                    p = pages.get(pid)
                    if not p:
                        continue
                    # FS-QUALITY-001: годы — ТОЛЬКО найденные на странице;
                    # год книги в years не входит (book_year передаётся отдельно)
                    entries.append({
                        "book_id": bid,
                        "book": b["name"],
                        "book_year": b["year"],
                        "folder": b["folder"],
                        "doc_type": b["doc_type"],
                        "page_id": pid,
                        "image_n": p["image_n"],
                        "file": p["file"],
                        "transcription": c["transcription"] or "",
                        "persons": persons.get(pid, []),
                        "places": places.get(pid, []),
                        "years": years_map.get(pid, set()),
                        "lines": lines_by_page.get(pid, []),
                        "p2": p2_by_page.get(pid, []),
                    })
            entries.sort(key=lambda e: (e["book"], e["image_n"]))
            self._entries = entries
            self._loaded = True
            self._dirty = False
            log.info("поисковый индекс: %d страниц", len(entries))

    def entries(self) -> list[dict]:
        self.reload_if_needed()
        return self._entries