# -*- coding: utf-8 -*-
"""create_book(..., extra=...) — доп-поля манифеста (новый формат ссылок FS)."""
from __future__ import annotations

import json

from fsbooks.infra.storage.books import create_book
from fsbooks.infra.storage.manifest import FileManifestStorage


def test_create_book_extra_fields(tmp_path):
    bd = tmp_path / "Книга (1908)"
    m = create_book(bd, "Книга", "1908", "метрика", "https://x", "W", "C",
                    storage=FileManifestStorage(),
                    extra={"ark": "3:1:3QS7-99Z9-FSYT",
                           "fs_group_id": "M99K-6SW",
                           "fs_image_index": 24,
                           "fs_book_title": "1908 г."})
    assert m["wc"] == "W" and m["cc"] == "C"
    assert m["ark"] == "3:1:3QS7-99Z9-FSYT"
    assert m["fs_group_id"] == "M99K-6SW"
    assert m["fs_image_index"] == 24
    # и на диске то же самое
    m2 = json.loads((bd / "manifest.json").read_text(encoding="utf-8"))
    assert m2["ark"] == "3:1:3QS7-99Z9-FSYT"
    assert m2["fs_book_title"] == "1908 г."


def test_create_book_without_extra_unchanged(tmp_path):
    """Старые вызовы (без extra) работают как раньше, лишних полей нет."""
    bd = tmp_path / "Старая (1880)"
    m = create_book(bd, "Старая", "1880", "исповедка", "https://y", "W2", "C2",
                    storage=FileManifestStorage())
    assert m["wc"] == "W2"
    assert "ark" not in m
    assert "fs_group_id" not in m