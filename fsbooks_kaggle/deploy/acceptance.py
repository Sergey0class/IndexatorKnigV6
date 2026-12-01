# -*- coding: utf-8 -*-
"""Приёмочный стенд v6.2.9 (K-TST-001/002) — ГЕЙТ перед полным прогоном.

ЗАЧЕМ. Требование владельца после прогона v6.2.5: «один раз нормально
потестировать, доказать что всё исправил, и ПОТОМ ТОЛЬКО ВНЕДРЯТЬ».
До сих пор протокол проверки был ТЕКСТОМ в README («прогоните 3
тяжёлые страницы и посмотрите...») — его никто не выполнял, а v6.2.5
отправил пользователю 45–55 с/стр на словах и 80 с/стр на деле.
Этот модуль превращает протокол в ИСПОЛНЯЕМЫЙ ГЕЙТ с вердиктом:

  PASS  → можно запускать полный прогон (отчёт лежит рядом);
  FAIL  → полный прогон запускать НЕЛЬЗЯ, в отчёте — причины.

ЧТО ПРОВЕРЯЕТ (каждый пункт — отдельный чек с деталем):
  A. /health до прогона: VLM жив, Qwen3-VL-4B, len ≥ 8192,
     out_style=refs (дефолт v6.2.8, K-OUT-005), эффективный
     max_tokens в коридоре 1536–3072 (норматив 2048; ловит и старый
     4096/6144 из непромигрированного cfg.json), окно 6–15 с,
     KV-бюджет admission ≥ 13000 (K-ADM-002, источник виден в детале);
  B. страницы гоняются ПАРАМИ (как реальный indexer, concurrency=2),
     force=True — мимо кэша;
  C. по каждой странице: ok, vlm.ok, нет ошибочных сплитов/обрезок
     (v6.2.9/K-TST-002: ШТАТНОЕ чанкование плотных страниц — пометка
     «— плотная» — провалом НЕ считается; ловим только обрезки
     лимитом и битые ответы), записи в ожидаемом диапазоне,
     source_lines валидны;
  D. скорость: средняя ГЕНЕРАЦИЯ (цикл cyc_s + пост gen_s, без
     очереди) в бюджете — дефолт 90 с для refs-стиля (контрольный
     прогон v6.2.8: 22,5 с; прогноз T4: 35–50 с; full требовал 120+);
  E. СВИДЕТЕЛЬ БАТЧИНГА: счётчики диспетчера до/после — если ≥ 2
     свежих страниц, а batched == 0, гейт ПРОВАЛЕН; рядом печатаются
     счётчики admission (допущено/отклонено и почему — критерий
     K-ADM-004: сумма топ-max_num_seqs worst × 1,05 ≤ KV): тяжёлая
     пара соло — легитимно, ноль допусков при живых парах — нет.

Запуск (ноутбук, ячейка «Приёмка»):
    from fsbooks_kaggle.deploy.acceptance import run_acceptance
    rep = run_acceptance(
        images=[("0020", "/kaggle/input/kazan-1908/0020.jpg"), ...],
        doc_type="метрика", book="Kazan. Birth Records 1908 (1908)")

CLI: python -m fsbooks_kaggle.deploy.acceptance --dir DIR --pages a.jpg,b.jpg

Страницы для контроля — ТЕ ЖЕ, что ломались в боях: 0020-L/0020-R
(сплиты v6.2.4), 0023 (мусорная R-половина с колонками, 0023-R:
мега-запись + год 1846), 0021-L. Ожидания по записям задаются
аргументом expected; дефолт — широкий диапазон 1..6.
"""
from __future__ import annotations

import argparse
import base64
import json
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path

import requests

from ..services.telemetry import get_writer as _tel_writer

# v6.3.1 (K-TEL-005): тихая телеметрия приёмки — отдельный канал
# acceptance_telemetry.jsonl рядом с vlm/reader/gateway. По нему ход
# приёмки (конфиг/чеки/постраничные стены/вердикт) восстанавливается
# без stdout ноутбука.
_TEL = _tel_writer("acceptance_telemetry")
ACCEPTANCE_VERSION = "6.3.3"

# Пороговые значения по умолчанию. Меняются параметрами run_acceptance —
# чтобы не править код ради другого бюджета.
DEF_GATEWAY = "http://127.0.0.1:8000"
DEF_GEN_BUDGET_S = 90.0      # v6.2.8: refs-стиль (прогноз T4 35–50 с; full требовал 120+)
DEF_EXPECTED_RANGE = (1, 6)
_TOKEN_CACHE: list[str] = []   # api_token.txt шлюза (один раз)


def _api_token(work_dir: str = "/kaggle/working") -> str:
    if _TOKEN_CACHE:
        return _TOKEN_CACHE[0]
    try:
        tok = (Path(work_dir) / "api_token.txt").read_text(
            encoding="utf-8").strip()
    except Exception:
        tok = ""
    _TOKEN_CACHE.append(tok)
    return tok


def _b64(path: str) -> str:
    return base64.b64encode(Path(path).read_bytes()).decode()


class _Checks:
    """Сбор чеков с вердиктом: каждый чек — (id, ok, detail)."""

    def __init__(self) -> None:
        self.items: list[dict] = []

    def add(self, cid: str, ok: bool, detail: str = "") -> bool:
        self.items.append({"id": cid, "ok": bool(ok), "detail": detail})
        mark = "✓" if ok else "✗"
        print(f"  [{mark}] {cid}: {detail}")
        # v6.3.1 (K-TEL-005): каждый чек — в телеметрию (как есть,
        # деталь обрезана — отчёт JSON остаётся полным источником)
        _TEL.log("check", id=cid, ok=bool(ok), detail=str(detail)[:300])
        return bool(ok)

    @property
    def failed(self) -> list[dict]:
        return [c for c in self.items if not c["ok"]]


def _health(gateway: str, token: str) -> dict:
    r = requests.get(gateway + "/health", timeout=15,
                     headers={"X-API-Key": token} if token else {})
    r.raise_for_status()
    return r.json()


def _ocr(gateway: str, token: str, page_id: str, image_b64: str,
         doc_type: str, book: str, force: bool = True) -> dict:
    r = requests.post(
        gateway + "/ocr",
        json={"image_b64": image_b64, "page_id": page_id, "book": book,
              "doc_type": doc_type, "mode": "htr+vlm", "force": force},
        timeout=1800, headers={"X-API-Key": token} if token else {})
    r.raise_for_status()
    return r.json()


def _card_of(resp: dict) -> dict:
    return resp.get("card") or resp or {}


def _split_notes(card: dict) -> list[str]:
    notes = ((card.get("data") or {}).get("review") or {}).get("vlm_notes") or []
    bad = ("разбит", "обрезан", "битый")
    # v6.2.9 (K-TST-002): «страница разбита на N части (X строк) —
    # плотная» — ШТАТНОЕ чанкование плотных страниц (P2-5: >65 строк
    # режутся на 2 куска ради вертикальных пикселей), а не сплит по
    # лимиту токенов (K-OUT-001). Слово «плотная» — маркер фичи:
    # ошибочные сплиты («ответ VLM обрезан/битый … кусок разбит на N
    # части») его не содержат. Контрольный прогон 2026-11-16: 0005
    # (72 строки) — ложный FAIL именно из-за отсутствия фильтра.
    return [str(n) for n in notes
            if any(b in str(n) for b in bad) and "плотная" not in str(n)]


def _gen_eff(vlm: dict) -> float:
    """Эффективное время VLM страницы: генерации цикла + пост.

    v6.2.9: K-POST-001 развёл фазы по потокам — первые генерации
    исполняет диспетчер (meta.cyc_s), пост-обработка — поток
    вызывающего (meta.gen_s; в контрольном прогоне v6.2.8 он был
    0,0–0,2 с и чек случайно падал на elapsed из-за falsy-0).
    Старые карточки без cyc_s: elapsed − wait.
    """
    cyc = float(vlm.get("cyc_s") or 0)
    post = float(vlm.get("gen_s") or 0)
    if cyc + post <= 0:
        return max(0.0, float(vlm.get("elapsed_s") or 0)
                   - float(vlm.get("wait_s") or 0))
    return cyc + post


def _records_bad_refs(card: dict) -> int:
    data = card.get("data") or {}
    n = len(data.get("raw_lines") or [])
    bad = 0
    for r in data.get("records") or []:
        sl = r.get("source_lines") or []
        if not sl or any(not isinstance(x, int) or x < 1 or x > n
                         for x in sl):
            bad += 1
    return bad


def run_acceptance(images: list[tuple[str, str]], doc_type: str,
                   book: str, gateway: str = DEF_GATEWAY,
                   gen_budget_s: float = DEF_GEN_BUDGET_S,
                   expected: dict[str, tuple[int, int]] | None = None,
                   force: bool = True, report_path: str | None = None,
                   out_dir: str = "/kaggle/working") -> dict:
    """Прогнать приёмочные страницы и вынести вердикт.

    images: [(page_id, путь к файлу), ...] — пары НЕ обязаны быть
    половинками одного разворота, но 2+ страницы нужны для чека
    батчинга (гоняются по 2 одновременно, как indexer.concurrency=2).
    Возвращает отчёт dict; verdict == "PASS" → полный прогон разрешён.
    """
    expected = expected or {}
    report: dict = {"ts": datetime.now().isoformat(timespec="seconds"),
                    "gateway": gateway, "book": book, "pages": [],
                    "checks": [], "verdict": "FAIL"}
    token = _api_token(out_dir)
    ck = _Checks()
    t_all = time.time()
    print(f"ПРИЁМКА v{ACCEPTANCE_VERSION} · {report['ts']} · "
          f"{len(images)} страниц(ы)")

    # ── A: /health до прогона ─────────────────────────────────────────
    print("A. Конфигурация конвейера")
    try:
        h0 = _health(gateway, token)
    except Exception as e:
        ck.add("A.gateway", False, f"нет связи со шлюзом: {e}")
        report["checks"] = ck.items
        _finish(report, ck, report_path)
        return report
    vdet = h0.get("vlm_details") or {}
    eff = h0.get("vlm_effective") or {}
    # v6.3.1 (K-TEL-005): сессия приёмки — снимок конфигурации, ПО
    # которому гоняются страницы (ловит рассинхрон cfg ещё до прогона);
    # пишется ДО чеков, чтобы событие было первым в канале
    _TEL.log("session", acceptance=ACCEPTANCE_VERSION, gateway=gateway,
             book=book, n_pages=len(images),
             gen_budget_s=float(gen_budget_s),
             health={"version": h0.get("version"),
                     "model": vdet.get("model"),
                     "max_len": vdet.get("max_len"),
                     "out_style": eff.get("out_style"),
                     "max_tokens": eff.get("max_tokens"),
                     "batch_wait_s": eff.get("batch_wait_s"),
                     "kv_budget": eff.get("kv_budget")})
    ck.add("A.gateway", True, f"шлюз v{h0.get('version', '?')} жив")
    ck.add("A.vlm_up", bool((h0.get("backends") or {}).get("vlm")),
           f"VLM: {vdet.get('model', '?')} len={vdet.get('max_len')}")
    if (h0.get("backends") or {}).get("vlm"):
        ck.add("A.model", "4B" in str(vdet.get("model", "")),
               str(vdet.get("model")))
        ck.add("A.max_len", int(vdet.get("max_len") or 0) >= 8192,
               f"max_len={vdet.get('max_len')}")
        # K-CFG-001/K-OUT-005: refs — дефолт v6.2.8; старый cfg.json
        # (full/4096/6144) ловится ЗДЕСЬ, до потери часов на прогоне
        ck.add("A.out_style", str(eff.get("out_style")) == "refs",
               f"out_style={eff.get('out_style')} (дефолт v6.2.8 — refs; "
               f"full — только осознанный откат владельца)")
        mt = int(eff.get("max_tokens") or 0)
        ck.add("A.max_tokens", 1536 <= mt <= 3072,
               f"effective.max_tokens={mt} (refs-норматив 2048; "
               f"cfg={eff.get('cfg_max_tokens')} — 4096/6144 = старый "
               f"конфиг, миграция не прошла)")
        bw = float(eff.get("batch_wait_s") or 0)
        ck.add("A.batch_window", 6 <= bw <= 15,
               f"batch_wait_s={bw} (v6.2.8: 12 — пары приходят вместе "
               f"через барьер 30 с; 20 = cfg до миграции)")
        kv = int(eff.get("kv_budget") or 0)
        kv_src = str(eff.get("kv_source") or "?")
        ck.add("A.kv_budget", kv >= 13000,
               f"kv_budget={kv} ({kv_src}; наблюдённые сессии T4: "
               f"14128/15616; фоллбек 13000 безопасен, но замечаем)")
        # v6.3.3 (FIX-A): антицикловые рычаги активны? Инцидент
        # 2026-11-20 (Ефановка 7-R/7-L: 753/921 с) — каскад повторов
        # без этих трёх ключей; приёмка обязана ловить их отключение
        pd = float(eff.get("page_deadline_s") or 0)
        ck.add("A.loop_guard", 600 <= pd <= 880,
               f"page_deadline_s={pd} (780 = timeout_vlm_s 900 − запас; "
               f"0 = каскад без ограничений — инцидент 7-L)")
        erp = int(eff.get("extended_retry_per_page") or 0)
        ck.add("A.retry_budget", 0 <= erp <= 2,
               f"extended_retry_per_page={erp} (1 — один расширенный "
               f"повтор на страницу; 7-L набрал 4 и 921 с)")
        lt = float(eff.get("loop_temperature") or 0)
        ck.add("A.loop_temp", 0.05 <= lt <= 0.5,
               f"loop_temperature={lt} (0.2 — антицикловый повтор; "
               f"0 = повтор даст тот же цикл)")
    disp0 = h0.get("vlm_dispatch") or {}
    gate0 = h0.get("pair_gate") or {}
    adm0 = h0.get("vlm_admission") or {}
    report["dispatch_before"] = disp0
    report["pair_gate_before"] = gate0
    report["admission_before"] = adm0

    # ── B: страницы парами, force ─────────────────────────────────────
    print("B. Прогон страниц (парами, force=да)")
    results: list[tuple[str, dict]] = []
    walls: dict[str, float] = {}
    t_all = time.time()

    def _ocr_timed(pid: str, path: str) -> dict:
        """v6.3.1 (K-TEL-005): клиентская стена страницы — от отправки
        до ответа (содержит и ожидание в очереди шлюза — это честная
        стена глазами локального индексатора)."""
        t = time.time()
        try:
            resp = _ocr(gateway, token, pid, _b64(path), doc_type, book,
                        force)
            walls[pid] = round(time.time() - t, 1)
            return resp
        except Exception:
            walls[pid] = round(time.time() - t, 1)
            raise

    for i in range(0, len(images), 2):
        pair = images[i:i + 2]
        with ThreadPoolExecutor(max_workers=len(pair)) as ex:
            futs = {ex.submit(_ocr_timed, pid, path): pid
                    for pid, path in pair}
            for fut in futs:
                pass
            for fut, pid in list(zip(list(futs), [p for p, _ in pair])):
                try:
                    results.append((pid, fut.result()))
                except Exception as e:               # pragma: no cover
                    results.append((pid, {"ok": False, "error": str(e)[:200]}))
    wall_s = round(time.time() - t_all, 1)

    # ── C/D: постраничные проверки ────────────────────────────────────
    print("C. Качество и скорость по страницам")
    gens: list[float] = []
    waits: list[float] = []
    n_split_notes_total = 0
    for pid, resp in results:
        card = _card_of(resp)
        data = card.get("data") or {}
        vlm = (data.get("meta") or {}).get("vlm") or {}
        recs = data.get("records") or []
        sn = _split_notes(card)
        n_split_notes_total += len(sn)
        lo, hi = expected.get(pid, DEF_EXPECTED_RANGE)
        gen = _gen_eff(vlm)
        wait = float(vlm.get("wait_s") or 0)
        gens.append(gen)
        waits.append(wait)
        page_rec = {"page_id": pid, "ok": bool(card.get("ok")),
                    "vlm_ok": bool(vlm.get("ok")),
                    "records": len(recs), "gen_s": gen, "wait_s": wait,
                    "cyc_s": vlm.get("cyc_s"),
                    "post_s": vlm.get("gen_s"),
                    "elapsed_s": vlm.get("elapsed_s"),
                    "split_notes": sn,
                    "bad_refs": _records_bad_refs(card),
                    "error": resp.get("error") or card.get("error")}
        report["pages"].append(page_rec)
        # v6.3.1 (K-TEL-005): постранично — клиентская стена + серверные
        # метрики карточки в одном событии
        _TEL.log("page", page_id=pid, ok=page_rec["ok"],
                 records=len(recs), wall_s=walls.get(pid),
                 gen_s=round(gen, 1) if gen else gen,
                 wait_s=round(wait, 1) if wait else wait,
                 cyc_s=vlm.get("cyc_s"),
                 n_split_notes=len(sn),
                 bad_refs=page_rec["bad_refs"],
                 error=(str(page_rec["error"] or "")[:200] or None))
        print(f"  · {pid}: ok={page_rec['ok']} записей={len(recs)} "
              f"gen={gen:.0f}с (цикл {vlm.get('cyc_s') or '—'} + пост "
              f"{vlm.get('gen_s') if vlm.get('gen_s') else 0}) "
              f"wait={wait:.0f}с сплитов={len(sn)}")
        ck.add(f"C.{pid}.ok", page_rec["ok"] and page_rec["vlm_ok"],
               str(page_rec["error"] or "ok")[:120])
        ck.add(f"C.{pid}.records", lo <= len(recs) <= hi,
               f"записей {len(recs)}, ожидается {lo}..{hi}")
        ck.add(f"C.{pid}.no_splits", not sn,
               "; ".join(sn)[:120] or "без сплитов/обрезок")
        ck.add(f"C.{pid}.refs", page_rec["bad_refs"] == 0,
               f"битых source_lines: {page_rec['bad_refs']}")
    if gens:
        avg_gen = sum(gens) / len(gens)
        avg_wait = sum(waits) / len(waits)
        report["summary"] = {"wall_s": wall_s, "avg_gen_s": round(avg_gen, 1),
                              "avg_wait_s": round(avg_wait, 1),
                              "pages": len(gens)}
        ck.add("D.gen_budget", avg_gen <= gen_budget_s,
               f"средняя ГЕНЕРАЦИЯ {avg_gen:.0f} с ≤ бюджета "
               f"{gen_budget_s:.0f} с (wait в среднем {avg_wait:.0f} с "
               f"в бюджет не входит — это очередь, не GPU)")
    else:
        ck.add("D.gen_budget", False, "ни одной страницы не прошло")

    # ── E: свидетель батчинга ─────────────────────────────────────────
    print("E. Батчинг и admission (счётчики диспетчера VLM)")
    try:
        h1 = _health(gateway, token)
        disp1 = h1.get("vlm_dispatch") or {}
        gate1 = h1.get("pair_gate") or {}
        adm1 = h1.get("vlm_admission") or {}
    except Exception:                                # pragma: no cover
        disp1, gate1, adm1 = {}, {}, {}
    report["dispatch_after"] = disp1
    report["pair_gate_after"] = gate1
    report["admission_after"] = adm1
    d_cycles = int(disp1.get("cycles") or 0) - int(disp0.get("cycles") or 0)
    d_batched = int(disp1.get("batched") or 0) - int(disp0.get("batched") or 0)
    d_pages = int(disp1.get("pages") or 0) - int(disp0.get("pages") or 0)
    d_paired = int(gate1.get("paired") or 0) - int(gate0.get("paired") or 0)
    d_adm_ok = int(adm1.get("admit_ok") or 0) - int(adm0.get("admit_ok") or 0)
    d_adm_rej = (int(adm1.get("admit_reject") or 0)
                 - int(adm0.get("admit_reject") or 0))
    if d_pages >= 2:
        last_adm = str(adm1.get("last") or "")
        ck.add("E.batched", d_batched >= 1,
               f"циклов {d_cycles}, из них батчей {d_batched} "
               f"(страниц {d_pages}, спарено шлюзом {d_paired}; "
               f"admission: допущено {d_adm_ok}, отклонено {d_adm_rej}"
               + (f"; последний: {last_adm}" if last_adm else "")
               + ") — ноль батчей на 2+ страниц = батчинг не работает")
    else:
        ck.add("E.batched", True,
               "одиночная страница — чек батчинга не применим")

    # ── вердикт ────────────────────────────────────────────────────────
    _finish(report, ck, report_path)
    return report


def _finish(report: dict, ck: _Checks,
            report_path: str | None) -> None:
    report["checks"] = ck.items
    report["verdict"] = "PASS" if not ck.failed else "FAIL"
    # v6.3.1 (K-TEL-005): итог приёмки — вердикт + упавшие чеки
    summ = report.get("summary") or {}
    _TEL.log("verdict", verdict=report["verdict"],
             failed=[c["id"] for c in ck.failed],
             n_checks=len(ck.items),
             wall_s=summ.get("wall_s"),
             avg_gen_s=summ.get("avg_gen_s"),
             pages=summ.get("pages", len(report.get("pages") or [])))
    print("=" * 70)
    if report["verdict"] == "PASS":
        print("ВЕРДИКТ: PASS — можно запускать полный прогон.")
    else:
        print("ВЕРДИКТ: FAIL — полный прогон запускать НЕЛЬЗЯ. Причины:")
        for c in ck.failed:
            print(f"  ✗ {c['id']}: {c['detail']}")
    path = report_path or "/kaggle/working/acceptance_report.json"
    try:
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        Path(path).write_text(
            json.dumps(report, ensure_ascii=False, indent=1),
            encoding="utf-8")
        print(f"Отчёт: {path}")
    except Exception as e:                            # pragma: no cover
        print(f"отчёт не записан: {e}")


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        description="Приёмочный стенд: PASS/FAIL перед полным прогоном")
    ap.add_argument("--dir", required=True, help="каталог с JPG страниц")
    ap.add_argument("--pages", required=True,
                    help="файлы через запятую: 0020.jpg,0023.jpg")
    ap.add_argument("--doc-type", default="метрика")
    ap.add_argument("--book", default="")
    ap.add_argument("--gateway", default=DEF_GATEWAY)
    ap.add_argument("--gen-budget", type=float, default=DEF_GEN_BUDGET_S)
    ap.add_argument("--out", default="/kaggle/working/acceptance_report.json")
    args = ap.parse_args(argv)
    images = []
    for name in args.pages.split(","):
        name = name.strip()
        if name:
            pid = Path(name).stem
            images.append((pid, str(Path(args.dir) / name)))
    rep = run_acceptance(images, args.doc_type, args.book,
                         gateway=args.gateway,
                         gen_budget_s=args.gen_budget,
                         report_path=args.out)
    return 0 if rep["verdict"] == "PASS" else 1


if __name__ == "__main__":
    sys.exit(main())