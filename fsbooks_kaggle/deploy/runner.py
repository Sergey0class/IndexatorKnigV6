# -*- coding: utf-8 -*-
"""Запуск/остановка сервисов + healthwait. Из ячейки 13 ноутбука.

Заменяет ручной spawn/stop: единая точка входа для cli.py и тестов.
Порты/URL — из cfg.json (или DEFAULTS config.py).

5.3.2 (проверка запуска 2026-11-11 04:30): остановка теперь убивает
ДЕРЕВО процессов, а не только родителя. vLLM EngineCore — spawn-ребёнок
с командной строкой «python -c from multiprocessing.spawn import
spawn_main…» — не матчится ни pkill'ом ячейки запуска, ни прошлым
stop(): родитель, убитый посреди 4,5-минутной загрузки весов, оставлял
ребёнка-сироту с ~10,9 ГБ на GPU, и каждый следующий старт VLM падал
«Free memory (4.42/14.56) < 13.11». Сервисы стартуют в собственной
сессии (start_new_session=True), дети наследуют группу — kill_group()
прибирает всех разом.
"""
from __future__ import annotations

import json
import logging
import os
import signal
import subprocess
import sys
import time
from pathlib import Path

log = logging.getLogger("fsbooks_kaggle.runner")


RUN: dict[str, subprocess.Popen] = {}


def ping_health(url: str, timeout: float = 3.0) -> dict | None:
    """GET /health. Возвращает JSON-объект или None при ошибке."""
    try:
        import requests
        return requests.get(url, timeout=timeout).json()
    except Exception:
        return None


def spawn(name: str, args: list[str], env: dict, port: int, *,
          expect: str = "ok", wait_s: int = 1800,
          logs_dir: Path | None = None) -> subprocess.Popen:
    """Запустить подпроцесс и дождаться его /health.

    args — python-аргументы (например ["-m", "fsbooks_kaggle.services.reader"]).
    env — словарь переменных окружения (полный; os.environ уже собран клиентом).
    expect — ключ в ответе /health, при котором считаем готовым.

    5.3.2: на POSIX сервис стартует ЛИДЕРОМ новой сессии
    (start_new_session=True): spawn-дети (vLLM EngineCore) наследуют
    группу и умирают вместе с ним через kill_group() — раньше осиротевший
    EngineCore держал ~10,9 ГБ на GPU до перезапуска сессии.
    """
    logs_dir = logs_dir or Path(os.environ.get("FSBOOKS_KAGGLE_WORK",
                                                 "/kaggle/working")) / "logs"
    logs_dir.mkdir(parents=True, exist_ok=True)
    log_file = open(logs_dir / f"{name}.log", "a", encoding="utf-8")
    popen_kw: dict = {"env": env, "stdout": log_file,
                      "stderr": subprocess.STDOUT}
    if os.name == "posix":
        popen_kw["start_new_session"] = True
    p = subprocess.Popen([sys.executable, *args], **popen_kw)
    RUN[name] = p

    t0 = time.time()
    while time.time() - t0 < wait_s:
        try:
            r = ping_health(f"http://127.0.0.1:{port}/health")
            if r and (r.get("ready") or r.get(expect)):
                elapsed = time.time() - t0
                log.info("%s: готов за %.0f с", name, elapsed)
                return p
        except Exception:
            pass
        if p.poll() is not None:
            raise RuntimeError(f"{name} умер — logs/{name}.log")
        time.sleep(5)
    log.warning("%s: не дождались готовности %d с", name, wait_s)
    return p


def kill_group(pid: int) -> bool:
    """Убить ГРУППУ процессов (SIGKILL), если pid — её лидер.

    Группа убивается ТОЛЬКО при pid == pgid: сервисы, запущенные БЕЗ
    start_new_session (до 5.3.2), делят группу с ядром ноутбука —
    killpg пришибил бы и его. Для старых сервисов возвращаем False
    (убийство остаётся на совести pkill/terminate).

    Для ЧУЖИХ/несвежих pid (run_pids.json прошлой сессии): getpgid
    ещё и защита от рециклинга pid — не лидер, не трогаем.
    Для НАШИХ сервисов из RUN используй _killpg_safe: их лидерство
    известно по построению, а getpgid после wait() даёт ESRCH.
    """
    try:
        pgid = os.getpgid(int(pid))
    except (ProcessLookupError, PermissionError, ValueError):
        return False
    if pgid != int(pid):
        return False
    try:
        os.killpg(pgid, signal.SIGKILL)
        return True
    except (ProcessLookupError, PermissionError):
        return False


def _killpg_safe(pgid: int) -> bool:
    """SIGKILL группе НАПРЯМУЮ, без getpgid — для наших сервисов.

    5.3.2b: всё в RUN стартует spawn()'ом с start_new_session=True
    (POSIX) — pid и есть pgid ПО ПОСТРОЕНИЮ. После terminate→wait
    (или poll) лидер РЕАПНУТ: os.getpgid(pid) даёт ESRCH, kill_group
    спасовал бы — а группа живёт, пока в ней есть дети, и осиротевший
    EngineCore (~10,9 ГБ, лог 2026-11-11 04:30) ускользает. killpg
    по pgid достаёт группу и мимо реапнутого лидера; ESRCH (группы
    уже нет) и Permission — тихо False. Не-POSIX: групп нет, False.
    """
    if os.name != "posix":
        return False
    try:
        os.killpg(int(pgid), signal.SIGKILL)
        return True
    except (ProcessLookupError, PermissionError, ValueError):
        return False


def stop(names: list[str], timeout_s: float = 5.0) -> list[str]:
    """Мягко остановить: terminate → ждать timeout → kill ГРУППУ.

    5.3.2: даже при штатном terminate родителя его spawn-дети
    (EngineCore) не обязаны умереть — добиваем группу целиком,
    иначе осиротевший ребёнок держит GPU до перезапуска сессии.
    5.3.2b: группу бьём _killpg_safe(pid) напрямую — всё в RUN
    запущено нашим spawn() (start_new_session, pgid==pid), а после
    terminate→wait лидер реапнут и getpgid-проверка kill_group
    ложно проваливалась бы (ESRCH), оставляя детей живыми.
    """
    stopped: list[str] = []
    for n in names:
        p = RUN.pop(n, None)
        if p is None:
            continue
        if p.poll() is not None:          # родитель мёртв, дети могли остаться
            _killpg_safe(p.pid)
            stopped.append(n)
            continue
        try:
            p.terminate()
            p.wait(timeout=timeout_s)
        except Exception:
            try:
                p.kill()
            except Exception:
                pass
        _killpg_safe(p.pid)               # группа лидера: pgid == pid
        stopped.append(n)
    return stopped


def build_env(base, **overrides):
    """env для subprocess с PYTHONPATH = pylibs site-packages + pkg.

    v6.1.2 (K-DISK): pylibs ищутся в RUNTIME-корне (env FSBOOKS_RUNTIME,
    ноутбук ставит /kaggle/tmp) — тяжёлый pip-стек больше не живёт в
    /kaggle/working; без env — прежнее поведение (work-каталог).
    """
    import glob
    from pathlib import Path as _P
    from fsbooks_kaggle.config import runtime_dir
    out = dict(os.environ)
    out.update(base)
    out["PYTHONUNBUFFERED"] = "1"
    runtime = str(runtime_dir())
    sites = sorted(glob.glob(
        f"{runtime}/pylibs/lib/python*/site-packages"))
    parts = list(sites) + [f"{_P(os.environ.get('FSBOOKS_KAGGLE_WORK',
                                               '/kaggle/working'))}/pkg"]
    cur = out.get("PYTHONPATH", "")
    if cur:
        parts.append(cur)
    out["PYTHONPATH"] = os.pathsep.join(parts)
    for k, v in overrides.items():
        if v is None:
            out.pop(k, None)
        else:
            out[k] = str(v)
    return out
def reader_module(cfg: dict) -> str:
    """Модуль читателя по cfg.reader.engine.

    v6: "kansa" — прод-рецепт K1.1 (reader_kansa: surya∪rfdetr → kansa →
    фильтры → селективный кросс); "surya" — reader v4 (откат, v5.3.2);
    "crnn" — legacy v3. Отсутствие ключа → kansa (дефолт v6).
    """
    engine = (cfg.get("reader", {}) or {}).get("engine", "kansa")
    e = str(engine).strip().lower()
    if e == "crnn":
        return "fsbooks_kaggle.services.reader"
    if e == "surya":
        return "fsbooks_kaggle.services.reader_surya"
    return "fsbooks_kaggle.services.reader_kansa"


def start_pipeline(work_dir: Path | None = None, *,
                   spawn_fn=None, wait_s: int = 1800) -> dict:
    """Поднять reader + structurer + gateway по cfg.json.

    Возвращает {name: Popen}. spawn_fn — точка подмены для тестов.
    """
    from fsbooks_kaggle.config import (DEFAULTS, PROFILES, _deep_merge,
                                        runtime_dir)

    spawn_fn = spawn_fn or spawn
    work_dir = work_dir or Path(os.environ.get("FSBOOKS_KAGGLE_WORK",
                                                 "/kaggle/working"))
    cfg_path = work_dir / "cfg.json"
    try:
        raw = json.loads(cfg_path.read_text(encoding="utf-8"))
    except Exception:
        raw = {}
    cfg = _deep_merge(DEFAULTS, raw)
    ports = cfg.get("ports", {})

    # VLM_DISABLE: если smoke_vlm.json говорит ok=False — не поднимаем VLM
    vlm_disable = "1" if _smoke_vlm_failed(work_dir) else None

    common = {"FSBOOKS_KAGGLE_WORK": str(work_dir),
              "GATEWAY_WORK": str(work_dir),
              "GATEWAY_PROFILES": json.dumps(PROFILES, ensure_ascii=False),
              # v6.1.2 (K-DISK): RUNTIME-корень и transient HF-кэш —
              # в /kaggle/tmp (квота working больше не тратится; модели
              # в основном приходят из датасета fsbooks-assets, кэш —
              # только для фолбэка на HF-hub). Без env FSBOOKS_RUNTIME
              # поведение прежнее (кэш в work/hf_cache).
              "FSBOOKS_RUNTIME": str(runtime_dir()),
              "HF_HOME": str(runtime_dir() / "hf_cache")}

    spawn_fn("reader", ["-m", reader_module(cfg)],
             build_env(common, CUDA_VISIBLE_DEVICES="1",
                       READER_PORT=ports.get("reader", 9002),
                       READER_CFG=json.dumps(cfg)),
             int(ports.get("reader", 9002)), wait_s=wait_s)

    spawn_fn("vlm", ["-m", "fsbooks_kaggle.services.structurer"],
             build_env(common, CUDA_VISIBLE_DEVICES="0",
                       VLM_PORT=ports.get("vlm", 9001),
                       VLM_CFG=json.dumps(cfg),
                       VLM_DISABLE=vlm_disable),
             int(ports.get("vlm", 9001)), wait_s=wait_s)

    spawn_fn("gateway", ["-m", "fsbooks_kaggle.gateway.app"],
             build_env(common, GATEWAY_PORT=ports.get("gateway", 8000)),
             int(ports.get("gateway", 8000)), expect="backends", wait_s=wait_s)

    return dict(RUN)


def _smoke_vlm_failed(work_dir: Path) -> bool:
    p = work_dir / "smoke_vlm.json"
    if not p.exists():
        return False
    try:
        return not bool(json.loads(p.read_text(encoding="utf-8")).get("ok"))
    except Exception:
        return False


# ─────────────────────────── PID-файл ────────────────────────────────────

def save_pids(work_dir: Path, pids: dict[str, int]) -> None:
    """Сохранить PID-ы сервисов (нужно после выхода из cmd_serve)."""
    p = Path(work_dir) / "run_pids.json"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(pids), encoding="utf-8")


def load_pids(work_dir: Path) -> dict[str, int]:
    p = Path(work_dir) / "run_pids.json"
    if not p.exists():
        return {}
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
        return {str(k): int(v) for k, v in data.items() if v}
    except Exception:
        return {}


def stop_by_pids(work_dir: Path, timeout_s: float = 5.0) -> list[str]:
    """Остановить процессы по PID-файлу — ГРУППАМИ (5.3.2).

    Windows: taskkill /F /T (дерево). Unix: kill_group(pid) — SIGKILL
    по группе, если pid её лидер (сервисы с 5.3.2 — лидеры), иначе
    SIGTERM самому pid (совместимость со старыми запусками).
    """
    pids = load_pids(work_dir)
    stopped: list[str] = []
    for name, pid in pids.items():
        try:
            if os.name == "nt":
                subprocess.run(["taskkill", "/PID", str(pid), "/T", "/F"],
                               capture_output=True, timeout=3)
            elif kill_group(pid):
                pass                    # группа убита целиком — достаточно
            else:
                os.kill(pid, signal.SIGTERM)
            stopped.append(name)
        except Exception:
            pass
    try:
        (Path(work_dir) / "run_pids.json").unlink(missing_ok=True)
    except Exception:
        pass
    return stopped