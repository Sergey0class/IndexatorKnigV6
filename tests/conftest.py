"""Общий bootstrap тестов.

Phase 0: импорты — из app.* (текущий пакет).
Phase 2: пути сменятся на fsbooks.* — правка ТОЛЬКО здесь и в импортах тестов
(переквалификация char → contract, см. PLAN.md §5).
"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import pytest


@pytest.fixture()
def tmp_db(tmp_path: Path):
    """Свежая SQLite-база в tmp, БЕЗ чтения config.yaml (set_variants({}))."""
    from app.db import Database
    from app.normalize import set_variants

    set_variants({})
    db = Database(tmp_path / "data")
    yield db
    db.close()