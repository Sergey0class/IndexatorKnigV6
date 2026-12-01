# -*- coding: utf-8 -*-
"""Protocol: клиент Kaggle-шлюза (OCR/VLM).

Используется application.index_book. Реализация —
infra/ai/gateway_http.py::GatewayClient.

Методы:
  health() -> {"ok": bool, "msg": str}
  encode_image(path) -> base64 (resize до max_side, JPEG quality)
  ocr(image_b64, prompt, doc_type, mode, profile, page_id, book) ->
    v2.1: {"ok": True, "card": {...}, "elapsed_s": float?}
    v1:   {"ok": True, "text": str, "elapsed_s": float?}
    бросит RuntimeError при ошибке шлюза
"""
from __future__ import annotations

from pathlib import Path
from typing import Protocol, runtime_checkable


@runtime_checkable
class GatewayClientProtocol(Protocol):
    def health(self) -> dict: ...
    def encode_image(self, image_path: Path) -> str: ...
    def ocr(self, image_b64: str, prompt: str, doc_type: str = "",
            mode: str = "", profile: dict | None = None,
            page_id: str = "", book: str = "") -> dict: ...