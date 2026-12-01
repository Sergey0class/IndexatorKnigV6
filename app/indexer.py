# -*- coding: utf-8 -*-
"""Совместимость: app.indexer.* -> fsbooks.* (Phase 3c).

Публичный API 1:1 с прежним app/indexer.py:
  BadJSON, parse_model_json   (domain/model_json)
  expand_ranges               (domain/ranges)
  GatewayClient               (infra/ai/gateway_http)
  IndexJob — адаптер: db (Database или FakeDB) -> коллбэки для нового IndexJob
"""
from __future__ import annotations

from pathlib import Path

from fsbooks.application.index_book import IndexJob as _NewIndexJob
from fsbooks.domain.model_json import BadJSON, extract_json
from fsbooks.infra.ai.gateway_http import GatewayClient

__all__ = ["BadJSON", "parse_model_json", "expand_ranges",
           "GatewayClient", "IndexJob"]


def parse_model_json(text: str) -> dict:
    """Старое имя для extract_json (для совместимости)."""
    return extract_json(text)


def expand_ranges(spec: str, pages: list[dict]) -> list[str]:
    from fsbooks.domain.ranges import expand_ranges as _expand
    return _expand(spec, pages)


class IndexJob(_NewIndexJob):
    """Фасад: превращает db (Database или FakeDB) в коллбэки для нового IndexJob.

    db должен иметь: book_pages(book_id) -> list[dict],
                     book_id_by_folder(folder) -> int | None,
                     upsert_card(book_id, page_id, card),
                     books_dir: Path.
    """

    def __init__(self, db, books: list[dict], client: GatewayClient, cfg: dict,
                 mode: str, ranges: str, stop_event,
                 ai_mode: str = "", on_finish=None):
        super().__init__(
            books_dir=db.books_dir,
            books=books,
            client=client,
            cfg=cfg,
            mode=mode,
            ranges=ranges,
            stop_event=stop_event,
            pages_fn=db.book_pages,
            book_id_by_folder=db.book_id_by_folder,
            save_card=db.upsert_card,
            ai_mode=ai_mode,
            on_finish=on_finish,
        )