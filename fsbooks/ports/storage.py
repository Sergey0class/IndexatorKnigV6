# -*- coding: utf-8 -*-
"""Protocol: файловое хранилище manifest.json книги.

Единственный контракт между application-слоем и файловой системой:
  • load(book_dir) -> dict     # {} если файла нет; исключение если не JSON
  • save(book_dir, m) -> None  # атомарная запись (tmp + replace)

Реализация — FileManifestStorage (fsbooks.infra.storage.manifest).
"""
from __future__ import annotations

from pathlib import Path
from typing import Protocol, runtime_checkable


@runtime_checkable
class ManifestStorage(Protocol):
    def load(self, book_dir: Path) -> dict: ...
    def save(self, book_dir: Path, m: dict) -> None: ...