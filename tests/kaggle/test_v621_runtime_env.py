# -*- coding: utf-8 -*-
"""v6.2.1 (баг 2): юнит-тесты резолвера рантайма deploy/runtime_env.py.

Сценарий боевого инцидента: сессия Kaggle перезапущена → /kaggle/tmp
очищен (симлинков нет), /kaggle/working/env/pylibs (~9 ГБ) сохранён.
Пользователь жмёт Run All — но ядро новое: env FSBOOKS_RUNTIME пуст.
Резолвер обязан: найти персистентный стек, восстановить симлинки,
поставить env — и НЕ требовать повторной установки.
"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO_ROOT / "fsbooks_kaggle"))


@pytest.fixture()
def runtime_env():
    from deploy import runtime_env as re_mod
    import importlib
    importlib.reload(re_mod)
    return re_mod


def _mk_site(pylibs: Path, version: str = "python3.11") -> Path:
    site = pylibs / "lib" / version / "site-packages"
    site.mkdir(parents=True, exist_ok=True)
    (site / "vllm").mkdir(exist_ok=True)
    return site


class TestResolveRuntime:

    def test_env_var_set_and_alive(self, runtime_env, tmp_path):
        """Env задан и стек жив → он и возвращается (ячейка 1b уже
        отработала в этом ядре)."""
        import os
        rt = tmp_path / "tmp"
        _mk_site(rt / "pylibs")
        old = os.environ.get("FSBOOKS_RUNTIME")
        os.environ["FSBOOKS_RUNTIME"] = str(rt)
        try:
            root, sites = runtime_env.resolve_runtime(
                kaggle_working=tmp_path / "working",
                kaggle_tmp=rt)
        finally:
            if old is None:
                os.environ.pop("FSBOOKS_RUNTIME", None)
            else:
                os.environ["FSBOOKS_RUNTIME"] = old
        assert root == rt
        assert sites and str(_mk_site(rt / "pylibs")) in sites

    def test_restart_session_no_env_persisted_stack(
            self, runtime_env, tmp_path):
        """РЕСТАРТ СЕССИИ: env пуст, /kaggle/tmp пуст, стек сохранён в
        working/env → резолвер находит его, восстанавливает симлинки
        и СТАВИТ FSBOOKS_RUNTIME (сервисы видят прежние пути)."""
        import os
        work = tmp_path / "working"
        _mk_site(work / "env" / "pylibs")
        _mk_site(work / "env" / "rfdetr_env")
        tmp_root = tmp_path / "tmp"
        tmp_root.mkdir()
        old = os.environ.pop("FSBOOKS_RUNTIME", None)
        try:
            root, sites = runtime_env.resolve_runtime(
                kaggle_working=work, kaggle_tmp=tmp_root)
        finally:
            if old is not None:
                os.environ["FSBOOKS_RUNTIME"] = old
        assert root == tmp_root, \
            "корень рантайма должен остаться прежним (симлинки!)"
        assert (tmp_root / "pylibs").is_symlink(), \
            "симлинк pylibs не восстановлен"
        assert (tmp_root / "rfdetr_env").is_symlink(), \
            "симлинк rfdetr_env не восстановлен"
        assert (tmp_root / "pylibs" / "lib").is_dir(), \
            "сквозь симлинк должен быть виден pip-стек"
        assert os.environ.get("FSBOOKS_RUNTIME") == str(tmp_root)
        assert sites

    def test_fresh_session_no_stack_anywhere(self, runtime_env, tmp_path):
        """Чистая сессия без установки → честный (None, []) — ячейки
        дают внятное сообщение «выполни 1b», не crashes."""
        import os
        old = os.environ.pop("FSBOOKS_RUNTIME", None)
        try:
            root, sites = runtime_env.resolve_runtime(
                kaggle_working=tmp_path / "w",
                kaggle_tmp=tmp_path / "t")
        finally:
            if old is not None:
                os.environ["FSBOOKS_RUNTIME"] = old
        assert root is None and sites == []

    def test_kernel_restart_same_session_tmp_alive(
            self, runtime_env, tmp_path):
        """Рестарт ЯДРА в той же сессии: env пуст, /kaggle/tmp ЖИВ
        (симлинки стоят) → берётся без перестановки."""
        import os
        tmp_root = tmp_path / "tmp"
        _mk_site(tmp_root / "pylibs")
        work = tmp_path / "working"
        work.mkdir()
        old = os.environ.pop("FSBOOKS_RUNTIME", None)
        try:
            root, sites = runtime_env.resolve_runtime(
                kaggle_working=work, kaggle_tmp=tmp_root)
        finally:
            if old is not None:
                os.environ["FSBOOKS_RUNTIME"] = old
        assert root == tmp_root and sites

    def test_stale_symlink_fixed(self, runtime_env, tmp_path):
        """Симлинк указывает не туда (мусор после сбоя) →
        переставляется на рабочий target."""
        import os
        work = tmp_path / "working"
        _mk_site(work / "env" / "pylibs")
        tmp_root = tmp_path / "tmp"
        tmp_root.mkdir()
        bad = tmp_root / "pylibs"
        bad.symlink_to(tmp_path / "nowhere")
        old = os.environ.pop("FSBOOKS_RUNTIME", None)
        try:
            root, _ = runtime_env.resolve_runtime(
                kaggle_working=work, kaggle_tmp=tmp_root)
        finally:
            if old is not None:
                os.environ["FSBOOKS_RUNTIME"] = old
        assert root == tmp_root
        assert bad.resolve() == (work / "env" / "pylibs")

    def test_phys_dir_in_tmp_replaced_by_symlink(
            self, runtime_env, tmp_path):
        """В /kaggle/tmp/pylibs — физический каталог (легаси) →
        заменяется симлинком на персистентный env."""
        import os
        work = tmp_path / "working"
        _mk_site(work / "env" / "pylibs")
        tmp_root = tmp_path / "tmp"
        phys = tmp_root / "pylibs"
        phys.mkdir(parents=True)
        (phys / "junk.txt").write_text("x")
        old = os.environ.pop("FSBOOKS_RUNTIME", None)
        try:
            root, sites = runtime_env.resolve_runtime(
                kaggle_working=work, kaggle_tmp=tmp_root)
        finally:
            if old is not None:
                os.environ["FSBOOKS_RUNTIME"] = old
        assert root == tmp_root
        assert phys.is_symlink()
        assert sites
