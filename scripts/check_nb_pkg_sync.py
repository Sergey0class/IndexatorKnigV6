# -*- coding: utf-8 -*-
"""Сверка «ноутбук ↔ репозиторий» (README, инцидент рассинхрона v5.x).

Каждая %%writefile-ячейка kaggle_htr_v6.ipynb обязана нести РОВНО то
содержимое модуля, что лежит в репозитории fsbooks_kaggle/. Расхождение
(правка в репо без синхронизации в ноутбук, или наоборот) означает:
боевой Kaggle разворачивает ДРУГУЮ версию пакета, чем протестирована.

Выход: ненулевой код + список расхождений. Использование:
    python scripts/check_nb_pkg_sync.py [путь_к_ноутбуку]
"""
from __future__ import annotations

import json
import re
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]


def _latest_nb(kaggle_dir: Path) -> Path:
    """Новейший kaggle/kaggle_htr_v6*.ipynb (с v6.2.9 имя
    версионировано — унификация версий релиза)."""
    def _ver(p: Path):
        m = re.search(r"v(\d+)\.(\d+)\.(\d+)", p.name)
        return tuple(map(int, m.groups())) if m else (0, 0, 0)
    cands = list(kaggle_dir.glob("kaggle_htr_v6*.ipynb"))
    return max(cands, key=_ver) if cands else \
        kaggle_dir / "kaggle_htr_v6.ipynb"


DEFAULT_NB = _latest_nb(REPO / "kaggle")


def check(nb_path: Path) -> list[str]:
    nb = json.loads(nb_path.read_text(encoding="utf-8"))
    problems: list[str] = []
    n = 0
    for c in nb["cells"]:
        if c.get("cell_type") != "code":
            continue
        src = "".join(c.get("source", []))
        m = re.match(r"%%writefile (\S+)", src)
        if not m:
            continue
        n += 1
        rel = m.group(1).replace("/kaggle/working/pkg/", "")
        repo = REPO / rel
        if not repo.exists():
            problems.append(f"в репозитории нет модуля {rel}")
            continue
        cell_body = src.split("\n", 1)[1] if "\n" in src else src
        repo_body = repo.read_text(encoding="utf-8")
        if cell_body.rstrip() != repo_body.rstrip():
            problems.append(
                f"{rel}: содержимое ячейки ноутбука ≠ репозиторию "
                f"(ноутбук {len(cell_body)} симв. / репо {len(repo_body)})")
    if n == 0:
        problems.append("в ноутбуке не найдено ни одной %%writefile-ячейки")
    return problems


def main() -> int:
    nb_path = Path(sys.argv[1]) if len(sys.argv) > 1 else DEFAULT_NB
    if not nb_path.exists():
        print(f"ноутбук не найден: {nb_path}")
        return 2
    problems = check(nb_path)
    if problems:
        print(f"РАССИНХРОН ноутбука с репозиторием ({len(problems)}):")
        for p in problems:
            print("  -", p)
        return 1
    print("ноутбук и репозиторий синхронны: все %%writefile-модули совпадают")
    return 0


if __name__ == "__main__":
    sys.exit(main())
