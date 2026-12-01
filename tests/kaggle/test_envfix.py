"""Юнит-тесты envfix (хотфикс 4.0.2): ремонт exec-битов triton.

Инцидент 2026-11-09: после восстановления сессии Kaggle из persistence
у triton-бинарников (ptxas) пропадает +x → recognition падает
«[Errno 13] Permission denied». Здесь — на песочнице в tmp_path.

Строгие проверки делаются ТОЛЬКО на файлах песочницы: в sys.path
прогоняющей машины может лежать настоящий triton со своими битами —
его envfix имеет право трогать, тесту это безразлично.
"""
from __future__ import annotations

import os
import stat
from pathlib import Path

import pytest

from fsbooks_kaggle.deploy.envfix import ensure_exec, ensure_triton_exec


def _make_triton(root: Path, name: str = "ptxas", mode: int = 0o644) -> Path:
    """Ложный site-packages с triton-бинарником без exec-бита."""
    bin_dir = root / "triton" / "backends" / "nvidia" / "bin"
    bin_dir.mkdir(parents=True, exist_ok=True)
    p = bin_dir / name
    p.write_bytes(b"#!/bin/sh\n")
    p.chmod(mode)
    return p


def _fixed_in(*roots: Path) -> set[Path]:
    """Что из наших корней попало в отчёт envfix.

    В sys.path прогоняющей машины может лежать настоящий triton —
    отфильтровываем его по префиксам корней песочницы.
    """
    rs = [str(r) for r in roots]
    return {Path(x) for x in ensure_triton_exec(extra_roots=rs)
            if any(x.startswith(r) for r in rs)}


@pytest.mark.char
def test_fixes_missing_exec_bit(tmp_path: Path):
    ptxas = _make_triton(tmp_path)                     # 0o644: не исполнимый
    assert ptxas in _fixed_in(tmp_path)
    assert os.access(ptxas, os.X_OK)
    assert stat.S_IMODE(ptxas.stat().st_mode) & 0o111  # хоть какой-то x-бит


@pytest.mark.char
def test_idempotent_second_run(tmp_path: Path):
    _make_triton(tmp_path)
    assert _fixed_in(tmp_path)                         # первый прогон чинит
    assert _fixed_in(tmp_path) == set()                # второй — пусто


@pytest.mark.char
def test_executable_binaries_untouched(tmp_path: Path):
    ptxas = _make_triton(tmp_path, mode=0o755)
    before = ptxas.stat().st_mode
    assert _fixed_in(tmp_path) == set()
    assert ptxas.stat().st_mode == before               # chmod не вызывался


@pytest.mark.char
def test_no_triton_anywhere_is_noop(tmp_path: Path):
    """Пустой корень — пустой результат, без исключений."""
    assert _fixed_in(tmp_path) == set()


@pytest.mark.char
def test_several_bins_and_backends(tmp_path: Path):
    """Все бэкенды/*/bin/* чинятся, не только nvidia; вложенные корни тоже."""
    a = _make_triton(tmp_path, "ptxas")
    b = _make_triton(tmp_path, "cuobjdump")
    amd = tmp_path / "triton" / "backends" / "amd" / "bin"
    amd.mkdir(parents=True, exist_ok=True)
    c = amd / "triton_amd"
    c.write_bytes(b"xx")
    c.chmod(0o644)
    sub = tmp_path / "some" / "nested"                 # вложенный site-packages
    d = _make_triton(sub, "ptxas")
    assert _fixed_in(tmp_path, sub) >= {a, b, c, d}
    assert all(os.access(p, os.X_OK) for p in (a, b, c, d))


@pytest.mark.char
def test_directories_and_subdirs_not_chmodded(tmp_path: Path):
    """Папка в bin/ не ломает ремонт и сама не чинится."""
    bin_dir = tmp_path / "triton" / "backends" / "nvidia" / "bin"
    bin_dir.mkdir(parents=True, exist_ok=True)
    (bin_dir / "ptxas").write_bytes(b"bin")
    (bin_dir / "ptxas").chmod(0o644)
    (bin_dir / "subdir").mkdir()
    assert Path(bin_dir / "ptxas") in _fixed_in(tmp_path)
    assert Path(bin_dir / "subdir") not in _fixed_in(tmp_path)


@pytest.mark.char
def test_ensure_exec_helper(tmp_path: Path):
    p = tmp_path / "cloudflared"
    p.write_bytes(b"bin")
    p.chmod(0o644)
    assert ensure_exec(str(p)) is True                 # починили
    assert ensure_exec(str(p)) is False               # уже исполнимый
    assert ensure_exec(str(tmp_path / "nope")) is False