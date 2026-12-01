# -*- coding: utf-8 -*-
"""Тихая телеметрия (v6.3.0, K-TEL-001..004): JSONL-сборщики диагностики.

Предложение владельца после полного прогона 2026-11-16: собирать максимум
фактов, чтобы по присланным логам точнее патчить скорость и качество.
Правила модуля:

  • запись НИКОГДА не роняет вызывающий код: любое исключение внутри
    log() глотается (телеметрия — наблюдатель, не участник);
  • НЕ пишет в общий лог сервиса — только свои JSONL-файлы;
  • каталог: env TELEMETRY_DIR, иначе /kaggle/working/logs (Kaggle);
    нет ни того ни другого — телеметрия тихо отключена (no-op);
  • ротация: файл больше max_bytes (env TELEMETRY_MAX_BYTES, дефолт
    20 МБ) переименовывается в <name>.jsonl.1 (одна генерация назад);
  • потокобезопасно: глобальный лок на запись; файл открывается на
    КАЖДУЮ запись в append-режиме (после ротации путь актуален).

Файлы: vlm_telemetry.jsonl (structurer), reader_telemetry.jsonl (reader),
gateway_telemetry.jsonl (gateway). Ячейка «9» ноутбука собирает их в
telemetry.zip вместе с логами — см. K-TEL-004.
"""
from __future__ import annotations

import json
import os
import threading
import time
from datetime import datetime
from pathlib import Path

_LOCK = threading.Lock()
_WRITERS: dict[str, "_JsonlWriter"] = {}
_BASE_RESOLVED = False
_BASE: Path | None = None

_DEFAULT_MAX_BYTES = 20 * 1024 * 1024


def _base_dir() -> Path | None:
    """Каталог телеметрии (ленивое разрешение, один раз)."""
    global _BASE_RESOLVED, _BASE
    if _BASE_RESOLVED:
        return _BASE
    _BASE_RESOLVED = True
    _BASE = None
    cand = os.environ.get("TELEMETRY_DIR") or "/kaggle/working/logs"
    try:
        p = Path(cand)
        p.mkdir(parents=True, exist_ok=True)
        probe = p / ".telemetry_probe"
        probe.write_text("ok", encoding="utf-8")
        probe.unlink()
        _BASE = p
    except Exception:                                   # noqa: BLE001
        pass
    return _BASE


class _JsonlWriter:
    """Потокобезопасный append-writer одного JSONL-файла с ротацией."""

    def __init__(self, name: str) -> None:
        self.name = name
        self.max_bytes = int(os.environ.get("TELEMETRY_MAX_BYTES", 0)
                             or _DEFAULT_MAX_BYTES)
        self.events = 0
        self.dropped = 0        # записи, потерянные из-за ошибок IO

    def _path(self) -> Path | None:
        base = _base_dir()
        if base is None:
            return None
        return base / f"{self.name}.jsonl"

    def log(self, event: str, **fields) -> None:
        """Одна запись: {"ts": …, "event": …, **fields}. Ошибки глотаются."""
        try:
            path = self._path()
            if path is None:
                self.dropped += 1
                return
            rec = {"ts": datetime.now().isoformat(timespec="milliseconds"),
                   "event": event}
            rec.update(fields)
            line = json.dumps(rec, ensure_ascii=False, default=str)
            with _LOCK:
                try:
                    if (path.exists()
                            and path.stat().st_size > self.max_bytes):
                        rot = path.with_suffix(".jsonl.1")
                        try:
                            rot.unlink()
                        except FileNotFoundError:
                            pass
                        os.replace(path, rot)
                    with open(path, "a", encoding="utf-8") as f:
                        f.write(line + "\n")
                    self.events += 1
                except Exception:                           # noqa: BLE001
                    self.dropped += 1
        except Exception:                                   # noqa: BLE001
            pass

    def stats(self) -> dict:
        """Счётчики писателя (для /health и тестов)."""
        return {"events": self.events, "dropped": self.dropped,
                "dir": str(_base_dir() or "")}


def get_writer(name: str) -> _JsonlWriter:
    """Синглтон-писатель по имени канала (vlm/reader/gateway)."""
    with _LOCK:
        w = _WRITERS.get(name)
        if w is None:
            w = _JsonlWriter(name)
            _WRITERS[name] = w
        return w


def reset_for_tests() -> None:
    """Тестам: сброс синглтонов и кэша каталога."""
    global _BASE_RESOLVED, _BASE
    with _LOCK:
        _WRITERS.clear()
        _BASE_RESOLVED = False
        _BASE = None


def collect_paths() -> list[Path]:
    """Все существующие файлы телеметрии (для ячейки-сборщика)."""
    base = _base_dir()
    if base is None or not base.exists():
        return []
    return sorted(p for p in base.glob("*.jsonl*")
                  if p.is_file() and p.name != ".telemetry_probe")


_heartbeat_t0 = time.monotonic()


def heartbeat_due(interval_s: float = 300.0) -> bool:
    """Дрош-детектор для K-REC-002: пора ли печатать строку живости."""
    global _heartbeat_t0
    now = time.monotonic()
    if now - _heartbeat_t0 >= interval_s:
        _heartbeat_t0 = now
        return True
    return False