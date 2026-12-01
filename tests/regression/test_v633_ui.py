# -*- coding: utf-8 -*-
"""v6.3.3 (FIX-D): живые счётчики UI + вкладка после F5.

Журнал багов 2026-11-20, п.2/п.3: счётчики «страниц/проиндексировано/
скачано» в разделах «Индексация»/«Поиск» висели до F5 (рендер строился
один раз по списку id), активная вкладка сбрасывалась на «Книги и
скачивание». Здесь: подписи рендеров включают счётчики, галочки
переживают перерисовку, вкладка хранится в localStorage, а /api/state
подмешивает живой прогресс скачивания (БД молчит при живых задачах).
"""
from __future__ import annotations

import re
from pathlib import Path

APP_JS = (Path(__file__).resolve().parents[2]
          / "web" / "app.js").read_text(encoding="utf-8")


def _fn_body(name: str) -> str:
    m = re.search(rf"function {name}\([^)]*\)\s*\{{([\s\S]*?)\n\}}",
                  APP_JS)
    assert m, f"нет функции {name}"
    return m.group(1)


# ───────────────── D1: счётчики в подписи рендеров ──────────────────────

def test_render_index_books_signature_has_counters():
    """Подпись index_books включает pages/cards_ok/images_ok — список
    перерисовывается при изменении счётчиков (раньше — только по id)."""
    body = _fn_body("renderIndexBooks")
    assert "b.pages" in body and "b.cards_ok" in body, body
    assert "b.images_ok" in body, body
    # галочки переживают перерисовку
    assert ".idx_book:checked" in body, "галочки не сохраняются"
    assert "checked.has(b.id)" in body, "галочки не восстанавливаются"


def test_render_search_books_signature_has_counters():
    body = _fn_body("renderSearchBooks")
    assert "b.cards_ok" in body, body
    assert ".srch_book:checked" in body, "галочки не сохраняются"


# ───────────────── D3: вкладка переживает F5 ────────────────────────────

def test_active_tab_persisted_in_local_storage():
    body = _fn_body("activateTab")
    assert 'localStorage.setItem(TAB_STORAGE_KEY, tab)' in body, body


def test_tab_restored_on_load():
    """При загрузке сохранённая вкладка активируется (F5 не сбрасывает)."""
    m = re.search(r"const savedTab = localStorage\.getItem\(TAB_STORAGE_KEY\)"
                  r"[\s\S]*?activateTab\(savedTab", APP_JS)
    assert m, "нет восстановления вкладки при загрузке"


# ───────────────── C4: подсказка диапазона с числом образов ─────────────

def test_dlrange_prompt_shows_image_count():
    """Диапазон скачивания: в подсказке — сколько всего образов в книге
    (инцидент «68 вместо 688» стал бы виден сразу)."""
    assert "В книге образов:" in APP_JS
    assert "bk.image_count" in APP_JS


# ───────────────── D2: /api/state подмешивает прогресс ──────────────────

def test_api_state_overlays_live_download_progress():
    """При живой задаче скачивания счётчики книг — из статуса задачи
    (job.n/job.count), а не из молчащей БД. Проверяем исходник: оверлей
    берёт max(БД, задача) только для running download."""
    src = (Path(__file__).resolve().parents[2]
           / "app" / "main.py").read_text(encoding="utf-8")
    assert 'job.get("kind") == "download"' in src
    assert 'job.get("state") == "running"' in src
    assert "max(images, int(job.get(\"count\") or 0))" in src
    assert "max(images_ok, int(job.get(\"n\") or 0))" in src
