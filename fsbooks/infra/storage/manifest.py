# -*- coding: utf-8 -*-
"""JSON-хранилище manifest.json книги. 1:1 с app/downloader.py.

Атомарная запись (tmp + os.replace) — как в app/downloader.save_manifest.
"""
from __future__ import annotations

import json
import os
from pathlib import Path


class FileManifestStorage:
    def __init__(self, filename: str = "manifest.json"):
        self.filename = filename

    def path(self, book_dir: Path) -> Path:
        return Path(book_dir) / self.filename

    def load(self, book_dir: Path) -> dict:
        p = self.path(book_dir)
        if not p.exists():
            return {}
        return json.loads(p.read_text(encoding="utf-8"))

    def save(self, book_dir: Path, m: dict) -> None:
        p = self.path(book_dir)
        tmp = p.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(m, ensure_ascii=False, indent=1),
                       encoding="utf-8")
        os.replace(tmp, p)