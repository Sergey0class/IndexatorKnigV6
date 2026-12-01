#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""FS Books — запуск: python run.py → http://127.0.0.1:8000"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
try:  # виндовая консоль и кириллица
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

import uvicorn

from app.config import load


def main() -> None:
    cfg = load()
    host = cfg["web"]["host"]
    port = int(cfg["web"]["port"])
    print()
    print("=" * 60)
    print("  FS Books — локальный конвейер FamilySearch")
    print(f"  Открой в браузере:  http://{host}:{port}")
    print("  Останов: Ctrl+C")
    print("=" * 60)
    uvicorn.run("app.main:app", host=host, port=port, log_level="warning")


if __name__ == "__main__":
    main()