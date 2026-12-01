# -*- coding: utf-8 -*-
"""Тихая телеметрия ЛОКАЛЬНОГО бэкенда (v6.3.1, K-TEL-005..009).

Зеркало fsbooks_kaggle/services/telemetry.py (контракт K-TEL v6.3.0)
с одним сознательным отличием — правилом выбора каталога:

  • Kaggle-модуль по умолчанию пишет в /kaggle/working/logs (на Kaggle
    каталог существует → сборщики активны всегда);
  • ЛОКАЛЬНО путь данных знает только приложение (config.yaml →
    paths.data_dir), поэтому модуль МОЛЧАТ до явного init() из
    app/main.py::on_startup. Тесты и CLI без init — no-op, ничего
    не пишут и не создают каталогов. env TELEMETRY_DIR побеждает
    всегда (проверки/отладка без приложения).

Правила (те же, что у Kaggle-зеркала):

  • запись НИКОГДА не роняет вызывающий код: любое исключение внутри
    log() глотается (телеметрия — наблюдатель, не участник);
  • НЕ пишет в общий лог приложения — только свои JSONL-файлы;
  • ротация: файл больше max_bytes (env TELEMETRY_MAX_BYTES, дефолт
    20 МБ) переименовывается в <name>.jsonl.1 (одна генерация назад);
  • потокобезопасно: глобальный лок на запись; файл открывается на
    КАЖДУЮ запись в append-режиме (после ротации путь актуален).

Каналы: indexer_telemetry (IndexJob), client_telemetry (GatewayClient),
search_telemetry (do_search). Экспорт — export_zip() → кнопка «Логи» UI.
"""
from __future__ import annotations

import json
import os
import threading
import zipfile
from datetime import datetime
from pathlib import Path

_LOCK = threading.Lock()
_WRITERS: dict[str, "_JsonlWriter"] = {}
_BASE_RESOLVED = False
_BASE: Path | None = None

_DEFAULT_MAX_BYTES = 20 * 1024 * 1024


def init(base_dir: str | Path) -> Path | None:
    """Активировать телеметрию: задать каталог (app/main.py startup).

    env TELEMETRY_DIR, если задан, имеет приоритет и применяется при
    первом обращении (init не может его перекрыть — консистентно с
    Kaggle-зеркалом). Возвращает фактический каталог (или None, если
    каталог недоступен для записи). Повторный вызов меняет каталог
    (тесты используют reset_for_tests).
    """
    global _BASE_RESOLVED, _BASE
    with _LOCK:
        try:
            p = Path(base_dir)
            p.mkdir(parents=True, exist_ok=True)
            probe = p / ".telemetry_probe"
            probe.write_text("ok", encoding="utf-8")
            probe.unlink()
            _BASE = p
        except Exception:                               # noqa: BLE001
            _BASE = None
        _BASE_RESOLVED = True
        return _BASE


def _base_dir() -> Path | None:
    """Каталог телеметрии (лениво: env → init → no-op)."""
    global _BASE_RESOLVED, _BASE
    if _BASE_RESOLVED:
        return _BASE
    _BASE_RESOLVED = True
    _BASE = None
    cand = os.environ.get("TELEMETRY_DIR")
    if cand:
        try:
            p = Path(cand)
            p.mkdir(parents=True, exist_ok=True)
            probe = p / ".telemetry_probe"
            probe.write_text("ok", encoding="utf-8")
            probe.unlink()
            _BASE = p
        except Exception:                               # noqa: BLE001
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
                except Exception:                       # noqa: BLE001
                    self.dropped += 1
        except Exception:                               # noqa: BLE001
            pass

    def stats(self) -> dict:
        """Счётчики писателя (для /health-аналогов и тестов)."""
        return {"events": self.events, "dropped": self.dropped,
                "dir": str(_base_dir() or "")}


def get_writer(name: str) -> _JsonlWriter:
    """Синглтон-писатель по имени канала (indexer/client/search)."""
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
    """Все существующие файлы телеметрии (для экспорта)."""
    base = _base_dir()
    if base is None or not base.exists():
        return []
    return sorted(p for p in base.glob("*.jsonl*")
                  if p.is_file() and p.name != ".telemetry_probe")


def export_zip(dest: str | Path, extra: list[Path] | None = None) -> dict:
    """Собрать все jsonl + дополнительные файлы в один zip.

    Возвращает {"ok", "path", "files", "size"}; ошибки глотаются НАД
    вызывающим (экспорт — ручное действие, ошибки показываются ему).
    """
    out = {"ok": False, "path": str(dest), "files": 0, "size": 0}
    try:
        dest = Path(dest)
        dest.parent.mkdir(parents=True, exist_ok=True)
        with zipfile.ZipFile(dest, "w", zipfile.ZIP_DEFLATED) as z:
            for p in collect_paths():
                z.write(p, "telemetry/" + p.name)
                out["files"] += 1
            for p in (extra or []):
                try:
                    if p.exists() and p.stat().st_size < 50_000_000:
                        z.write(p, p.name)
                        out["files"] += 1
                except Exception:                       # noqa: BLE001
                    pass
        out["size"] = dest.stat().st_size
        out["ok"] = True
    except Exception:                                   # noqa: BLE001
        pass
    return out
