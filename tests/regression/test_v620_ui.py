# -*- coding: utf-8 -*-
"""v6.2.0 (аудит 2026-11-15): UI-регрессии боевого архива fsbooks-backend.

BUG-OPEN-1 (фатальный, п.1 ТЗ): кнопка «с подсветкой ↗» в выдаче поиска
не открывала страницу. Первопричина (воспроизведена разбором DOM):
просмотрщик #page_card жил ВНУТРИ вкладки «Проверка» (#tab-review),
вкладки переключаются классом .tab/.active (.tab{display:none}) —
openPageViewer снимал .hide с карточки, но она оставалась в СКРЫТОЙ
секции. Пользователь не видел НИЧЕГО. Требование ТЗ: кнопка называется
«открыть» и РЕАЛЬНО разворачивает страницу → просмотрщик обязан быть
видим из любой вкладки (прямой ребёнок <main>).

UI-REM-1 (п.3 ТЗ): раздел «Проверка» удалён полностью — ни вкладки,
ни секции, ни JS-логики, ни роутов (см. test_v620_review_removed.py).

UI-SLICE-1 (п.6 ТЗ): кнопка «✂ Нарезать» удалена — нарезка происходит
автоматически при скачивании/добавлении (см. test_v620_auto_prepare.py);
«✂ заново» (принудительная перенарезка) остаётся как аварийный путь.

UI-UP-1 (п.7 ТЗ): форма ручного добавления книги через сайт (файлы+имя)
— см. test_v620_upload.py; здесь — присутствие формы в DOM и обработчика.
"""
from __future__ import annotations

import re
from html.parser import HTMLParser
from pathlib import Path

import pytest

WEB = Path(__file__).resolve().parents[2] / "web"
INDEX_HTML = (WEB / "index.html").read_text(encoding="utf-8")
APP_JS = (WEB / "app.js").read_text(encoding="utf-8")


# ────────────────────────── DOM-дерево (html.parser) ──────────────────────

class _Node:
    __slots__ = ("tag", "attrs", "parent")

    def __init__(self, tag, attrs, parent):
        self.tag = tag
        self.attrs = {k: v or "" for k, v in attrs}
        self.parent = parent

    def id(self) -> str:
        return self.attrs.get("id", "")


class _Dom(HTMLParser):
    """Мини-DOM: теги с атрибутами и родителями (без текста)."""

    def __init__(self):
        super().__init__()
        self.nodes: list[_Node] = []
        self._stack: list[_Node] = [None]

    def handle_starttag(self, tag, attrs):
        node = _Node(tag, attrs, self._stack[-1])
        self.nodes.append(node)
        if tag not in ("img", "input", "br", "meta", "link", "hr"):
            self._stack.append(node)

    def handle_endtag(self, tag):
        if len(self._stack) > 1:
            self._stack.pop()

    def by_id(self, node_id: str) -> _Node | None:
        return next((n for n in self.nodes if n.id() == node_id), None)

    def ancestors(self, node: _Node) -> list[_Node]:
        out, cur = [], node.parent
        while cur is not None:
            out.append(cur)
            cur = cur.parent
        return out


@pytest.fixture(scope="module")
def dom() -> _Dom:
    d = _Dom()
    d.feed(INDEX_HTML)
    return d


# ═════════════════════ BUG-OPEN-1: кнопка «открыть» ════════════════════════

def test_search_result_button_is_open_not_broken():
    """В строке выдачи — кнопка «открыть» (не «с подсветкой ↗»)."""
    # захват: от отрисовки выдачи до её .join("") — тело шаблона строки.
    # (Регекс [\s\S]*?\.innerHTML обрывался на САМОМ .innerHTML — нулевой
    # захват — и никогда не видел тело шаблона; исправлено в v6.2.0.)
    m = re.search(r"\$\(\"#results_tbody\"\)\.innerHTML = r\.rows\.map"
                  r"\(\(row\) => \{[\s\S]*?\}\)\.join", APP_JS)
    assert m, "в app.js не найден шаблон выдачи результатов"
    tpl = m.group(0)
    assert "открыть" in tpl, "кнопка выдачи не называется «открыть»"
    assert "с подсветкой" not in tpl, \
        "старая сломанная кнопка «с подсветкой ↗» ещё в шаблоне"


def test_page_viewer_not_nested_in_hidden_tab(dom):
    """Фатальный баг: #page_card внутри #tab-review — при активной вкладке
    «Поиск» просмотрщик физически невидим (display:none у секции).
    Требование: #page_card — прямой ребёнок <main> (виден из любой вкладки)."""
    pc = dom.by_id("page_card")
    assert pc is not None, "просмотрщик #page_card исчез вовсе"
    ancestors = dom.ancestors(pc)
    tabs = [a for a in ancestors
            if a.attrs.get("id", "").startswith("tab-")
            or "tab" in (a.attrs.get("class") or "")]
    assert not tabs, \
        ("просмотрщик вложен во вкладку (скрыт для остальных вкладок); "
         f"предки-вкладки: {[a.attrs for a in tabs]}")
    assert pc.parent is not None and pc.parent.tag == "main", \
        "#page_card должен быть прямым ребёнком <main>"


def test_page_viewer_keeps_search_highlight(dom):
    """Функциональность подсветки найденного сохранена: overlay, легенда
    термов и цветные классы остаются (кнопку переименовали, фичу — нет).
    v6.2.1: подсветка стала ПОСЛОВНОЙ — .lbox.match.cN → .wbox.cN
    (баги 5/6 нового списка), hitsByLine → occurrencesFromHits."""
    assert dom.by_id("page_overlay") is not None
    assert dom.by_id("page_lines") is not None
    assert "occurrencesFromHits" in APP_JS and "PAGE_OCC" in APP_JS
    css = (WEB / "style.css").read_text(encoding="utf-8")
    assert ".wbox.c0" in css, "цветная подсветка найденного удалена"


def test_results_click_opens_viewer_chain():
    """Цепочка клика: обработчик #results_tbody вызывает openPageViewer
    (API-звено GET /api/page/{book}/{page} покрыто в test_v620_search_*)."""
    m = re.search(r"\$\(\"#results_tbody\"\)\.addEventListener\(\"click\""
                  r"[\s\S]*?\}\);", APP_JS)
    assert m, "нет обработчика клика по выдаче"
    body = m.group(0)
    assert "openPageViewer" in body
    # просмотрщик открывается и БЕЗ hit-данных поиска (обычный «открыть»)
    m2 = re.search(r"async function openPageViewer\([\s\S]*?\{", APP_JS)
    assert m2, "openPageViewer не найден"
    head = m2.group(0)
    assert "hits" in head and "terms" in head, \
        "подпись openPageViewer потеряла параметры подсветки"


# ═════════════════════ UI-REM-1: «Проверка» удалена ═══════════════════════

def test_no_review_tab_in_dom(dom):
    """Ни вкладки, ни секции «Проверка»."""
    assert dom.by_id("tab-review") is None, "секция #tab-review осталась"
    assert 'data-tab="review"' not in INDEX_HTML, "кнопка вкладки осталась"
    buttons = [n for n in dom.nodes if n.tag == "button"
               and n.attrs.get("data-tab")]
    tabs = sorted(n.attrs["data-tab"] for n in buttons)
    assert tabs == ["books", "index", "logs", "search", "settings"], tabs


def test_no_review_logic_in_js():
    """JS не тянет удалённые элементы/роуты «Проверки»."""
    for token in ("#rev_book", "#rev_status", "#rev_kind", "#review_tbody",
                  "loadReview", "REVIEW_ROWS", "/api/review",
                  "resolveCurrentPage", "#pg_done", "#pg_skip"):
        assert token not in APP_JS, f"в app.js осталась логика проверки: {token}"


def test_state_has_no_review_counts():
    """Клиент не читает счётчики проверки из /api/state."""
    assert "STATE.review" not in APP_JS
    assert "rv.open" not in APP_JS


# ═════════════════════ UI-SLICE-1: автонарезка ════════════════════════════

def test_books_table_no_manual_slice_button():
    """Кнопки «✂ Нарезать» больше нет — нарезка автоматическая
    (при скачивании/добавлении). «✂ заново» — аварийная перенарезка,
    остаётся."""
    m = re.search(r"function renderBooks\(\)[\s\S]*?tb\.innerHTML",
                  APP_JS)
    assert m, "renderBooks не найден"
    tpl = m.group(0)
    assert 'data-act="prep"' not in tpl, \
        "кнопка «✂ Нарезать» осталась в таблице книг"
    assert 'data-act="prepforce"' in tpl, \
        "аварийная перенарезка «заново» пропала (она нужна)"
    # подсказка под таблицей не обещает ручную нарезку
    assert "Жми «Нарезать»" not in INDEX_HTML


# ═════════════════════ UI-UP-1: форма загрузки книги ══════════════════════

def test_upload_form_present(dom):
    """Форма ручного добавления: имя/год/тип + input file (multiple)."""
    assert dom.by_id("book_upload_name") is not None, "нет поля названия"
    assert dom.by_id("book_upload_year") is not None, "нет поля года"
    assert dom.by_id("book_upload_type") is not None, "нет выбора типа"
    assert dom.by_id("book_upload_files") is not None, "нет поля файлов"
    inp = dom.by_id("book_upload_files")
    assert "multiple" in inp.attrs, \
        "выбор нескольких файлов не заявлен (multiple)"


def test_upload_form_handler_wired():
    """Кнопка отправляет multipart на /api/books/upload и обновляет список."""
    assert "/api/books/upload" in APP_JS
    # захват до конца обработчика: \n}); на колонке 0 (конец стрелочной
    # функции) — ранние \}); ВНУТРИ тела не обрывают захват
    m = re.search(r"\$\(\"#btn_book_upload\"\)\.addEventListener"
                  r"\(\"click\", async \(\) => \{[\s\S]*?\n\}\);", APP_JS)
    assert m, "нет обработчика кнопки загрузки"
    body = m.group(0)
    assert "FormData" in body, "загрузка идёт не multipart-формой"
    assert "refreshState" in body, "список книг не обновляется после загрузки"
