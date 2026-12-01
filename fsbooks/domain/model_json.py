# -*- coding: utf-8 -*-
"""Извлечение JSON-объекта из ответа модели. 1:1 с app/indexer.py.

CHAR-FIND-2: extract_json на не-JSON-объекте ([1,2]) срабатывает РАННИМ
«нет JSON-объекта» (isinstance(data, dict) — dead code после успешного
json.loads, помечен pragma).
"""
from __future__ import annotations

import json
import re


class BadJSON(ValueError):
    """Модель ответила не-JSON."""


def extract_json(text: str) -> dict:
    t = (text or "").strip()
    t = re.sub(r"^```(?:json)?\s*", "", t)
    t = re.sub(r"\s*```$", "", t)
    start, end = t.find("{"), t.rfind("}")
    if start < 0 or end <= start:
        raise BadJSON("в ответе нет JSON-объекта")
    try:
        data = json.loads(t[start:end + 1])
    except Exception as e:
        raise BadJSON(f"JSON не парсится: {e}") from e
    if not isinstance(data, dict):
        raise BadJSON("JSON не объект")  # pragma: no cover  # CHAR-FIND-2
    return data