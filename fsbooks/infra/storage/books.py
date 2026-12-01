# -*- coding: utf-8 -*-
"""create_book: инициализация папки книги + манифеста. 1:1 с app/downloader.py."""
from __future__ import annotations

from pathlib import Path

from fsbooks.ports.storage import ManifestStorage


def create_book(book_dir: Path, name: str, year: str, doc_type: str,
                link: str, wc: str, cc: str, storage: ManifestStorage,
                extra: dict | None = None) -> dict:
    book_dir.mkdir(parents=True, exist_ok=True)
    (book_dir / "images").mkdir(exist_ok=True)
    (book_dir / "pages").mkdir(exist_ok=True)
    (book_dir / "index").mkdir(exist_ok=True)
    m = storage.load(book_dir)
    m.update({
        "name": name, "year": str(year), "doc_type": doc_type or "default",
        "link": link, "wc": wc, "cc": str(cc),
        "arks": m.get("arks") or [], "image_count": m.get("image_count") or 0,
        "no_split_images": m.get("no_split_images") or [],
        "images": m.get("images") or {},
    })
    if extra:
        m.update(extra)   # ark / fs_group_id / fs_book_title (новый формат ссылок)
    storage.save(book_dir, m)
    return m