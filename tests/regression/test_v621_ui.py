# -*- coding: utf-8 -*-
"""v6.2.1: UI-регрессии по новым багам 3/5/6 (аудит 2026-11-15).

BUG-LEAK-3 (п.3): открытая в «Поиске» страница книги «живёт» во всех
разделах. v6.2.0 вынес #page_card из вкладок (BUG-OPEN-1) — теперь он
виден в «Книги», «Индексация», «Настройки», «Логи». Требование:
просмотрщик привязан к разделу-владельцу, при переключении скрывается,
при возврате восстанавливается.

BUG-HL-5 (п.5): «куча квадратов, выделяют всё подряд или мимо текста».
Причина: renderPageOverlay рисовал .lbox (с рамкой!) на КАЖДУЮ строку,
а совпадения — только строкой. Требование: боксы ТОЛЬКО по вхождениям
искомого слова, пословно, точно на слове.

BUG-REC-6 (п.6): панель «Записи» справа от картинки бесполезна — все
слова без структуры, не кликабельно. Требование: в панели — только
вхождения искомого слова, клик подсвечивает/скроллит свой квадратик.
"""
from __future__ import annotations

import re
from html.parser import HTMLParser
from pathlib import Path

import pytest

WEB = Path(__file__).resolve().parents[2] / "web"
INDEX_HTML = (WEB / "index.html").read_text(encoding="utf-8")
APP_JS = (WEB / "app.js").read_text(encoding="utf-8")
STYLE_CSS = (WEB / "style.css").read_text(encoding="utf-8")


class _Node:
    __slots__ = ("tag", "attrs", "parent")

    def __init__(self, tag, attrs, parent):
        self.tag = tag
        self.attrs = {k: v or "" for k, v in attrs}
        self.parent = parent


class _Dom(HTMLParser):
    def __init__(self):
        super().__init__()
        self.nodes: list[_Node] = []
        self._stack: list[_Node] = [None]

    def handle_starttag(self, tag, attrs):
        n = _Node(tag, attrs, self._stack[-1])
        self.nodes.append(n)
        self._stack.append(n)

    def handle_endtag(self, tag):
        self._stack.pop()

    def by_id(self, ident):
        return next((n for n in self.nodes
                     if n.attrs.get("id") == ident), None)

    def parent_chain(self, node):
        while node.parent is not None:
            yield node.parent
            node = node.parent


@pytest.fixture(scope="module")
def dom():
    d = _Dom()
    d.feed(INDEX_HTML)
    return d


# ═══════════════ BUG-LEAK-3: просмотрщик привязан к разделу ═══════════════

def test_viewer_has_owner_tab_state():
    """Просмотрщик знает раздел, в котором открыт (PAGE_OWNER_TAB)."""
    assert "PAGE_OWNER_TAB" in APP_JS, \
        "нет переменной-владельца раздела у просмотрщика"


def test_open_viewer_records_owner_tab():
    """openPageViewer фиксирует активный раздел как владельца."""
    m = re.search(r"async function openPageViewer[\s\S]{0,4000}?"
                   r"PAGE_OWNER_TAB\s*=", APP_JS)
    assert m, "openPageViewer не запоминает раздел-владелец"


def test_tab_switch_hides_viewer_of_other_tab():
    """Переключение вкладки скрывает просмотрщик чужого раздела,
    возврат в раздел-владелец восстанавливает его.
    v6.3.3 (FIX-D3): переключение вынесено в activateTab (восстановление
    вкладки после F5 через localStorage) — проверяем связку
    «обработчик → activateTab → syncPageCardVisibility»."""
    m = re.search(r'\$\("#tabs"\)\.addEventListener\("click"'
                  r"[\s\S]*?\}\);", APP_JS)
    assert m, "нет обработчика переключения вкладок"
    body = m.group(0)
    assert "activateTab" in body, \
        "переключение вкладок не зовёт activateTab"
    m2 = re.search(r"function activateTab\([^)]*\)\s*\{"
                   r"([\s\S]*?)\n\}", APP_JS)
    assert m2, "нет функции activateTab"
    assert "syncPageCardVisibility" in m2.group(1), \
        "activateTab не синхронизирует видимость просмотрщика"
    # v6.3.3 (FIX-D3): вкладка сохраняется в localStorage
    assert 'localStorage.setItem(TAB_STORAGE_KEY, tab)' in m2.group(1), \
        "активная вкладка не сохраняется (F5 сбрасывает раздел)"


def test_sync_page_card_visibility_function_exists():
    """Функция синхронизации: чужой раздел → скрыт; свой → восстановлен."""
    m = re.search(r"function syncPageCardVisibility\(([^)]*)\)\s*\{"
                  r"([\s\S]*?)\n\}", APP_JS)
    assert m, "функция syncPageCardVisibility не найдена"
    body = m.group(2)
    assert 'classList.add("hide")' in body
    assert 'classList.remove("hide")' in body
    # восстановление — только если просмотрщик реально открыт (PAGE_DATA)
    assert "PAGE_DATA" in body


# ═══════════════ BUG-HL-5: точная подсветка искомого слова ═══════════════

def test_overlay_no_boxes_for_every_line():
    """Оверлей больше НЕ рисует рамку на каждую строку страницы:
    боксы только по вхождениям поиска (функция строит их из хитов)."""
    m = re.search(r"function renderPageOverlay\([^)]*\)\s*\{"
                  r"([\s\S]*?)\n\}", APP_JS)
    assert m, "renderPageOverlay не найдена"
    body = m.group(1)
    assert ".map" in body
    # старый код: (lines||[]).filter(okBox).map(...) — рамка на каждую строку
    assert not re.search(r"\(lines\s*\|\|\s*\[\]\)\s*\.\s*filter"
                         r"[\s\S]*?\.map\(\s*\(l\)\s*=>", body), \
        "оверлей всё ещё рисует боксы по ВСЕМ строкам"


def test_word_box_geometry_function():
    """Геометрия пословного бокса вынесена в чистую функцию — её гоняет
    node-тест (см. test_v621_word_boxes_js.py) на точные координаты."""
    m = re.search(r"function computeWordBox\(([^)]*)\)\s*\{", APP_JS)
    assert m, "нет функции геометрии пословного бокса"
    args = m.group(1)
    for needed in ("bbox", "text", "s", "e"):
        assert needed in args, f"computeWordBox: нет параметра {needed}"


def test_occurrences_used_for_overlay():
    """Оверлей/панель работают со структурой вхождений PAGE_OCC
    (полученной из hits с s/e), а не со старыми line-хитами напрямую."""
    assert "PAGE_OCC" in APP_JS, "нет структуры вхождений PAGE_OCC"


def test_css_wordbox_and_no_default_lbox_border():
    """CSS: класс пословного бокса .wbox есть; .lbox больше не имеет
    постоянной синей рамки/заливки (рамки только у хитов)."""
    assert ".wbox" in STYLE_CSS, "нет CSS-класса .wbox"
    m = re.search(r"\.lbox\s*\{[^}]*\}", STYLE_CSS)
    if m:  # если класс остался (фолбэк) — без визуального шума по умолчанию
        body = m.group(0)
        assert "border:1.5px" not in body and "border: 1.5px" not in body, \
            ".lbox всё ещё рисует рамку по умолчанию для каждой строки"


def test_match_colors_kept():
    """Цвета по термам сохранены (легенда + цвета боксов вхождений)."""
    assert ".wbox.match.c0" in STYLE_CSS or ".wbox.c0" in STYLE_CSS, \
        "цветовая подсветка вхождений исчезла"
    assert ".hl-chip.c0" in STYLE_CSS, "легенда термов исчезла"


# ═══════════════ BUG-REC-6: панель «Записи» — только искомое ═══════════════

def test_records_panel_replaced_with_occurrences():
    """Панель viewer'а показывает вхождения искомого, а не все записи:
    renderPageRecords заменён на renderOccurrences."""
    assert "renderOccurrences" in APP_JS, \
        "нет функции отрисовки вхождений для панели"
    assert not re.search(r"renderPageRecords\(\s*d\s*\.\s*records",
                         APP_JS), \
        "панель всё ещё вываливает все записи страницы"


def test_occurrences_clickable_to_boxes():
    """Клик по вхождению в панели подсвечивает СВОЙ квадратик и
    скроллит к нему (data-occ ↔ box)."""
    m = re.search(r'\$\("#page_records"\)\.addEventListener\("click"'
                  r"[\s\S]*?\}\);", APP_JS)
    assert m, "панель вхождений не обрабатывает клики"
    body = m.group(0)
    assert "data-occ" in body, "нет связи вхождение ↔ квадратик"
    assert "scrollIntoView" in body, "клик не скроллит к квадратику"
    assert 'classList' in body and '"hl"' in body, \
        "клик не подсвечивает квадратик"


def test_occurrence_panel_hint_when_no_search():
    """Без поиска (просмотрщик открыт вне контекста поиска) — панель
    честно подсказывает, а не показывает мусор."""
    m = re.search(r"function renderOccurrences\([^)]*\)\s*\{"
                  r"([\s\S]*?)\n\}", APP_JS)
    assert m
    body = m.group(1)
    assert "запусти поиск" in body, "нет подсказки для пустой панели"


def test_records_brief_still_available_for_legacy_detail():
    """Старый fallback-просмотр (detail_card) не пострадал:
    renderRecordsBrief остаётся для страниц без hit-контекста."""
    assert "renderRecordsBrief" in APP_JS


# ═══════════════ Доп-аудит: другие утечки состояния между вкладками ═══════

def test_only_page_card_lives_outside_tabs(dom):
    """Вне секций вкладок живёт ТОЛЬКО просмотрщик (у него теперь
    синхронизация видимости); остальные карточки — в своих вкладках."""
    tabs_root = dom.by_id("tab-books")
    outside = [n for n in dom.nodes
               if n.tag == "section" and n.attrs.get("id")
               and not n.attrs["id"].startswith("tab-")
               and n.attrs.get("id") != "page_card"]
    assert outside == [], \
        f"внеладочные секции-утечки: {[n.attrs['id'] for n in outside]}"


def test_detail_card_stays_inside_search_tab(dom):
    """detail_card (фолбэк-просмотр) остаётся внутри tab-search —
    не протекает в другие разделы."""
    node = dom.by_id("detail_card")
    assert node is not None
    chain = {n.attrs.get("id") for n in dom.parent_chain(node)}
    assert "tab-search" in chain
