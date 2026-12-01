# -*- coding: utf-8 -*-
"""Развёртка диапазонов страниц. 1:1 с app/indexer.py::expand_ranges.

«5-40, 42, 55-L» -> список page_id по реестру страниц книги.
"""
from __future__ import annotations

import re

RANGE_TOKEN_RE = re.compile(
    r"^\s*(\d{1,5})(?:\s*-\s*(\d{1,5}))?(?:-([LR]))?\s*$", re.IGNORECASE)


def expand_ranges(spec: str, pages: list[dict]) -> list[str]:
    wanted: list[str] = []
    for raw in re.split(r"[;,]", spec or ""):
        m = RANGE_TOKEN_RE.match(raw)
        if not m:
            continue
        a = int(m.group(1))
        b = int(m.group(2)) if m.group(2) else None
        half = (m.group(3) or "").upper() or None
        for p in pages:
            n = p["image_n"]
            if b is not None:
                if a <= n <= b:
                    wanted.append(p["page_id"])
            else:
                if n == a and (half is None or p.get("half") == half):
                    wanted.append(p["page_id"])
    seen: set[str] = set()
    out = []
    for p in pages:
        if p["page_id"] in wanted and p["page_id"] not in seen:
            out.append(p["page_id"])
            seen.add(p["page_id"])
    return out