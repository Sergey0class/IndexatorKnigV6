"""Файловый кэш карточек по составному ключу (см. gateway.app._cache_key).

Ускоряет повторную индексацию (force) и batch: та же страница -> мгновенный
ответ, GPU не трогаем.

Структура: <root>/<key[:2]>/<key>.json — двухуровневое шардирование.
Атомарная запись (tmp + os.replace). Ошибки чтения/записи не поднимаются
наружу — cache не должен ломать пайплайн.
"""
from __future__ import annotations

import json
import logging
import os
import re
import threading
import uuid
from pathlib import Path

log = logging.getLogger("fsbooks_kaggle.cache")

_SHA_RE = re.compile(r"^[0-9a-f]{64}$")


class ShaCache:
    def __init__(self, root: Path):
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)

    # ──────────────────────────── helpers ───────────────────────────────
    def _path(self, sha: str) -> Path | None:
        if not _SHA_RE.match(sha or ""):
            return None
        return self.root / sha[:2] / f"{sha}.json"

    # ──────────────────────────── public ────────────────────────────────
    def get(self, sha: str) -> dict | None:
        p = self._path(sha)
        if p is None or not p.exists():
            return None
        try:
            return json.loads(p.read_text(encoding="utf-8"))
        except Exception as e:                          # pragma: no cover
            log.warning("cache.get: %s", e)
            return None

    def put(self, sha: str, card: dict) -> bool:
        p = self._path(sha)
        if p is None:
            return False
        try:
            p.parent.mkdir(parents=True, exist_ok=True)
            # K-RACE-1 (аудит 2026-11-07): уникальный tmp — конкурентные
            # записи одного ключа раньше делили путь и портили JSON.
            tmp = p.parent / (
                f"{p.name}.{os.getpid()}-{threading.get_ident()}"
                f"-{uuid.uuid4().hex[:6]}.json.tmp")
            tmp.write_text(json.dumps(card, ensure_ascii=False, indent=1),
                           encoding="utf-8")
            os.replace(tmp, p)
            return True
        except Exception as e:                          # pragma: no cover
            log.warning("cache.put: %s", e)
            return False

    def delete(self, sha: str) -> bool:
        p = self._path(sha)
        if p is None or not p.exists():
            return False
        try:
            p.unlink()
            return True
        except Exception:                               # pragma: no cover
            return False

    def clear(self) -> int:
        n = 0
        for p in self.root.rglob("*.json"):
            try:
                p.unlink()
                n += 1
            except Exception:                           # pragma: no cover
                pass
        return n

    def stats(self) -> dict:
        n = 0
        size = 0
        for p in self.root.rglob("*.json"):
            try:
                size += p.stat().st_size
                n += 1
            except Exception:                           # pragma: no cover
                pass
        return {"entries": n, "size_bytes": size, "dir": str(self.root)}