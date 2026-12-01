# -*- coding: utf-8 -*-
"""v6.2.1 (K-RUN-1, баг 2): самолечащий резолвер pip-стека Kaggle.

Инцидент (боевой, 2026-11-14): после рестарта сессии ячейки ноутбука
(Конфиг/Smoke/Запуск) падали с SystemExit «pip-стек не установлен в
/kaggle/working: выполни ячейку 1b», хотя стек (~9 ГБ) СОХРАНЁН в
/kaggle/working/env (персистентность v6.2.0 K-START-1).

Причины:
  • ячейки искали pylibs по env FSBOOKS_RUNTIME, который ставит ТОЛЬКО
    ячейка 1b — в том же ядре. Рестарт ядра/сессии или запуск ячеек
    вручную (Run All остановился раньше) → env пуст;
  • фолбэк-путь по умолчанию '/kaggle/working' — там pylibs НЕТ:
    v6.2.0 кладёт стек в /kaggle/working/env/pylibs, а в /kaggle/tmp
    держит симлинки (диск сессии, очищается рестартом).

Резолвер: env → /kaggle/tmp (та же сессия, рестарт ядра) →
/kaggle/working/env (новая сессия). Находя персистентный стек —
восстанавливает симлинки /kaggle/tmp/{pylibs,rfdetr_env}, ставит
FSBOOKS_RUNTIME (сервисы видят прежние пути) и НЕ требует установки.
Стека нет вовсе → (None, []) — ячейка даёт внятное сообщение,
не падая молча. Юнит-тесты: tests/kaggle/test_v621_runtime_env.py.
"""
from __future__ import annotations

import glob
import os
import shutil
from pathlib import Path


def _link_env(target: Path, link: Path) -> None:
    """link → target (симлинк); переставляется, если указывает не туда
    или занят физическим каталогом. Зеркало _link_env ячейки 1b."""
    target.mkdir(parents=True, exist_ok=True)
    if link.is_symlink():
        if link.resolve() == target.resolve():
            return                       # уже правильно
        link.unlink()
    elif link.exists():
        shutil.rmtree(link, ignore_errors=True)   # старый физ. каталог
    link.symlink_to(target)


def _sites_under(root: Path) -> list[str]:
    return sorted(glob.glob(
        f"{root}/pylibs/lib/python*/site-packages"))


def resolve_runtime(kaggle_working: Path = Path("/kaggle/working"),
                    kaggle_tmp: Path = Path("/kaggle/tmp")) \
        -> tuple[Path | None, list[str]]:
    """Найти pip-стек и подготовить рантайм-пути. → (root, sites).

    root — корень рантайма для сервисов (FSBOOKS_RUNTIME); sites —
    site-packages pylibs (пусто = стека нет). Побочно: восстанавливает
    симлинки tmp/{pylibs,rfdetr_env} на working/env и выставляет
    FSBOOKS_RUNTIME + HF_HOME в os.environ.
    """
    env_rt = os.environ.get("FSBOOKS_RUNTIME")
    candidates = []
    if env_rt:
        candidates.append(Path(env_rt))
    candidates.append(kaggle_tmp)
    # v6.1.1-легаси: стек физически в working/pylibs
    candidates.append(kaggle_working)

    for root in candidates:
        sites = _sites_under(root)
        if sites:
            _ensure_env_vars(root)
            return root, sites

    # рестарт сессии: /kaggle/tmp очищен, стек персистентен в working/env
    env_root = kaggle_working / "env"
    sites = _sites_under(env_root)
    if sites:
        kaggle_tmp.mkdir(parents=True, exist_ok=True)
        _link_env(env_root / "pylibs", kaggle_tmp / "pylibs")
        _link_env(env_root / "rfdetr_env", kaggle_tmp / "rfdetr_env")
        # по симлинку site-packages видны по ПРЕЖНИМ путям сервисов
        sites = _sites_under(kaggle_tmp)
        _ensure_env_vars(kaggle_tmp)
        return kaggle_tmp, sites
    return None, []


def _ensure_env_vars(root: Path) -> None:
    os.environ["FSBOOKS_RUNTIME"] = str(root)
    os.environ.setdefault("HF_HOME", str(root / "hf_cache"))