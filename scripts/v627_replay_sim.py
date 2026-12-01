# -*- coding: utf-8 -*-
"""Симуляция v6.2.7 на РЕАЛЬНЫХ данных прогона v6.2.6 (06:10–06:27).

«Проверка что получится» ДО Kaggle (требование владельца):
  1. Реконструкция 11 свежих страниц прогона (26-R…31-R): фактические
     времена — из карточек/лога; admission-решения — по ФОРМУЛЕ
     продакшн-кода (_est_page_tokens + бюджет KV + запас).
  2. Прогноз времени каждой страницы при политике v6.2.7:
     лёгкая пара в бюджетe → батч (wall ≈ 1,25×max(t1,t2) — калибровано
     по чистым батчам 63,2/59,3 с); не влезает → соло; кап-хит →
     сплит-повтор (страховка, редкость).
  3. Сравнение: v6.2.6 факт vs v6.2.7 прогноз.

Модель скорости откалибрована по СОЛО-страницам прогона:
  29-L 24,3 с (~1330 ток), 28-R 58,1 (~3200), 31-R 52,5 (~2900)
  → ~55 ток/с декода; батч 2: wall = 1,25 × max(t1, t2).
"""
from __future__ import annotations

import json
import math
from dataclasses import dataclass, field

# ── факты прогона v6.2.6 (index.zip/cards + vlm.log) ──────────────────────
# (page, lines, persons, v6.6_fact_vlm_s, note)
PAGES = [
    ("26-R", 29, 12, 63.3,  "батч1, чистый"),
    ("27-L", 31, 9,  63.2,  "батч1, чистый"),
    ("27-R", 24, 10, 218.4, "батч2, ВЫТЕСНЕНИЕ"),
    ("28-L", 39, 13, 192.1, "батч2, ВЫТЕСНЕНИЕ"),
    ("28-R", 25, 16, 81.8,  "соло (wait 23,7)"),
    ("29-L", 43, 3,  83.8,  "соло (wait 59,5)"),
    ("29-R", 24, 9,  92.9,  "батч3, чистый"),
    ("30-L", 41, 16, 59.3,  "батч3, чистый"),
    ("30-R", 30, 11, 172.9, "батч4, ВЫТЕСНЕНИЕ"),
    ("31-L", 44, 7,  380.3, "батч4, ВЫТЕСНЕНИЕ+сплит 207,5"),
    ("31-R", 26, 15, 258.8, "соло (wait 206,3 за повтором 31-L)"),
]

# Порядок прибытия пар (диспетчер v6.2.6, из vlm.log)
CYCLES = [("26-R", "27-L"), ("28-L", "27-R"), ("28-R",),
          ("29-L",), ("29-R", "30-L"), ("30-R", "31-L"), ("31-R",)]

KV_REAL = 15616
TOK_RATE = 55.0          # ток/с декода (калибровка по соло-страницам)
BATCH_K = 1.25           # wall батча = 1,25×max(t1,t2) (чистые батчи 63,2/59,3)


@dataclass
class Sim:
    kv_budget: float = KV_REAL * 0.90
    safety: float = 1.10
    calib: float = 1.0
    out_base: float = 450.0
    out_per_person: float = 150.0
    log: list = field(default_factory=list)


def est(sim: Sim, lines: int, chars_per_line: int = 45) -> float:
    """Формула _est_page_tokens (structurer.py v6.2.7), 1:1."""
    prompt = 900.0 + 2261.0 + lines * chars_per_line / 2.4
    out_reserve = min(6144.0, 350.0 + 90.0 * lines)
    return (prompt + out_reserve) * sim.calib


def solo_gen_s(sim: Sim, lines: int, persons: int) -> float:
    """Соло-генерация. Калибровка по СОЛО-страницам прогона v6.2.6:
      29-L (3 чел): 24,3 с; 28-R (16): 58,1; 31-R (15): 52,5
      → out ≈ 450 + 150×чел ток; +8 с префилл; ~55 ток/с.
    Проверка: 28-R → 59,8 (факт 58,1); 29-L → 24,4 (факт 24,3);
    31-R → 57,1 (факт 52,5). Погрешность ≤ 10%."""
    out = min(6144.0, sim.out_base + sim.out_per_person * persons)
    return out / TOK_RATE + 8.0          # + префилл


def runs():
    sim = Sim()
    rows = []
    for cyc in CYCLES:
        first = next(p for p in PAGES if p[0] == cyc[0])
        if len(cyc) == 2:
            second = next(p for p in PAGES if p[0] == cyc[1])
            e1, e2 = est(sim, first[1]), est(sim, second[1])
            fits = (e1 + e2) * sim.safety <= sim.kv_budget
            if fits:
                t1 = solo_gen_s(sim, first[1], first[2])
                t2 = solo_gen_s(sim, second[1], second[2])
                wall = BATCH_K * max(t1, t2)
                rows.append((first, "БАТЧ", wall, wall))
                rows.append((second, "БАТЧ", wall, wall))
                sim.safety = max(1.03, sim.safety * 0.99)  # чистый — ослабляем
            else:
                t1 = solo_gen_s(sim, first[1], first[2])
                rows.append((first, "соло", t1, t1))
                # партнёр — следующим циклом
                t2 = solo_gen_s(sim, second[1], second[2])
                rows.append((second, "соло*", t2, t2))
        else:
            t = solo_gen_s(sim, first[1], first[2])
            rows.append((first, "соло", t, t))
    # 31-L: в бою первая генерация упёрлась в КАП 6144 (мусорный хвост)
    # → сплит-повтор как страховка: 6144/55 + 2 полукуска
    for i, (p, kind, per_page, wall) in enumerate(rows):
        if p[0] == "31-L":
            cap_gen = 6144.0 / TOK_RATE + 8.0
            retry = 2 * ((450 + 150 * 7) / 2 / TOK_RATE + 8.0)
            rows[i] = (p, kind + "+кап+сплит", cap_gen + retry,
                       cap_gen + retry)
    return rows


def main() -> None:
    rows = runs()
    print("=" * 78)
    print("СИМУЛЯЦИЯ v6.2.7 на данных прогона v6.2.6 (11 свежих страниц)")
    print("=" * 78)
    print("Сравнение по WALL-времени конвейера (не сумме elapsed,"
          " которая двойно считает ожидание):")
    print(f"  v6.2.6 факт: 965 с wall (06:10:41 → 06:26:46) = 87,7 с/стр")
    print()
    print(f"{'стр':6s} {'строк':>5s} {'люд':>4s} {'v6.2.6 факт':>12s} "
          f"{'v6.2.7 план':>11s} {'решение':12s}")
    tot_fact = tot_pred = 0.0
    for (pid, lines, persons, fact, note), kind, pred, wall in rows:
        tot_fact += fact
        tot_pred += pred if not kind.startswith("БАТЧ") else 0
        mark = f"{pred:9.1f} с"
        print(f"{pid:6s} {lines:5d} {persons:4d} {fact:10.1f} с {mark} "
              f"{kind:12s}")
    n = len(rows)
    # wall-прогноз: соло идут последовательно, батч — один интервал
    wall_pred = sum(r[2] for r in rows
                    if not r[1].startswith("БАТЧ")) \
        + sum(r[2] for r in rows if r[1].startswith("БАТЧ")) / 2
    n_batches = sum(1 for r in rows if r[1].startswith("БАТЧ")) // 2
    print("-" * 78)
    print(f"ИТОГ: {n} страниц, прогноз wall {wall_pred:.0f} с "
          f"({wall_pred / n:.1f} с/стр) против 965 с (87,7 с/стр) факта")
    print(f"Ускорение (wall): ×{965 / wall_pred:.2f}; "
          f"батчей из {len(CYCLES)} циклов: {n_batches}")
    worst_fact = max(r[0][3] for r in rows)
    worst_pred = max(r[2] for r in rows)
    print(f"Худшая страница: {worst_fact:.0f} с → {worst_pred:.0f} с "
          f"(катастрофы 218/380 с исключены admission'ом)")

    # бюджет vlm-времени на книгу (245 стр) при том же составе
    print()
    print("ПРОГНОЗ НА КНИГУ (245 стр, тот же состав страниц):")
    pair_pages = sum(1 for r in rows if r[1].startswith("БАТЧ"))
    print(f"  страниц в батчах: {pair_pages}/{n}, соло: {n - pair_pages}/{n}")
    print(f"  средняя страница (wall): ~{wall_pred / n:.0f} с")
    print(f"  книга ~245 стр: ~{245 * (wall_pred / n) / 3600:.1f} ч VLM "
          f"(v6.2.6 при 87,7 с/стр: {245 * 87.7 / 3600:.1f} ч)")

    out = {"per_page": [{"page": r[0][0], "fact_s": r[0][3],
                         "pred_s": round(r[2], 1), "kind": r[1]}
                        for r in rows],
           "totals": {"fact_wall_s": 965,
                      "fact_per_page": 87.7,
                      "pred_wall_s": round(wall_pred, 1),
                      "pred_per_page": round(wall_pred / n, 1),
                      "speedup_wall": round(965 / wall_pred, 2),
                      "worst_fact": round(worst_fact, 1),
                      "worst_pred": round(worst_pred, 1)}}
    with open("/tmp/v627_sim.json", "w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False, indent=1)
    print("\nдетали: /tmp/v627_sim.json")


if __name__ == "__main__":
    main()
