# -*- coding: utf-8 -*-
"""envfix — мелкий ремонт окружения Kaggle перед стартом движков.

Хотфикс 4.0.2 (инцидент 2026-11-09, лог smoke_reader): у бинарников triton
(ptxas и соседи) пропадает бит исполнения — после переустановки пакетов в
/kaggle/working/pylibs и/или восстановления сессии из persistent-хранилища.
Симптом: surya-распознавание падает на первой странице с

    [Errno 13] Permission denied:
    '/kaggle/working/pylibs/lib/python3.13/site-packages/triton/
     backends/nvidia/bin/ptxas'

при том, что детекция прошла (ptxas нужен triton-JIT в момент компиляции
ядер). Тот же бинарник нужен и vLLM. Лечение — chmod +x по факту: дёшево,
идемпотентно, без сети. Стандартный поток (ноутбук) вызывает ремонт в
ячейках «Установка» и «Запуск»; сервисы — на всякий случай при загрузке
моделей (страховка от ручного запуска).
"""
from __future__ import annotations

import glob
import logging
import os
import sys
from pathlib import Path

log = logging.getLogger("fsbooks_kaggle.envfix")

# Бинарники triton, которым нужен exec-бит (ptxas — точно; соседи —
# за компанию: cuobjdump/nvdisasm трогаются редко, но жалко ловить то же 13-е).
_GLOB = "triton/backends/*/bin/*"


def _candidate_roots(extra_roots=None) -> list[str]:
    """Каталоги site-packages: sys.path + pylibs Kaggle + явные корни."""
    import glob as _glob
    try:
        from fsbooks_kaggle.config import runtime_dir as _rt
        _bases = [str(_rt()), "/kaggle/working"]
    except Exception:            # автономный запуск модуля
        _bases = ["/kaggle/working"]
    roots: list[str] = []
    for p in list(sys.path) + list(extra_roots or []):
        if not p or not os.path.isdir(p):
            continue
        if p not in roots:
            roots.append(p)
    # pylibs (v6.1.2: в RUNTIME-корне /kaggle/tmp, иначе work-каталог) —
    # и в основной сессии, и в подпроцессах сервисов (PYTHONPATH мог
    # не доехать).
    for _b in _bases:
        for s in _glob.glob(
                f"{_b}/pylibs/lib/python*/site-packages"):
            if s not in roots:
                roots.append(s)
    return roots


def ensure_triton_exec(extra_roots=None) -> list[str]:
    """Вернуть список бинарников, которым восстановили exec-бит.

    Идемпотентно: при повторном вызове список пуст. Ошибки доступа не
    поднимаем — ремонт максимум-усилие, сбой не должен ронять сервис.
    """
    fixed: list[str] = []
    for root in _candidate_roots(extra_roots):
        try:
            names = glob.glob(os.path.join(root, _GLOB))
        except Exception:                                    # pragma: no cover
            continue
        for name in names:
            try:
                if not os.path.isfile(name):
                    continue
                if os.access(name, os.X_OK):
                    continue
                os.chmod(name, 0o755)
                if os.access(name, os.X_OK):                 # noqa: SIM102
                    if name not in fixed:
                        fixed.append(name)
            except Exception:                                # pragma: no cover
                continue
    if fixed:
        log.warning("envfix: exec-биты восстановлены: %d шт. (%s …)",
                    len(fixed), os.path.basename(fixed[0]))
    return fixed


def ensure_exec(path: str) -> bool:
    """exec-бит для одного файла (cloudflared и прочие скачиваемые)."""
    try:
        if os.access(path, os.X_OK):
            return False
        os.chmod(path, 0o755)
        return True
    except Exception:                                        # pragma: no cover
        return False


# ───────── хотфикс 4.0.4: dev-симлинк libcuda.so для JIT-линковки ─────────
# Инцидент 2026-11-10 01:14–01:27 (лог vlm): vLLM 0.11.1 на sm75 выбирает
# attention-бэкенд FLASHINFER, который при первом старте JIT-собирает ядра
# ninja-линковкой «-L/usr/local/cuda/lib64 -L/usr/local/cuda/lib64/stubs
# … -lcuda» — а dev-симлинка libcuda.so в образе Kaggle нет (драйвер
# даёт только рантайм libcuda.so.1):
#
#     /usr/bin/ld: cannot find -lcuda: No such file or directory
#
# Лечение: симлинк libcuda.so → рантайм-библиотеке в каталог, стоящий
# первым в -L команды линковки (stubs). Идемпотентно; исключения не
# поднимаются — ремонт не должен ронять сервис.
_LIBCUDA_RUNTIME_GLOBS = (
    "/usr/lib/x86_64-linux-gnu/libcuda.so.*",
    "/usr/lib64/libcuda.so.*",
    "/usr/local/nvidia/lib64/libcuda.so.*",
    "/usr/local/cuda/compat/libcuda.so.*",
    "/usr/local/cuda/lib64/libcuda.so.*",
)
_LIBCUDA_LINK_DIRS = ("/usr/local/cuda/lib64/stubs", "/usr/local/cuda/lib64")


def ensure_libcuda_link(runtime_globs=None, link_dirs=None) -> str:
    """Создать dev-симлинк libcuda.so → рантайм libcuda.so.1.

    Возвращает путь созданного симлинка либо "" (уже есть / рантайма
    нет / каталоги недоступны). Параметры — для тестов на песочнице;
    боевой вызов без параметров чинит Kaggle-образ.
    """
    import glob as _glob

    globs = list(runtime_globs or _LIBCUDA_RUNTIME_GLOBS)
    dirs = [Path(d) for d in (link_dirs or _LIBCUDA_LINK_DIRS)]

    # рабочий libcuda.so уже есть — ничего делать не надо (битый симлинк
    # пройдёт дальше — в цикле починки он заменяется)
    for d in dirs:
        if (d / "libcuda.so").exists():
            return ""

    # ищем рантайм-библиотеку; предпочитаем каноничную libcuda.so.1
    runtime = ""
    for g in globs:
        found = sorted(p for p in _glob.glob(g) if os.path.exists(p))
        if found:
            runtime = next((p for p in found if p.endswith(".so.1")),
                           found[-1])
            break
    if not runtime:
        return ""

    for d in dirs:
        try:
            d.mkdir(parents=True, exist_ok=True)
            link = d / "libcuda.so"
            if os.path.lexists(str(link)):
                if link.exists():
                    return ""
                os.remove(str(link))          # битый симлинк — заменить
            os.symlink(runtime, link)
            log.warning("envfix: libcuda.so -> %s (%s)", runtime, link)
            return str(link)
        except OSError:
            continue
    return ""