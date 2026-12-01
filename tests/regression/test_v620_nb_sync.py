# -*- coding: utf-8 -*-
"""v6.2.0: сверка «ноутбук ↔ репозиторий» — контракт check_nb_pkg_sync.

Инцидент (README §рассинхрон): правка модуля в репозитории БЕЗ
синхронизации %%writefile-ячейки ноутбука разворачивает на Kaggle
другую версию пакета. v6.2.0 поймал реальный случай: K-CTX-001 в
fsbooks_kaggle/services/structurer.py был в репо, но не в ноутбуке.

Скрипт scripts/check_nb_pkg_sync.py существовал только в README
(упомянут после инцидента v5.x) — файла не было. Здесь он есть
и покрыт тестами:
  • текущий ноутбук синхронен с репо (0 расхождений);
  • рассинхрон ЛОВИТСЯ (испорченная копия ячейки → ненулевой список);
  • восстановление синхронизма → пустой список.
"""
from __future__ import annotations

import json
import re
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
SYNC = REPO / "scripts" / "check_nb_pkg_sync.py"
def _ver(p: Path):
    m = re.search(r"v(\d+)\.(\d+)\.(\d+)", p.name)
    return tuple(map(int, m.groups())) if m else (0, 0, 0)


def _latest_nb(kaggle_dir: Path) -> Path:
    """Новейший kaggle/kaggle_htr_v6*.ipynb (v6.2.9+: имя
    версионировано — унификация версий релиза)."""
    cands = list(kaggle_dir.glob("kaggle_htr_v6*.ipynb"))
    return max(cands, key=_ver) if cands else \
        kaggle_dir / "kaggle_htr_v6.ipynb"


NB = _latest_nb(REPO / "kaggle")

pytestmark = pytest.mark.skipif(not NB.exists(), reason="нет ноутбука")


@pytest.fixture(scope="module")
def sync_mod():
    sys.path.insert(0, str(SYNC.parent))
    import check_nb_pkg_sync as m
    return m


def test_current_notebook_in_sync(sync_mod):
    """Ноутбук v6.2.0 разворачивает РОВНО тот пакет, что в репо."""
    problems = sync_mod.check(NB)
    assert problems == [], problems


def test_notebook_has_26_writefile_modules(sync_mod):
    """27 %%writefile-модулей (контракт состава пакета; v6.2.1 добавил
    deploy/runtime_env.py — K-RUN-1; v6.2.6 — deploy/acceptance.py —
    гейт приёмки K-TST-001; v6.3.0 — services/telemetry.py — K-TEL)."""
    nb = json.loads(NB.read_text(encoding="utf-8"))
    n = sum(1 for c in nb["cells"] if c.get("cell_type") == "code"
            and re.match(r"%%writefile (\S+)", "".join(c["source"])))
    assert n == 27, n


def test_desync_is_detected(sync_mod, tmp_path, monkeypatch):
    """Правка модуля в репо без синхронизации ноутбука — ЛОВИТСЯ."""
    nb = json.loads(NB.read_text(encoding="utf-8"))
    # портим ячейку structurer (как это вышло с K-CTX-001)
    for c in nb["cells"]:
        if c.get("cell_type") == "code":
            src = "".join(c["source"])
            if src.startswith("%%writefile /kaggle/working/pkg/"
                              "fsbooks_kaggle/services/structurer.py"):
                c["source"] = (src + "\n# РАССИНХРОН-МАРКЕР v6.2.0-тест\n"
                               ).splitlines(keepends=True)
    bad_nb = tmp_path / "bad.ipynb"
    bad_nb.write_text(json.dumps(nb, ensure_ascii=False), encoding="utf-8")
    problems = sync_mod.check(bad_nb)
    assert any("structurer.py" in p for p in problems), problems


def test_cli_exit_codes(sync_mod, capsys):
    """main(): синхронный ноутбук → 0 (текст «синхронны»); нет файла → 2."""
    if not NB.exists():
        pytest.skip("нет ноутбука")
    monkey_argv = ["check_nb_pkg_sync.py"]
    import pytest as _pytest
    mp = _pytest.MonkeyPatch()
    mp.setattr(sys, "argv", monkey_argv)
    try:
        rc = sync_mod.main()
    finally:
        mp.undo()
    out = capsys.readouterr().out
    assert rc == 0
    assert "синхронны" in out

    mp = _pytest.MonkeyPatch()
    mp.setattr(sys, "argv", ["check_nb_pkg_sync.py", "/nonexistent.ipynb"])
    try:
        rc = sync_mod.main()
    finally:
        mp.undo()
    assert rc == 2
