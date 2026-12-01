# -*- coding: utf-8 -*-
"""Слежение за data/books: ручные папки/файлы подхватываются «сразу».

BookDiskWatcher опрашивается из /api/state (фронт ходит туда раз в 3 c):
  • вручную созданная папка книги получает дефолтную структуру;
  • файлы, положенные в images/ вручную, регистрируются в манифесте
    как свежескачанные образы (см. fsbooks.application.disk_sync);
  • любые изменения на диске (manifest.json, images/, pages/, index/)
    запускают пересборку БД — «база есть зеркало диска».

Пока по любой книге идёт задача (скачивание/нарезка) или работает
индексация — опрос только обновляет снимок состояния и ничего не пишет
(защита от гонок с DownloadJob/IndexJob, которые сами зовут sync в конце).
"""
from __future__ import annotations

import logging
import threading
import time
from pathlib import Path
from typing import Callable

from fsbooks.application.disk_sync import adopt_disk_images, init_manual_books
from fsbooks.infra.storage.manifest import FileManifestStorage

log = logging.getLogger("fsbooks.diskwatch")


def _book_fingerprint(book_dir: Path) -> tuple:
    """Дешёвый снимок книги: манифест (mtime+size) + списки файлов трёх папок."""
    parts: list = []
    mf = book_dir / "manifest.json"
    try:
        st = mf.stat()
        parts.append(("m", st.st_mtime_ns, st.st_size))
    except OSError:
        parts.append(("m", -1, -1))
    for sub in ("images", "pages", "index"):
        d = book_dir / sub
        try:
            files = tuple(sorted(
                (f.name, f.stat().st_size)
                for f in d.iterdir() if f.is_file()))
            parts.append((sub, files))
        except OSError:
            parts.append((sub, None))
    return tuple(parts)


class BookDiskWatcher:
    """Потокобезопасный (один poll за раз) наблюдатель за books/.

    is_busy()   — идут ли сейчас задачи (тогда ничего не пишем);
    on_change() — пересборка БД + пометка поиска (вызывается ВНЕ busy).
    """

    def __init__(self, books_dir: Path, *,
                 is_busy: Callable[[], bool],
                 on_change: Callable[[], None],
                 min_interval_s: float = 2.0,
                 init_min_age_s: float = 5.0):
        self.books_dir = Path(books_dir)
        self.is_busy = is_busy
        self.on_change = on_change
        self.min_interval_s = float(min_interval_s)
        # анти-гонка с api_books_add: папку моложе этого возраста не трогаем
        self.init_min_age_s = float(init_min_age_s)
        self.storage = FileManifestStorage()
        self._fps: dict[str, tuple] = {}
        self._last_poll = 0.0
        self._lock = threading.Lock()
        self.last_stats: dict = {}

    # ─────────────────────────────── public ──────────────────────────────

    def poll(self, *, force: bool = False) -> dict:
        """Один проход. force=True — игнорировать троттлинг и busy
        (старт сервера, кнопка «Пересобрать базу»)."""
        with self._lock:
            return self._poll_locked(force=force)

    # ─────────────────────────────── private ─────────────────────────────

    def _poll_locked(self, *, force: bool) -> dict:
        now = time.time()
        if not force:
            if now - self._last_poll < self.min_interval_s:
                return {"skipped": "throttled"}
            if self.is_busy():
                # задачи работают — не трогаем диск И не обновляем снимок:
                # файлы, появившиеся за время задачи (в т.ч. положенные
                # вручную в другую книгу), подхватит первый же свободный
                # проход; файлы самой задачи уже записаны в манифест задачей
                self._last_poll = now
                self.last_stats = {"skipped": "busy"}
                return self.last_stats
        self._last_poll = now
        self.last_stats = self._scan()
        return self.last_stats

    def _scan(self) -> dict:
        stats = {"initialized": [], "adopted": 0,
                 "adopted_folders": [], "rebuilt": False}
        if not self.books_dir.is_dir():
            self._fps = {}
            return stats
        try:
            created = init_manual_books(self.books_dir, self.storage,
                                        min_age_s=self.init_min_age_s)
        except Exception:
            log.exception("init_manual_books упал")
            created = []
        stats["initialized"] = created
        current: dict[str, tuple] = {}
        adopted_total = 0
        adopted_folders: list[str] = []
        for folder in sorted(self.books_dir.iterdir()):
            if not folder.is_dir() or folder.name.startswith("."):
                continue
            fp = _book_fingerprint(folder)
            if self._fps.get(folder.name) != fp:
                try:
                    taken = adopt_disk_images(folder, self.storage)
                except Exception:
                    log.exception("[%s] подхват образов с диска упал",
                                  folder.name)
                    taken = []
                adopted_total += len(taken)
                if taken:
                    # v6.2.0 (UI-SLICE-1): папки с новыми образами — для
                    # автонарезки в app/main.py (кнопка «Нарезать» удалена:
                    # подхваченные файлы режутся сразу)
                    adopted_folders.append(folder.name)
                    # манифест изменился — переснимок, чтобы не зациклиться
                    fp = _book_fingerprint(folder)
            current[folder.name] = fp
        changed = (bool(created) or adopted_total > 0
                   or set(current) != set(self._fps)
                   or any(self._fps.get(k) != v for k, v in current.items()))
        self._fps = current
        stats["adopted"] = adopted_total
        stats["adopted_folders"] = adopted_folders
        if changed:
            try:
                self.on_change()
                stats["rebuilt"] = True
            except Exception:
                log.exception("пересборка после изменений на диске не удалась")
        return stats