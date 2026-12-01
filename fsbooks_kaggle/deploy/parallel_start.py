# -*- coding: utf-8 -*-
"""Сводное ожидание готовности ПАРАЛЛЕЛЬНО стартовавших сервисов.

5.3.0 (Problem 4, жалоба пользователя: ячейка «5) Запуск конвейера +
туннель» стартует 8 минут). Причина — не медленные модели, а СТРОГО
ПОСЛЕДОВАТЕЛЬНЫЙ запуск: reader (GPU 1, 73 с) → структурировщик
(GPU 0, ~4,5 мин) → gateway (~5 с) → туннель (10–90 с) ≈ 6,5–8 минут,
хотя reader и VLM сидят на РАЗНЫХ GPU и не мешают друг другу. Теперь все
процессы стартуют одновременно и ждутся одним сводным циклом: время
запуска = самому тяжёлому компоненту (~4,5–5 мин на T4).

5.3.2 (проверка запуска 2026-11-11 04:30): у структурировщика ready
означает «попытка загрузки ЗАКОНЧИЛАСЬ», а не «получилось» — при
провале /health отдаёт ready=True, ok=False, и wait_all печатал
ложный «[vlm] ✓» (живой прогон: конвейер тихо деградировал в htr,
пока пользователь не полез в logs/vlm.log). Спека с expect_ok=True
теперь фиксирует провал СРАЗУ — без ожидания дедлайна — и показывает
error из /health.

Логика ожидания — ЧИСТАЯ (без сети/процессов): подменяемые sleep/now/
fetch-коллбеки, тестируется юнит-тестами.
"""
from __future__ import annotations

import json
import time


def wait_all(specs: list[dict], *, poll_s: float = 3.0,
             sleep=time.sleep, now=time.monotonic,
             say=print) -> dict[str, dict]:
    """Ждать готовности всех компонентов, опрашивая их параллельно.

    specs — список dict с ключами (все коллбеки уже привязаны к своему
    компоненту вызывающим кодом):
      name         — идентификатор (для печати и результата)
      deadline_s   — бюджет от ОБЩЕГО старта, сек
      health       — Callable[[], dict | None]: None = ещё не отвечает;
                     dict = ответил (готовность проверяет expect_ready)
      expect_ready — True: нужен js["ready"]; False: любого ответа хватает
                     (gateway /health не имеет поля ready)
      expect_ok    — 5.3.2: True — готовность требует ещё и js["ok"]
                     (VLM: ready=True и ok=False значит «попытка
                     закончилась провалом» — фиксируем ✗ сразу, не
                     крутим цикл до дедлайна; поля ok в ответе нет —
                     старое поведение, ok=True — обычный ✓)
      is_dead      — Callable[[], bool]: процесс умер (fetch больше не зовём)
      dead_note    — Callable[[], str]: что напечатать при смерти (хвост
                     лога и т.п.)
      url          — Callable[[], str]: добыча разового результата
                     (URL туннеля из tunnel.log); непустая строка = готово

    Возвращает dict name -> {"ok": bool, "elapsed_s": float[, "url": str]}.
    Гарантия завершения: у каждого компонента есть deadline, цикл не
    крутится дольше max(deadline_s) + poll_s.
    """
    specs = list(specs)
    done: dict[str, dict] = {}
    t0 = now()
    while True:
        pending = [s for s in specs if s["name"] not in done]
        if not pending:
            return done
        sleep(poll_s)
        elapsed = now() - t0
        for s in pending:
            name = s["name"]
            # 1) процесс умер — фиксируем, дальше не опрашиваем
            is_dead = s.get("is_dead")
            if is_dead is not None and is_dead():
                note_fn = s.get("dead_note")
                say(f"[{name}] УМЕР "
                    f"{note_fn() if note_fn else ''}".rstrip())
                done[name] = {"ok": False, "elapsed_s": elapsed}
                continue
            # 2) разовая добыча (туннельный URL)
            url_fn = s.get("url")
            if url_fn is not None:
                url = url_fn()
                if url:
                    say(f"[{name}] ✓ за {elapsed:.0f} с: {url}")
                    done[name] = {"ok": True, "elapsed_s": elapsed,
                                  "url": url}
                elif elapsed > float(s["deadline_s"]):
                    say(f"[{name}] ✗ URL не поймался за {s['deadline_s']} с "
                        "— смотри лог туннеля")
                    done[name] = {"ok": False, "elapsed_s": elapsed}
                continue
            # 3) health-опрос
            js = None
            fetch = s.get("health")
            if fetch is not None:
                try:
                    js = fetch()
                except Exception:                     # pragma: no cover
                    js = None
            # готовность: ответ есть И (готов ИЛИ ответа любого вида
            # достаточно — gateway). Таймаут проверяем ОТДЕЛЬНО: сервис,
            # который отвечает ready=False (грузится), тоже обязан
            # упереться в дедлайн, а не крутить цикл вечно.
            # 5.3.2: expect_ok — ready=True при ok=False это КОНЕЧНЫЙ
            # провал (структурировщик закончил попытки и не поднялся):
            # ждать дальше нечего, дедлайн жечь бессмысленно.
            if (js is not None and s.get("expect_ok")
                    and js.get("ready") and "ok" in js
                    and not js.get("ok")):
                err = str(js.get("error") or "")[:160]
                say(f"[{name}] ✗ за {elapsed:.0f} с: ready, но не ok"
                    f"{' — ' + err if err else ''}")
                done[name] = {"ok": False, "elapsed_s": elapsed,
                              "error": err}
                continue
            if (js is not None
                    and (not s.get("expect_ready", True)
                         or js.get("ready"))):
                try:
                    brief = json.dumps(js, ensure_ascii=False)[:180]
                except Exception:                     # pragma: no cover
                    brief = str(js)[:180]
                say(f"[{name}] ✓ за {elapsed:.0f} с: {brief}")
                done[name] = {"ok": True, "elapsed_s": elapsed}
            elif elapsed > float(s["deadline_s"]):
                say(f"[{name}] ✗ timeout {s['deadline_s']} с — "
                    "смотри логи в /kaggle/working/logs/")
                done[name] = {"ok": False, "elapsed_s": elapsed}


def summarize(done: dict[str, dict], started_at: float,
              *, now=time.monotonic, say=print) -> bool:
    """Итоговая сводка запуска. True — все компоненты готовы.

    Печатает время каждого и общий итог; готовность — по ok-флагам.
    """
    ok_all = all(v.get("ok") for v in done.values()) and bool(done)
    total = now() - started_at
    marks = {True: "✓", False: "✗"}
    for name, v in done.items():
        say(f"  {name:10} {marks[bool(v.get('ok'))]} "
            f"{v.get('elapsed_s', 0.0):.0f} с")
    say(f"  {'итого':10}   {total:.0f} с")
    return ok_all