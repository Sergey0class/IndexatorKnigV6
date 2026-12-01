# -*- coding: utf-8 -*-
"""Пакет fsbooks_kaggle самодостаточен: на Kaggle НЕТ пакета fsbooks.

Горячий фикс 4.0.1 (инцидент 2026-11-09, logs/vlm.log): structurer_logic
импортировал fsbooks.domain.model_json абсолютным импортом — VLM-сервис
падал на старте с ModuleNotFoundError, шлюз оставался без backends.vlm и
ячейка «Запуск» не доходила до туннеля.

Два стража:
  1) статический — AST-скан всех исходников пакета на абсолютные импорты
     fsbooks (ловит и будущие правки);
  2) живой — импорт structurer в подпроцессе с заблокированным fsbooks
     (ровно условие /kaggle/working/pkg).
"""
from __future__ import annotations

import ast
import subprocess
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
PKG_DIR = REPO / "fsbooks_kaggle"


def _absolute_fsbooks_imports(src: str) -> list[str]:
    """Абсолютные импорты fsbooks/fsbooks.* из исходника (не relative)."""
    out: list[str] = []
    for node in ast.walk(ast.parse(src)):
        if isinstance(node, ast.Import):
            for a in node.names:
                if a.name == "fsbooks" or a.name.startswith("fsbooks."):
                    out.append(f"import {a.name}")
        elif isinstance(node, ast.ImportFrom):
            mod = node.module or ""
            if (node.level == 0
                    and (mod == "fsbooks" or mod.startswith("fsbooks."))):
                out.append(f"from {mod} import …")
    return out


@pytest.mark.char
def test_no_absolute_fsbooks_imports():
    """Ни один модуль пакета не тянет бекендовый fsbooks сверху."""
    offenders: dict[str, list[str]] = {}
    for p in sorted(PKG_DIR.rglob("*.py")):
        if p.name.endswith(".orig"):
            continue
        bad = _absolute_fsbooks_imports(p.read_text(encoding="utf-8"))
        if bad:
            offenders[str(p.relative_to(PKG_DIR))] = bad
    assert not offenders, f"импорт fsbooks в пакете: {offenders}"


@pytest.mark.char
def test_structurer_importable_without_fsbooks():
    """Живой инцидент: structurer поднимается при sys.modules['fsbooks']=None.

    sys.modules[name] = None заставляет import fsbooks.* упасть с
    ImportError — имитация /kaggle/working/pkg, где fsbooks отсутствует.
    """
    code = (
        "import sys\n"
        "sys.modules['fsbooks'] = None\n"
        "import fsbooks_kaggle.services.structurer as s\n"
        "from fsbooks_kaggle.services.structurer_logic import (\n"
        "    BadJSON, extract_json)\n"
        "assert extract_json('```json\\n{\"a\": 1}\\n```') == {'a': 1}\n"
        "try:\n"
        "    extract_json('мусор')\n"
        "    raise SystemExit('BadJSON не поднялся')\n"
        "except BadJSON:\n"
        "    pass\n"
        "assert callable(s.build_prompt) and callable(s.validate_records)\n"
        "from fsbooks_kaggle import VERSION\n"
        "from fsbooks_kaggle.config import CONFIG_VERSION\n"
        "assert VERSION == CONFIG_VERSION, (VERSION, CONFIG_VERSION)\n"
        "print('standalone-ok')\n"
    )
    r = subprocess.run([sys.executable, "-c", code], cwd=REPO,
                       capture_output=True, text=True, timeout=180)
    assert r.returncode == 0 and "standalone-ok" in r.stdout, (
        f"rc={r.returncode}\nstdout={r.stdout[-600:]}\n"
        f"stderr={r.stderr[-1000:]}")