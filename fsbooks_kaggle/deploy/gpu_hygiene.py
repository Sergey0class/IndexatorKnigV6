# -*- coding: utf-8 -*-
"""Гигиена GPU перед стартом сервисов: убить посторонние compute-процессы.

Лог запуска 2026-11-11 04:30 (v5.3.1): VLM-сервис упал с
«Free memory on device (4.42/14.56 GiB) is less than desired
(0.9, 13.11 GiB)» — на GPU 0 сидел ОСИРОТЕВШИЙ EngineCore-ребёнок
vLLM (~10,9 ГБ). Все пути остановки (pkill -f fsbooks_kaggle в ячейке
запуска, runner.stop, runner.stop_by_pids) убивают только РОДИТЕЛЕЙ:
командная строка ребёнка — «python -c from multiprocessing.spawn import
spawn_main…» — не содержит «fsbooks_kaggle», pkill её не матчит. Ребёнок,
застигнутый посреди загрузки весов, дотягивает её до конца и остаётся
держать память до перезапуска сессии, а каждый следующий старт VLM
бьётся в тот же потолок 0.90×total.

Лечение двухстороннее (5.3.2):
  1) сервисы стартуют в собственной сессии (start_new_session) и
     останавливаются по ГРУППЕ процессов — runner.kill_group/killpg:
     дети наследуют группу и умирают вместе с родителем;
  2) перед стартом ячейка запуска делает санитарный проход по
     nvidia-smi: на Kaggle ДО старта сервисов легитимных GPU-процессов
     нет (ядро ноутбука GPU не трогает — все тяжёлые импорты в
     подпроцессах), всякий compute-app — мусор прошлых запусков.

Чистая логика (parse/stale) отделена от боевой (sweep_gpu): первая
тестируется напрямую, вторая — на подменяемых run/kill/sleep.
"""
from __future__ import annotations

import logging
import signal
import subprocess

log = logging.getLogger("fsbooks_kaggle.gpu_hygiene")


# ─────────────────────────── чистая логика ───────────────────────────────

def parse_compute_apps(text: str) -> list[dict]:
    """Вывод nvidia-smi --query-compute-apps=pid,used_gpu_memory
    --format=csv,noheader,nounits → [{'pid': int, 'mb': int | None}].

    Устойчиво к «[Not Supported]», пустым строкам, пробелам и MiB-суффиксам
    (пишутся некоторыми драйверами вопреки nounits).
    """
    out: list[dict] = []
    for line in (text or "").splitlines():
        line = line.strip()
        if not line:
            continue
        parts = [p.strip() for p in line.split(",")]
        if not parts or not parts[0].isdigit():
            continue                      # «[Not Supported]», заголовки и пр.
        pid = int(parts[0])
        mb: int | None = None
        if len(parts) > 1:
            digits = "".join(ch for ch in parts[1] if ch.isdigit())
            if digits:
                mb = int(digits)
        out.append({"pid": pid, "mb": mb})
    return out


def stale_gpu_pids(text: str, *, keep_pids: tuple[int, ...] | set = ()
                   ) -> list[int]:
    """Пиды compute-приложений, не входящие в keep_pids."""
    keep = {int(p) for p in keep_pids}
    return [a["pid"] for a in parse_compute_apps(text)
            if a["pid"] not in keep]


# ─────────────────────────────── боевой проход ───────────────────────────

def sweep_gpu(*, run=None, kill=None, sleep=None, say=print) -> dict:
    """Убить посторонние GPU-процессы (SIGKILL). Отчёт: killed/leftover.

    run()  → текст nvidia-smi (подменяется в тестах);
    kill(pid) → отправка SIGKILL (подменяется);
    sleep(s)  → пауза между проходами (подменяется).

    Два прохода: после убийства память освобождается не мгновенно
    (драйвер прибирает CUDA-контексты ~1–3 с), поэтому после первого
    прохода ждём и перечитываем список.
    """
    import time as _time

    run = run or _nvidia_smi
    kill = kill or _kill9
    sleep = sleep or _time.sleep

    killed: list[int] = []
    for _ in range(2):
        pids = stale_gpu_pids(run(), keep_pids=())
        fresh = [p for p in pids if p not in killed]
        if not fresh:
            break
        for pid in fresh:
            kill(pid)
            killed.append(pid)
        say(f"gpu-гигиена: убиты посторонние GPU-процессы {fresh} — "
            "осиротевшие движки прошлых запусков")
        sleep(2.0)

    # leftover — то, что ВСЁ ЕЩЕ висит после чистки (пережило SIGKILL:
    # D-state и т.п.); PID-ы из killed, исчезнувшие из списка, — не leftover
    leftovers = stale_gpu_pids(run(), keep_pids=())
    if leftovers:
        say(f"gpu-гигиена: ВНИМАНИЕ — {leftovers} всё ещё держат память "
            "и не убиваются — перезапусти сессию Kaggle "
            "(Run → Restart)")
    return {"killed": killed, "leftover": leftovers}


def _nvidia_smi() -> str:
    """Вывод nvidia-smi о compute-приложениях ('' при любой ошибке)."""
    try:
        r = subprocess.run(
            ["nvidia-smi", "--query-compute-apps=pid,used_gpu_memory",
             "--format=csv,noheader,nounits"],
            capture_output=True, text=True, timeout=10)
        return r.stdout or ""
    except Exception as e:                              # pragma: no cover
        log.warning("nvidia-smi недоступен: %s", e)
        return ""


def _kill9(pid: int) -> None:
    import os
    try:
        os.kill(pid, signal.SIGKILL)
    except ProcessLookupError:
        pass
    except Exception as e:                              # pragma: no cover
        log.warning("kill %s: %s", pid, e)