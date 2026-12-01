"""rebuild_db: полная пересборка БД из books/ (manifest + pages + index).

Порт app/db.py::sync_from_disk. Вызывается из composition root при
старте приложения, добавлении книги и по кнопке «Пересобрать базу».

Слои (PLAN.md §2.1):
  • application/rebuild_db — оркестрация, атомарность;
  • application/ingest_card — приём ОДНОЙ карточки;
  • infra/db/repositories* — SQL.

Инкрементальность (FS-OPT-002, «только изменившееся по mtime/sha») —
в бэклоге TASKS_4. Сейчас — полная пересборка (как app.db.sync_from_disk).

v6.2.0 (UI-REM-1): review_queue не пересобирается и не чистится —
раздел «Проверка» удалён; старые строки боевой базы остаются нетронутыми
(таблица в схеме сохранена для совместимости с живой fsbooks.db).
"""
from __future__ import annotations

import json
import logging
import re
from dataclasses import dataclass
from pathlib import Path

from fsbooks.application.ingest_card import IngestRepos, ingest_card
from fsbooks.domain.review_policy import ReviewPolicy
from fsbooks.ports.connection import Connection
from fsbooks.ports.repositories import BookRepo, ImageRepo, PageRepo

log = logging.getLogger("fsbooks.application.rebuild_db")

PAGE_FILE_RE = re.compile(
    r"^(\d{1,5})(?:-(L|R))?\.(jpg|jpeg|png)$", re.IGNORECASE)
CARD_FILE_RE = re.compile(r"^(\d{1,5})(?:-(L|R))?\.json$", re.IGNORECASE)


@dataclass(frozen=True)
class RebuildRepos:
    book: BookRepo
    image: ImageRepo
    page: PageRepo
    ingest: IngestRepos


def rebuild_db(
    conn: Connection,
    books_dir: Path,
    repos: RebuildRepos,
    *,
    policy: ReviewPolicy = ReviewPolicy(),
) -> dict:
    """Пересобрать БД из папки books/. Возвращает stats (как app/db.py).

    FIX-8 (аудит 2026-11-07): БД — зеркало диска. Книги, чьих папок больше
    нет, удаляются каскадом (books/images/pages/cards/persons/places/
    years_v/lines+fts/records/persons2).
    """
    stats = {"books": 0, "images": 0, "pages": 0, "cards": 0, "errors": 0,
             "cards_v21": 0, "lines": 0, "records": 0,
             "deleted_books": 0}
    if not books_dir.exists():
        # консервативно: каталога нет — НЕ сносим всю базу (возможна ошибка
        # конфигурации пути), но и фантомы не трогаем
        return _finalize(conn, stats)
    folders = {f.name for f in books_dir.iterdir() if f.is_dir()}
    for b in conn.query("SELECT id, folder FROM books"):
        if b["folder"] not in folders:
            _delete_book(conn, int(b["id"]), repos)
            stats["deleted_books"] += 1
            log.info("фантомная книга удалена из БД: %s (папки нет на диске)",
                     b["folder"])
    for folder in sorted(books_dir.iterdir()):
        if not folder.is_dir():
            continue
        _process_book(conn, folder, repos, stats, policy)
    return _finalize(conn, stats)


def _delete_book(conn: Connection, book_id: int, repos: RebuildRepos) -> None:
    """Каскадное удаление книги (все таблицы обоих поколений)."""
    with conn.transaction():
        repos.image.delete_by_book(book_id)
        repos.page.delete_by_book(book_id)
        repos.ingest.line.delete_by_book(book_id)      # lines + fts_lines
        repos.ingest.card.delete_by_book(book_id)      # cards, persons,
                                                      # places, years_v
        repos.ingest.record.delete_by_book(book_id)
        repos.ingest.person2.delete_by_book(book_id)
        # v6.2.0 (UI-REM-1): review_queue не трогаем — таблица-архив
        conn.execute("DELETE FROM books WHERE id=?", (int(book_id),))


# ─────────────────────────── per-book ────────────────────────────────

def _process_book(conn: Connection, folder: Path, repos: RebuildRepos,
                  stats: dict, policy: ReviewPolicy) -> None:
    mf = folder / "manifest.json"
    if not mf.exists():
        return
    try:
        m = json.loads(mf.read_text(encoding="utf-8"))
    except Exception as e:
        log.warning("manifest не читается %s: %s", folder.name, e)
        stats["errors"] += 1
        return

    book_id = repos.book.upsert(
        folder=folder.name,
        name=m.get("name", folder.name),
        year=str(m.get("year", "")),
        doc_type=m.get("doc_type", "default"),
        link=m.get("link", ""),
        wc=m.get("wc", ""),
        cc=str(m.get("cc", "")),
        image_count=len(m.get("arks", [])) or 0,
    )
    stats["books"] += 1

    # images
    with conn.transaction():
        repos.image.delete_by_book(book_id)
        stats["images"] += repos.image.bulk_insert(
            book_id, m.get("images") or {})

    # pages
    with conn.transaction():
        repos.page.delete_by_book(book_id)
        pages_dir = folder / "pages"
        if pages_dir.exists():
            for f in sorted(pages_dir.iterdir()):
                mm = PAGE_FILE_RE.match(f.name)
                if not mm:
                    continue
                n = int(mm.group(1))
                half = (mm.group(2) or "").upper() or None
                page_id = f"{n}" + (f"-{half}" if half else "")
                repos.page.bulk_insert(book_id, [{
                    "page_id": page_id, "image_n": n,
                    "half": half, "file": f"pages/{f.name}",
                }])
                stats["pages"] += 1

    # cards — очистить и принять каждую из index/ (v6.2.0: без review-stash)
    _rebuild_cards(conn, folder, book_id, repos, stats, policy)


def _rebuild_cards(conn: Connection, folder: Path, book_id: int,
                   repos: RebuildRepos, stats: dict,
                   policy: ReviewPolicy) -> None:
    # Очистить ВСЁ для книги. FTS — ДО lines (FS-BUG-003).
    with conn.transaction():
        repos.ingest.line.delete_by_book(book_id)
        repos.ingest.card.delete_by_book(book_id)
        repos.ingest.record.delete_by_book(book_id)
        repos.ingest.person2.delete_by_book(book_id)

    # 2. По одной карточке. Дубли по padded/legacy — один файл (FS-BUG-006).
    idx_dir = folder / "index"
    if not idx_dir.exists():
        return
    seen_pages: set[str] = set()
    for f in sorted(idx_dir.glob("*.json")):
        mm = CARD_FILE_RE.match(f.name)
        if not mm:
            continue
        n = int(mm.group(1))
        half = (mm.group(2) or "").upper() or None
        page_id = f"{n}" + (f"-{half}" if half else "")
        if page_id in seen_pages:
            log.warning("дубль карточки страницы %s в %s — принят один файл "
                        "(лишний: %s)", page_id, folder.name, f.name)
            continue
        seen_pages.add(page_id)
        try:
            card = json.loads(f.read_text(encoding="utf-8"))
        except Exception as e:
            log.warning("index-карточка не читается %s: %s", f.name, e)
            stats["errors"] += 1
            continue
        try:
            result = ingest_card(conn, book_id, page_id, card,
                                 repos.ingest, policy=policy)
            if result.is_v21:
                stats["cards_v21"] += 1
            if result.ok:
                stats["cards"] += 1
        except Exception:
            log.exception("карточка не принята %s", f.name)
            stats["errors"] += 1


# ─────────────────────────── finalize ────────────────────────────────

def _finalize(conn: Connection, stats: dict) -> dict:
    stats["lines"] = int(conn.query("SELECT COUNT(*) c FROM lines")[0]["c"])
    stats["records"] = int(conn.query(
        "SELECT COUNT(*) c FROM records")[0]["c"])
    log.info("rebuild_db: %s", stats)
    return stats