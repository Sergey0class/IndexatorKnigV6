#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""patch_envfix_skip_windows.py — скип POSIX-тестов envfix на Windows.

Причина: envfix.py лечит срезанный exec-бит у triton-бинарников
(инцидент Kaggle: ptxas теряет +x после перезапуска сессии). На Windows
os.access(X_OK) всегда True для существующих файлов, os.chmod трогает
только read-only бит — тесты проверяют POSIX-семантику, которой на
Windows нет. Правильное решение: skipif(os.name == "nt").

envfix.py НЕ трогается — на Kaggle (Linux) он работает и нужен.

Стратегия вставки: pytestmark дописывается В КОНЕЦ файла — это обычная
module-level переменная, pytest читает её после импорта; порядок в файле
не важен. Раньше вставляли после докстринга — это ломало
`from __future__ import annotations` (SyntaxError).

Идемпотентно. Бэкап: tests/kaggle/test_envfix.py.pre-win-skip.bak.
Запуск:
    python scripts/patch_envfix_skip_windows.py --dry-run
    python scripts/patch_envfix_skip_windows.py
    python scripts/patch_envfix_skip_windows.py --restore
    python scripts/patch_envfix_skip_windows.py --cleanup-backups
"""
from __future__ import annotations

import argparse
import shutil
import sys
from pathlib import Path

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

ROOT = Path(__file__).resolve().parent.parent
TARGET = ROOT / "tests" / "kaggle" / "test_envfix.py"
BAK = ".pre-win-skip.bak"

MARKER = "# POSIX-only: envfix skipif (Windows)"
BLOCK = '''

# ── POSIX-only: envfix.py (exec-биты triton) ─────────────────────────────
# Концепция exec-бита — POSIX. На Windows:
#   • os.access(path, os.X_OK) → True для любого существующего файла;
#   • os.chmod(0o644) трогает только read-only бит (S_IWRITE), остальное врёт.
# Тесты ниже проверяют, что envfix ВОССТАНОВИЛ срезанный exec-бит — на
# Windows это состояние недостижимо. На Kaggle (Linux) envfix работает,
# и тесты проходят как раньше.
# pytestmark — module-level переменная: pytest применит skipif ко ВСЕМ
# тестам модуля, читая её после импорта (порядок в файле не важен).
import os as _os
import pytest as _pytest
pytestmark = _pytest.mark.skipif(
    _os.name == "nt",
    reason="envfix: exec-биты — POSIX-концепция; на Windows не применимо")
'''


def _bak(p: Path) -> Path:
    return p.with_suffix(p.suffix + BAK)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--restore", action="store_true")
    ap.add_argument("--cleanup-backups", action="store_true")
    args = ap.parse_args(argv)

    if not TARGET.exists():
        print(f"[ABORT] нет файла: {TARGET}", file=sys.stderr)
        return 2

    if args.restore:
        b = _bak(TARGET)
        if b.exists():
            shutil.copy2(b, TARGET)
            print(f"[RESTORE] ok  {TARGET.relative_to(ROOT)}")
        else:
            print(f"[RESTORE] нет бэкапа {b.name}")
        return 0

    if args.cleanup_backups:
        b = _bak(TARGET)
        if b.exists():
            b.unlink()
            print(f"[CLEANUP] del {b.relative_to(ROOT)}")
        else:
            print(f"[CLEANUP] нет {b.relative_to(ROOT)}")
        return 0

    text = TARGET.read_text(encoding="utf-8")
    if MARKER in text:
        print(f"[SKIP] {TARGET.relative_to(ROOT)}: уже пропатчен")
        return 0

    if "from __future__ import annotations" not in text:
        print(f"[WARN] в {TARGET.name} нет 'from __future__ import …' — "
              f"это норм, дописываем в конец")

    new = text.rstrip() + BLOCK
    if args.dry_run:
        print("[DRY] дописал бы в конец файла:")
        print(BLOCK)
        return 0

    shutil.copy2(TARGET, _bak(TARGET))
    TARGET.write_text(new, encoding="utf-8")
    print(f"[PATCHED] {TARGET.relative_to(ROOT)}")
    print(f"  бэкап: {_bak(TARGET).relative_to(ROOT)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())