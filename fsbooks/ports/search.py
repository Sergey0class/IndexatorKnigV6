# -*- coding: utf-8 -*-
"""Protocol: RAM-индекс страниц для поиска.

Один экземпляр на процесс; пересобирается по флагу dirty после ингеста
(application.ingest_card ставит mark_dirty через on_finish-хук).

Смысл: избежать JOIN persons/places/years_v на каждый запрос. Цена —
RAM (~5 КБ/страница, личный архив — приемлемо; FS-OPT-006 в TASKS_4).
"""
from __future__ import annotations

from typing import Protocol, runtime_checkable


@runtime_checkable
class SearchIndexPort(Protocol):
    @property
    def dirty(self) -> bool: ...

    def mark_dirty(self) -> None: ...

    def reload_if_needed(self, force: bool = False) -> None: ...

    def entries(self) -> list[dict]:
        """Список страниц с persons/places/years/transcription — как в
        app.search.SearchIndex._entries."""