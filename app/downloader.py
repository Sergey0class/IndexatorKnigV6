# -*- coding: utf-8 -*-
"""Совместимость: app.downloader.* -> fsbooks.* (Phase 3b).

Публичный API 1:1 с прежним app/downloader.py:
  card_filename, legacy_card_filename, safe_folder_name  (domain/naming)
  manifest_path, load_manifest, save_manifest            (infra/storage)
  create_book                                            (infra/storage)
  DownloadJob (threading.Thread, .status)                (application)
  sha256_file, parse_image_range                         (application)
"""
from __future__ import annotations

from pathlib import Path

from fsbooks.application.download_book import (
    DownloadJob as _DownloadJobImpl, parse_image_range, sha256_file,
)
from fsbooks.domain.naming import (
    card_filename, legacy_card_filename, safe_folder_name,
)
from fsbooks.infra.storage.books import create_book as _create_book_impl
from fsbooks.infra.storage.manifest import FileManifestStorage

__all__ = ["card_filename", "legacy_card_filename", "safe_folder_name",
           "manifest_path", "load_manifest", "save_manifest",
           "create_book", "DownloadJob", "sha256_file",
           "parse_image_range"]


def manifest_path(book_dir: Path) -> Path:
    return Path(book_dir) / "manifest.json"


def load_manifest(book_dir: Path) -> dict:
    return FileManifestStorage().load(book_dir)


def save_manifest(book_dir: Path, m: dict) -> None:
    FileManifestStorage().save(book_dir, m)


def create_book(book_dir: Path, name: str, year: str, doc_type: str,
                link: str, wc: str, cc: str,
                extra: dict | None = None) -> dict:
    return _create_book_impl(book_dir, name, year, doc_type, link, wc, cc,
                             storage=FileManifestStorage(), extra=extra)


class DownloadJob(_DownloadJobImpl):
    """Фасад: подставляет FileManifestStorage по умолчанию."""

    def __init__(self, book_dir: Path, client, cfg: dict,
                 stop, image_range: tuple[int, int] | None = None):
        super().__init__(book_dir, client, cfg, stop, FileManifestStorage(),
                         image_range=image_range)