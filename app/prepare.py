# -*- coding: utf-8 -*-
"""Совместимость: app.prepare.prepare_book -> fsbooks.application.prepare_pages
(Phase 3a).

Публичный API 1:1 с прежним app/prepare.py:
    prepare_book(book_dir: Path, cfg: dict,
                 force: bool = False,
                 stop: threading.Event | None = None) -> dict

Внутри — делегирование в use-case (fsbooks.application.prepare_pages) с
FileManifestStorage. app/main.py не меняется.
"""
from __future__ import annotations

import threading
from pathlib import Path

from fsbooks.application.prepare_pages import prepare_book as _new
from fsbooks.infra.storage.manifest import FileManifestStorage


def prepare_book(book_dir: Path, cfg: dict, force: bool = False,
                 stop: threading.Event | None = None) -> dict:
    return _new(book_dir, FileManifestStorage(), cfg, force=force, stop=stop)