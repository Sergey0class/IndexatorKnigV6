# -*- coding: utf-8 -*-
"""Имена файлов/папок книги. Чистая логика (без IO).

safe_folder_name   — «Исповедки (1880)» из (name, year)
card_filename      — «0037-L.json» (FS-BUG-006)
legacy_card_filename — «37-L.json» (для удаления старых файлов)
"""
from __future__ import annotations

import re

_BAD_CHARS = re.compile(r'[<>:"/\\|?*\x00-\x1f]')
_PAGE_ID_RE = re.compile(r"^(\d+)(?:-([LR]))?$", re.IGNORECASE)


def safe_folder_name(name: str, year: str) -> str:
    n = _BAD_CHARS.sub("", (name or "").strip())
    n = re.sub(r"\s+", " ", n).strip(" .")
    if year:
        n = f"{n} ({str(year).strip()})"
    return n or "Без названия"


def card_filename(page_id: str) -> str:
    """FS-BUG-006: единое имя файла — с нулевым паддингом.

    37-L -> 0037-L.json; 5 -> 0005.json. Нестандартный page_id -> безопасное имя.
    """
    m = _PAGE_ID_RE.match(str(page_id or "").strip())
    if not m:
        return re.sub(r"[^A-Za-z0-9._-]", "_", str(page_id))[:120] + ".json"
    return (f"{int(m.group(1)):04d}"
            + (f"-{m.group(2).upper()}" if m.group(2) else "") + ".json")


def legacy_card_filename(page_id: str) -> str | None:
    """Старое имя без паддинга — для удаления файлов прошлых версий."""
    m = _PAGE_ID_RE.match(str(page_id or "").strip())
    if not m:
        return None
    plain = (str(int(m.group(1)))
             + (f"-{m.group(2).upper()}" if m.group(2) else "") + ".json")
    return plain if plain != card_filename(page_id) else None