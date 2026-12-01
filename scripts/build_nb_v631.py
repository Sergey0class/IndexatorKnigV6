#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Сборка kaggle_htr_v6.3.1.ipynb из v6.3.0 (этап 5 процесса владельца).

Шаги:
  1) все %%writefile-ячейки синхронизируются с текущими модулями репо
     (acceptance.py, config.py, gateway/app.py, __init__.py обновлены
     под 6.3.1, остальное — без изменений);
  2) ячейка 0 (markdown) получает блок v6.3.1 сверху;
  3) ячейка 5b — упоминание телеметрии приёмки;
  4) ячейка «9. Телеметрия» — + acceptance_report.json и упоминание
     acceptance_telemetry.jsonl;
  5) metadata.kaggle_htr_version → 6.3.1.

После сборки: scripts/check_nb_pkg_sync.py обязан дать 0 расхождений.
"""
from __future__ import annotations

import json
import re
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
SRC = REPO / "kaggle" / "kaggle_htr_v6.3.0.ipynb"
DST = REPO / "kaggle" / "kaggle_htr_v6.3.1.ipynb"

HEADER_V631 = """**v6.3.1 (2026-11-17, K-TEL-005..009 — сквозная телеметрия: ячейка 5b
и локальный бэкенд, по просьбе владельца «снимем подробные логи с 5b,
потом с 123 листов»):**
- **5b (K-TEL-005)**: приёмка пишет свой канал
  `logs/acceptance_telemetry.jsonl` — session (снимок конфигурации по
  /health ДО проверок), check (каждый чек с вердиктом), page
  (клиентская стена + метрики карточки), verdict (итог + упавшие чеки);
- **локальный бэкенд (K-TEL-006..008)**: тот же тихий контракт в
  `fsbooks/infra/telemetry.py` (no-op без init, глотает ошибки, ротация
  20 МБ): indexer_telemetry (session/page/breaker/finish — видно каждый
  ретрай, HTTP-код и срабатывание рубильника), client_telemetry
  (submit async/sync/cache, poll_fail серии, http_error коды),
  search_telemetry (реальные запросы → калибровка порогов K-SRCH);
  включается on_startup приложения, /api/state отдаёт backend_version;
- **экспорт (K-TEL-009)**: кнопка «Скачать телеметрию (zip)» в табе
  «Логи» локального UI → telemetry_local.zip (jsonl + логи). Прислать
  вместе с telemetry.zip этой ячейки — по ним будут писаться патчи
  скорости/качества/стабильности;
- версии: fsbooks_kaggle/gateway/конфиг = 6.3.1, кэш-ключ карточек v9
  НЕ менялся (модели и промпты не тронуты), миграций cfg.json нет;
- тесты: +38 (контракт локального модуля, IndexJob с эмуляцией «туннель
  умер» → breaker/finish(error), GatewayClient 530/401/404/poll_fail,
  приёмка PASS/FAIL/no-op, экспорт, поиск), вся сюита зелёная.

"""

CELL5B_OLD = "# ── 5b. Приёмка (v6.2.9 K-TST-001/002): ГЕЙТ перед полным прогоном ──"
CELL5B_NEW = ("# ── 5b. Приёмка (v6.3.1 K-TST-001/002 + K-TEL-005): ГЕЙТ перед\n"
              "# полным прогоном; ход приёмки пишется в\n"
              "# logs/acceptance_telemetry.jsonl (соберёт ячейка 9) ──")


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
    md["source"] = [HEADER_V631 + "".join(md["source"])]

    for c in nb["cells"]:
        if c.get("cell_type") != "code":
            continue
        src = "".join(c.get("source", []))
        # 5b: комментарий шапки
        if src.startswith(CELL5B_OLD):
            c["source"] = [CELL5B_NEW + src[len(CELL5B_OLD):]]
            continue
        # 9: телеметрия — добавить acceptance_report.json в EXTRA
        if "9. Телеметрия" in src and "EXTRA" in src:
            new = src.replace(
                "for name in ('vlm.log', 'reader.log', 'gateway.log', 'app.log'):",
                "EXTRA.append(Path('/kaggle/working/acceptance_report.json'))\n"
                "for name in ('vlm.log', 'reader.log', 'gateway.log', 'app.log'):")
            new = new.replace(
                "#   gateway_telemetry.jsonl  — стены страниц, пайр-гейт, in_flight",
                "#   gateway_telemetry.jsonl  — стены страниц, пайр-гейт, in_flight\n"
                "#   acceptance_telemetry.jsonl — ход приёмки 5b (v6.3.1: session/\n"
                "#     check/page/verdict) + acceptance_report.json рядом")
            new = new.replace(
                "# Ячейка пакует их + обычные логи в telemetry.zip — пришли его вместе\n"
                "# с vlm.log для следующей итерации настройки.",
                "# Ячейка пакует их + отчёты + обычные логи в telemetry.zip — пришли\n"
                "# его вместе с telemetry_local.zip из локального UI (кнопка\n"
                "# «Скачать телеметрию» в табе «Логи») для следующей итерации.")
            if new == src:
                print("ячейка 9 не изменена — якоря не найдены",
                      file=sys.stderr)
                return 3
            c["source"] = [new]
            continue

    nb["metadata"]["kaggle_htr_version"] = "6.3.1"
    nb["metadata"]["kaggle"]["title"] = "kaggle-htr-v6-kansa-prod"
    DST.write_text(json.dumps(nb, ensure_ascii=False, indent=1),
                   encoding="utf-8")
    print(f"готово: {DST.name}, writefile-модулей синхронизировано: "
          f"{n_synced}, ячеек: {len(nb['cells'])}")
    return 0


if __name__ == "__main__":
    sys.exit(build())
