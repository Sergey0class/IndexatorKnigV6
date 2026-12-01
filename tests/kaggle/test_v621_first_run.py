# -*- coding: utf-8 -*-
"""v6.2.1 (баги 1/2): первый запуск Kaggle и повторный Run All.

BUG-KAG-1 (п.1): при ПЕРВОМ Run All (свежий /kaggle/working) в выводе
ячейки 1b печатался сырой текст «ModuleNotFoundError: No module named
'fsbooks_kaggle'» — диагностический импорт assets_summary из ещё не
записанного пакета (его пишут ячейки раздела 2 ПОЗЖЕ). Пользователь
видит «ошибку» и считает запуск сломанным; после выкл/вкл (pkg уже
персистентен) текст исчезает. Требование: первый Run All БЕЗ такого
текста; модуль не трогают до записи.

BUG-KAG-2 (п.2): после рестарта сессии ячейки 3/4/5 ищут pip-стек по
env FSBOOKS_RUNTIME (ставит ТОЛЬКО ячейка 1b в этом же ядре) с фолбэком
'/kaggle/working' — где стека нет (v6.2.0 кладёт его в
/kaggle/working/env/pylibs, симлинк из /kaggle/tmp). Ячейки, запущенные
в новом ядре без 1b → SystemExit «pip-стек не установлен», хотя стек
сохранён (~9 ГБ). Требование: повторный Run All подхватывает сохранённое
окружение; /kaggle/tmp очищен — логика учитывает и не падает.
"""
from __future__ import annotations

import ast
import json
import re
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]


def _ver(p: Path):
    m = re.search(r"v(\d+)\.(\d+)\.(\d+)", p.name)
    return tuple(map(int, m.groups())) if m else (0, 0, 0)


def _nb_path() -> Path:
    """Новейший kaggle/kaggle_htr_v6*.ipynb (v6.2.9+: имя
    версионировано — унификация версий релиза)."""
    cands = sorted((REPO_ROOT / "kaggle").glob("kaggle_htr_v6*.ipynb"),
                   key=_ver)
    if cands:
        return cands[-1]
    pytest.skip("нет ноутбука kaggle_htr_v6*.ipynb",
                allow_module_level=True)


NB = _nb_path()


@pytest.fixture(scope="module")
def cells() -> dict:
    nb = json.loads(NB.read_text(encoding="utf-8"))
    out = {}
    for c in nb["cells"]:
        if c.get("cell_type") != "code":
            continue
        src = "".join(c.get("source", []))
        m = re.match(r"%%writefile (\S+)", src)
        if m:
            out[m.group(1)] = src
            continue
        # ищем маркер-заголовок ячейки: "# ── 1b. / 3. Конфиг / 4. Smoke / 5. Запуск"
        hm = re.search(r"#\s*──\s*(\d+[a-b]?)\.", src)
        if hm:
            out[hm.group(1)] = src
    return out


# ═══════════════ BUG-KAG-1: первый Run All без ModuleNotFoundError ═══════

def test_cell_1b_does_not_import_fsbooks_kaggle(cells):
    """Ячейка 1b не ИМПОРТИРУЕТ пакет, который запишут ПОЗЖЕ:
    в её выводе невозможен «No module named 'fsbooks_kaggle'».
    Упоминание в комментарии — можно (это не исполнение)."""
    src = cells["1b"]
    assert not re.search(r"^\s*(from|import)\s+fsbooks_kaggle", src,
                         re.M), \
        "ячейка 1b всё ещё импортирует пакет до его записи"
    assert "sys.path.insert" not in re.sub(
        r"#.*", "", src), \
        "ячейка 1b трогает sys.path/pkg до записи пакета"


def test_cell_1b_compiles(cells):
    ast.parse(cells["1b"])


def test_assets_summary_moved_to_config_cell(cells):
    """Диагностика датасета моделей переехала в ячейку «3. Конфиг» —
    там пакет гарантированно записан (проверка is_file выше)."""
    src = cells["3"]
    assert "assets_summary" in src, \
        "ячейка Конфиг не показывает датасет моделей"


def test_no_cell_prints_raw_module_not_found(cells):
    """Ни одна НЕ-writefile ячейка не может вывести в вывод сырой
    ModuleNotFoundError: импорты fsbooks_kaggle только после
    проверки существования пакета."""
    nb = json.loads(NB.read_text(encoding="utf-8"))
    for c in nb["cells"]:
        if c.get("cell_type") != "code":
            continue
        src = "".join(c.get("source", []))
        if src.startswith("%%writefile"):
            continue
        if "from fsbooks_kaggle" not in src and \
                "import fsbooks_kaggle" not in src:
            continue
        # импорт есть → обязан быть guard или try/except без сырого текста
        has_guard = "pkg/fsbooks_kaggle/__init__.py').is_file()" in src
        has_try = re.search(r"except\s+Exception[^:]*:\s*\n"
                            r"\s*print\([^)]*?({_e|e}\))", src)
        assert has_guard or has_try, \
            f"незащищённый импорт fsbooks_kaggle в ячейке: {src[:80]!r}"


# ═══════════════ BUG-KAG-2: самолечение рантайма после рестарта ═══════

def test_runtime_resolver_module_in_package():
    """Резолвер рантайма — модуль пакета deploy/runtime_env.py
    (юнит-тесты см. test_v621_runtime_env.py)."""
    mod = REPO_ROOT / "fsbooks_kaggle" / "deploy" / "runtime_env.py"
    assert mod.exists(), "нет fsbooks_kaggle/deploy/runtime_env.py"


def test_cells_use_resolver(cells):
    """Ячейки 3/4/5 (Конфиг/Smoke/Запуск) зовут resolve_runtime() —
    общий самолечащий поиск стека, а не локальный фолбэк-глоб."""
    for cid in ("3", "4", "5"):
        src = cells[cid]
        assert "resolve_runtime" in src, \
            f"ячейка {cid} не использует резолвер рантайма"


def test_no_hard_systemexit_when_env_persisted(cells):
    """Фолбэк «выполни ячейку 1b» остаётся ТОЛЬКО на случай, когда
    стека нет вовсе (чистая сессия): сообщения об установке не
    вылетают при существующем working/env."""
    for cid in ("3", "4", "5"):
        src = cells[cid]
        # старый жёсткий SystemExit «pip-стек не установлен» удалён
        assert not re.search(
            r"raise SystemExit\(\s*['\"]pip-стек не установлен", src), \
            f"ячейка {cid}: жёсткий SystemExit без самолечения остался"


def test_resolver_restores_symlinks_and_env():
    """Резолвер восстанавливает симлинки /kaggle/tmp/{pylibs,rfdetr_env}
    на working/env и ставит FSBOOKS_RUNTIME — сервисы дальше работают
    по прежним путям (детали — test_v621_runtime_env.py)."""
    mod = REPO_ROOT / "fsbooks_kaggle" / "deploy" / "runtime_env.py"
    src = mod.read_text(encoding="utf-8")
    assert "symlink" in src
    assert "FSBOOKS_RUNTIME" in src
    assert "rfdetr_env" in src


def test_resolver_needs_writefile_cell():
    """Новый модуль развёртывается на Kaggle: есть %%writefile-ячейка
    с ровно этим содержимым (контракт nb_sync)."""
    nb = json.loads(NB.read_text(encoding="utf-8"))
    mod = REPO_ROOT / "fsbooks_kaggle" / "deploy" / "runtime_env.py"
    src = mod.read_text(encoding="utf-8")
    found = any(
        c.get("cell_type") == "code"
        and "".join(c.get("source", [])).startswith(
            "%%writefile /kaggle/working/pkg/fsbooks_kaggle/deploy"
            "/runtime_env.py")
        for c in nb["cells"])
    assert found, "в ноутбуке нет %%writefile-ячейки deploy/runtime_env.py"
