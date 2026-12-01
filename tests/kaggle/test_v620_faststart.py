# -*- coding: utf-8 -*-
"""v6.2.0 (K-START-1, п.5 ТЗ): Kaggle-бэкенд не переустанавливает тяжёлое.

Ноутбук v6.1.3 ставил pip-стек в /kaggle/tmp/pylibs — диск сессии,
который очищается рестартом: КАЖДЫЙ запуск = тяжёлая установка
(wheels 3–5 мин / PyPI 10–15 мин). v6.2.0:

  1) окружение ПЕРСИСТЕНТНО: /kaggle/working/env/{pylibs,rfdetr_env}
     + СИМЛИНКИ из /kaggle/tmp — сервисы видят прежние пути;
     hf_cache остаётся transient (ENOSPC-инцидент v6.1.1 не повторить);
  2) ячейка 1b СПЕРВА пробирует готовность (_env_ready: пины, импорты
     vllm+transformers, rfdetr 1.9.4, Pillow JPEG — секунды) и при
     готовности ПРОПУСКАЕТ pip-установку полностью;
  3) легаси-чистка НЕ удаляет env/ (новая точка персистентности).

Здесь проверяется сам ноутбук (как test_v61_notebook): структурные
инварианты + ФУНКЦИОНАЛЬНАЯ симуляция _env_ready на фейках.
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
def cell1b() -> str:
    nb = json.loads(NB.read_text(encoding="utf-8"))
    return "".join(next(c for c in nb["cells"]
                        if c.get("id") == "57c70fb9")["source"])


# ────────────────────── структурные инварианты ячейки ─────────────────────

def test_cell_compiles(cell1b):
    """Ячейка установки обязана компилироваться (инцидент 2026-11-14)."""
    ast.parse(cell1b)


def test_env_persistent_via_symlinks(cell1b):
    """Окружение живёт в /kaggle/working/env, в /kaggle/tmp — симлинки:
    сервисы видят прежние пути (FSBOOKS_RUNTIME не меняется)."""
    assert "ENV_ROOT = WORK / 'env'" in cell1b
    assert "PYLIBS = RUNTIME / 'pylibs'" in cell1b
    assert "RFENV = RUNTIME / 'rfdetr_env'" in cell1b
    assert "os.environ['FSBOOKS_RUNTIME'] = str(RUNTIME)" in cell1b
    assert "_link_env(ENV_ROOT / 'pylibs', PYLIBS, 'pylibs')" in cell1b
    assert "_link_env(ENV_ROOT / 'rfdetr_env', RFENV, 'rfdetr_env')" in cell1b
    # hf_cache — по-прежнему transient (ENOSPC-инцидент v6.1.1)
    assert "HF_HOME', str(RUNTIME / 'hf_cache')" in cell1b


def test_legacy_cleanup_keeps_env(cell1b):
    """Легаси-чистка v6.1.2 НЕ трогает новую точку персистентности env/."""
    m = re.search(r"for _legacy in \(([^)]+)\):", cell1b)
    assert m, "список легаси-каталогов не найден"
    legacy = m.group(1)
    assert "'env'" not in legacy, "чистка не должна удалять env/"
    for old in ("'pylibs'", "'rfdetr_env'", "'hf_cache'"):
        assert old in legacy


def test_probe_first_gates_pip(cell1b):
    """Тяжёлая установка — ТОЛЬКО за веткой not READY (probe-first)."""
    assert "READY = _env_ready()" in cell1b
    # pip-вызовы внутри ветки else (не раньше определения READY)
    ready_pos = cell1b.index("READY = _env_ready()")
    else_pos = cell1b.index("else:")  # первая else после if READY
    pip_pos = cell1b.index("pip('vllm==0.11.1')")
    assert ready_pos < else_pos < pip_pos, \
        "pip обязан идти только при не-готовом окружении"
    # сообщение о пропуске установки
    assert "УСТАНОВКА ПРОПУЩЕНА" in cell1b


def test_idempotent_steps_always_run(cell1b):
    """Дешёвые идемпотентные шаги (exec-биты triton, финальная проба
    импорта) выполняются при ЛЮБОМ запуске — за пределами ветки."""
    # triton-fix и финальная проба идут ПОСЛЕ блока if/else
    final_probe = cell1b.index("probe ok: vllm")
    triton = cell1b.index("exec-биты восстановлены")
    assert triton < final_probe
    assert "vllm и transformers не импортируются вместе" in cell1b


def test_notebook_version_bumped():
    """Версия едина: metadata ноутбука == VERSION пакета == VERSION-ячейка
    (v6.2.9: унификация версий — рассинхрон ловится здесь)."""
    from fsbooks_kaggle import VERSION
    nb = json.loads(NB.read_text(encoding="utf-8"))
    assert nb["metadata"].get("kaggle_htr_version") == VERSION, (
        nb["metadata"].get("kaggle_htr_version"), VERSION)
    init = "".join(next(c for c in nb["cells"]
                        if c.get("id") == "b39d8f10")["source"])
    assert f'VERSION = "{VERSION}"' in init


# ────────────────── функциональная симуляция _env_ready ───────────────────

def _extract_env_ready(cell_src: str) -> str:
    """Вырезать функции решения (_env_ready/_jpeg_ok/_probe_v6/_sites_env)
    из ячейки — исполнить с фейками subprocess/пинов."""
    tree = ast.parse(cell_src)
    keep = []
    wanted = {"_env_ready", "_jpeg_ok", "_probe_v6", "_sites_env"}
    for node in tree.body:
        if isinstance(node, ast.FunctionDef) and node.name in wanted:
            keep.append(node)
        if isinstance(node, ast.Assign):
            tgt = node.targets[0]
            if isinstance(tgt, ast.Name) and tgt.id == "_PINS_CODE":
                keep.append(node)
    assert keep, "функции пробы не найдены в ячейке"
    return ast.unparse(ast.Module(body=keep, type_ignores=[]))


class _FakeRun:
    """subprocess.run по подсказке: какие пробы 'здоровы'."""

    def __init__(self, outcomes: dict):
        self.outcomes = outcomes   # {'pins': bool, 'rfdetr': bool,
                                   #  'jpeg': bool, 'sites': bool}

    def __call__(self, cmd, env=None, capture_output=True, text=True):
        code = cmd[-1]
        class R:
            returncode = 0
            stdout = "ok"
            stderr = ""
        if "importlib.metadata" in code and "vllm" in code:
            r = R()
            r.returncode = 0 if self.outcomes.get("pins") else 1
            r.stdout = "pins ok" if self.outcomes.get("pins") else ""
            r.stderr = "" if self.outcomes.get("pins") else "vllm: 0.10.5 != 0.11.1"
            return r
        if "rfdetr" in code:
            r = R()
            ok = self.outcomes.get("rfdetr")
            r.returncode = 0 if ok else 1
            r.stdout = "1.9.4" if ok else ""
            r.stderr = "" if ok else "ModuleNotFoundError"
            return r
        if "PIL" in code or "Image" in code:
            r = R()
            ok = self.outcomes.get("jpeg")
            r.returncode = 0 if ok else 1
            r.stdout = "ok" if ok else ""
            return r
        return R()


def _run_env_ready(outcomes: dict) -> bool:
    """Исполнить _env_ready из ячейки на фейках."""
    import types
    src = _extract_env_ready(cell1b_src())
    ns: dict = {}
    # фейки окружения ячейки
    fake_glob = types.SimpleNamespace(
        glob=lambda pat: ["/x/site-packages"] if outcomes.get("sites")
        else [])
    mod = types.ModuleType("cell_probes")
    mod.__dict__.update({
        "subprocess": types.SimpleNamespace(run=_FakeRun(outcomes)),
        "glob": fake_glob,
        "os": __import__("os"),          # реальный os (нужен os.pathsep)
        "sys": __import__("sys"),        # sys.executable в _probe_v6
        "ENV": {},
        "PYLIBS": Path("/tmp/pylibs"),
        "RFENV": Path("/tmp/rfdetr_env"),
        "print": lambda *a, **k: None,
    })
    exec(compile(src, "<cell1b-probes>", "exec"), mod.__dict__)
    return mod.__dict__["_env_ready"]()


def cell1b_src() -> str:
    nb = json.loads(NB.read_text(encoding="utf-8"))
    return "".join(next(c for c in nb["cells"]
                        if c.get("id") == "57c70fb9")["source"])


def test_env_ready_true_when_all_healthy():
    """Стек стоит и здоров → повторный запуск ПРОПУСКАЕТ установку."""
    assert _run_env_ready({"sites": True, "pins": True,
                           "rfdetr": True, "jpeg": True}) is True


@pytest.mark.parametrize("broken", [
    {"sites": False},                                  # pylibs пуст (1-я сессия)
    {"sites": True, "pins": False},                   # дрейф пинов
    {"sites": True, "pins": True, "rfdetr": False},    # rfdetr-env бит
    {"sites": True, "pins": True, "rfdetr": True, "jpeg": False},
])
def test_env_ready_false_when_broken(broken):
    """Любая битая часть → тяжёлая установка НЕ пропускается."""
    full = {"sites": True, "pins": True, "rfdetr": True, "jpeg": True}
    full.update(broken)
    assert _run_env_ready(full) is False


def test_probe_takes_seconds_not_pip():
    """_env_ready — только пробы в подпроцессах, никаких вызовов pip
    (тяжёлая установка — за веткой else, см. test_probe_first_gates_pip)."""
    src = cell1b_src()
    # вырезка функций решения не содержит pip-вызовов
    funcs = _extract_env_ready(src)
    assert "pip install" not in funcs
    assert "check_call" not in funcs
