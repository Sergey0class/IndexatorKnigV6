#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Сборка kaggle_htr_v6.3.3.ipynb из v6.3.2 (этап 5 процесса владельца).

Шаги:
  1) все %%writefile-ячейки синхронизируются с текущими модулями репо
     (structurer.py — FIX-A антицикловые рычаги, config.py — новые ключи
     vlm.extended_retry_per_page / loop_temperature / page_deadline_s
     + CONFIG_VERSION, gateway/app.py — VERSION, acceptance.py — чеки
     A.loop_guard/A.retry_budget/A.loop_temp, __init__.py — VERSION);
  2) ячейка 0 (markdown) получает блок v6.3.3 сверху;
  3) metadata.kaggle_htr_version → 6.3.3.

После сборки: scripts/check_nb_pkg_sync.py обязан дать 0 расхождений.
"""
from __future__ import annotations

import json
import re
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
SRC = REPO / "kaggle" / "kaggle_htr_v6.3.2.ipynb"
DST = REPO / "kaggle" / "kaggle_htr_v6.3.3.ipynb"

HEADER_V633 = """**v6.3.3 (2026-11-20, патчи первого боевого прогона v6.3.2 —
журнал багов + телеметрия Ефановка 1871/1872):**
- **FIX-A (скорость, 7-R/7-L: 753/921 с → ожидание 150–350 с)**:
  детектор циклов декодера (`_looks_looped`: повторы строк / zlib-доля),
  расширенный повтор при цикле — с t=0.2 и антицикловой инструкцией
  (при t=0 повтор давал тот же цикл за 233 с), лимит расширенных
  повторов 1/страницу (7-L набрал 4), дедлайн страницы 780 с
  (vlm.page_deadline_s) — каскад останавливается с salvage ДО
  таймаута шлюза, фолбэк «недоступен» и сжигание GPU исключены;
- **FIX-B (530 при смерти ядра Kaggle)**: страницы, упавшие от потери
  связи, возвращаются в очередь без карточки ошибки (до 3 попыток),
  порог паузы 5→2 (S-2 теперь реально включается при concurrency=2);
- **FIX-C (диапазон/groupId)**: группа из ссылки просмотрщика
  (groupId=…) имеет приоритет над разделом арка — книга = та группа,
  что открыта у владельца (Ефановка: 688 образов вместо 68);
- **FIX-D (UI)**: счётчики «страниц/проиндексировано/скачано» живут во
  всех разделах без F5, активная вкладка переживает F5;
- приёмка 5b: +чеки A.loop_guard / A.retry_budget / A.loop_temp;
- версии: fsbooks_kaggle/gateway/конфиг/бэкенд = 6.3.3; кэш-ключ
  карточек НЕ менялся (модели и промпты первых генераций не тронуты);
  миграций cfg.json нет — новые ключи приходят дефолтами.

"""


def build() -> int:
    nb = json.loads(SRC.read_text(encoding="utf-8"))
    n_synced = 0
    for c in nb["cells"]:
        if c.get("cell_type") != "code":
            continue
        src = "".join(c.get("source", []))
        m = re.match(r"%%writefile (\S+)", src)
        if not m:
            continue
        rel = m.group(1).replace("/kaggle/working/pkg/", "")
        repo = REPO / rel
        if not repo.exists():
            print(f"НЕТ МОДУЛЯ {rel}", file=sys.stderr)
            return 2
        body = repo.read_text(encoding="utf-8")
        c["source"] = [src.split("\n", 1)[0] + "\n", body]
        n_synced += 1

    # ячейка 0: заголовок релиза
    md = nb["cells"][0]
    assert md["cell_type"] == "markdown"
    md["source"] = [HEADER_V633 + "".join(md["source"])]

    nb["metadata"]["kaggle_htr_version"] = "6.3.3"
    nb["metadata"]["kaggle"]["title"] = "kaggle-htr-v6-kansa-prod"
    DST.write_text(json.dumps(nb, ensure_ascii=False, indent=1),
                   encoding="utf-8")
    print(f"готово: {DST.name}, writefile-модулей синхронизировано: "
          f"{n_synced}, ячеек: {len(nb['cells'])}")
    return 0


if __name__ == "__main__":
    sys.exit(build())
