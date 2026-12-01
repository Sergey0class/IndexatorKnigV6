"""Шлюз (CPU): /ocr /ocr/async /ocr/result /ocr/batch /health /metrics.

Сервисы на 127.0.0.1 (читатель :9002, структурировщик :9001) поднимаются
отдельно через fsbooks_kaggle.deploy.runner — этот процесс только собирает
карточку v3 и чекпоинтит. Кэш sha256 (4b) и durable queue (4c) — надстройки
над pipeline.

v5.0 (Problem 2, боевой лог 2026-11-10): асинхронный режим для длинных
запросов через Cloudflare. Синхронный POST /ocr висит 30–260 с на страницу —
прокси Cloudflare рвёт такие запросы (HTTP 524), эфемерный trycloudflare
умирает целиком (530). Теперь: POST /ocr/async отвечает мгновенно job_id,
работа идёт в фоне (EXEC), результат забирается короткими опросами
GET /ocr/result/{job_id} — все HTTP-запросы короткие, резать нечего.

v5.2.0 (Problem 3, тот же живой прогон): связка «качество + JSON-ошибки».
VLM резал JSON на лимите токенов (Expecting ',' delimiter) → 8 слепых
повторов по ~2 мин → 524. Чинится тремя слоями: (1) structurer —
salvage обрезанного ответа + ОДИН умный повтор с расширенным лимитом
вместо слепых; (2) reader_surya — уверенность TrOCR теперь считается
из токен-logprob (sequences_scores при greedy пуст) и расхождение
флагает строку только при уверенном НЕ-галлюцинированном втором
мнении (было 90% строк на проверку); (3) карточки v5 → v6: старые
карточки с мусорными флагами/одной записью не выдаются из кэша.
"""
from __future__ import annotations

import json
import logging
import os
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import requests
import uvicorn
from fastapi import FastAPI, HTTPException, Request
from pydantic import BaseModel

from .assemble import assemble, profile_for, safe_name
from .cache import ShaCache
from .queue import JobsDB
from ..services.telemetry import get_writer as _tel_writer

# v6.3.0 (K-TEL-003): тихая телеметрия шлюза
_TEL = _tel_writer("gateway_telemetry")

log = logging.getLogger("gateway")
logging.basicConfig(level=logging.INFO,
                    format="%(asctime)s %(levelname)s gateway: %(message)s")

# 4.0.4: VLM на T4 — fp16-лестница по KV-потолку (4B@4096) +
# ensure_libcuda_link для FlashInfer; карточки с упавшим VLM не
# пишутся в кэш, ключ кэша v5.
# 4.0.5: для Qwen3-VL — только авто-attention (явный override роняет
# ViT-конструктор в vLLM 0.11.1) + честный VRAM в /health (device-уровень).
# 4.0.6: structured outputs по-настоящему: в vLLM уходит JSON Schema
# (не пример-словарь; xgrammar компилировал пример в «любой JSON»),
# лестница structured_outputs → guided_decoding → guided_json → plain
# с логированием отказов.
# 5.0.0 (Problem 2): асинхронный режим /ocr/async + /ocr/result/{id} —
# лекарство от Cloudflare 524/530 на длинных запросах.
# 5.2.0 (Problem 3): salvage JSON + умный повтор (structurer), гейт
# флагов по conf_b TrOCR + детектор церковнославянских галлюцинаций
# (reader_surya), бамп ключа кэша v5 → v6.
# 5.3.0 (Problem 4): параллельный старт сервисов — deploy/parallel_start
# (wait_all/summarize), ячейка «Запуск» поднимает reader+vlm+gateway+
# туннель одновременно; кэш не менялся, ключ остаётся v6.
# 5.3.1 (финальный обзор): умный повтор структурировщика ЧЕСТНО расширяет
# лимит токенов (cap=False в _generate + headroom без min с cfg_tokens —
# раньше повтор генерировал тот же обрезок). Прочее — чисто версии.
# 5.3.2 (проверка запуска 2026-11-11): ложный «[vlm] ✓» при провале
# (ready=true, ok=false) — wait_all получил expect_ok; осиротевшие
# EngineCore (~10,9 ГБ на GPU) — killpg-группы + gpu-гигиена nvidia-smi
# в ячейке запуска; лестница VLM режет gpu_memory_utilization по свободной
# памяти (пол 0.25), а не бьётся трижды в потолок 0.90×total.
# v6.2.5 (K-GPU-002): /health теперь отвечает раскладкой GPU (layout),
# деталями VLM (model/max_len/vram) и кумулятивными секундами фаз
# (phase: pages/htr_s/vlm_s) — видно, чем занята каждая видюха и где
# узкое место, без гадания по мониторам Kaggle.
# v6.2.6 (K-PAIR-001/K-OBS): разбор прогона v6.2.5 показал — диспетчер
# VLM собрал в батч лишь 1 пару из 9: страницы приходят в /structure с
# разбегом 8–24 с (HTR переменной длительности + сериализация читателя),
# а окно диспетчера открывается в момент прибытия ПЕРВОЙ. Теперь шлюз
# сам спаривает: обе страницы пары (workers=2) ДОЖИДАЮТСЯ друг друга
# после чтения и отправляют /structure одновременно — диспетчер
# гарантированно собирает их в один батч. Плюс /structure теперь
# возвращает wait_s (очередь) и gen_s (генерация) — карта потерь
# времени видна в каждой карточке.
VERSION = "6.3.3"

# ─────────────────────────── module-level state ───────────────────────────

WORK: Path = Path("/kaggle/working")
CFG: dict = {}
TOKEN: str = ""
PROFILES: dict = {}
OUT: Path = Path("/kaggle/working/out")
PIPE: dict = {}
RCFG: dict = {}
READER: str = "http://127.0.0.1:9002"
VLM: str = "http://127.0.0.1:9001"
EXEC: ThreadPoolExecutor | None = None
_CACHE: ShaCache | None = None
_JOBS: JobsDB | None = None
_INITIALIZED = False

STATS = {"done": 0, "errors": 0, "in_flight": 0, "last": "",
         "cache_hits": 0}
# v6.2.5 (K-GPU-002): кумулятивные секунды по фазам — видно, чем
# занята каждая GPU (HTR — короткие вспышки на GPU 1, VLM — основной
# поток работы на GPU 0). Отдельно от STATS: тесты его clear()-ают.
_PHASE = {"pages": 0, "htr_s": 0.0, "vlm_s": 0.0,
          "vlm_wait_s": 0.0, "vlm_gen_s": 0.0}
_STATS_LOCK = threading.Lock()
_IO_LOCK = threading.Lock()
_VLM_STATE = {"checked_at": 0.0, "ok": None, "error": ""}
_VLM_LOCK = threading.Lock()
_INIT_LOCK = threading.Lock()

# v6.2.6 (K-PAIR-001): барьер спаривания /structure-запросов. Счётчик
# входов: нечётный по счёту ждёт следующего не дольше pair_wait_s
# (cfg pipeline.pair_wait_s, дефолт 12 с) — при его прибытии оба
# отпускаются ОДНОВРЕМЕННО и диспетчер VLM собирает их в батч наверняка.
# Таймаут — соло (хвост нечётной длины, одиночный force-запрос).
_PAIR_GATE = {"count": 0, "cv": threading.Condition(),
              "paired": 0, "timed_out": 0}


def _pair_gate(page_id: str) -> float:
    """K-PAIR-001: подождать соседа по слоту перед POST /structure.

    Вызывается ПОСЛЕ /read (страница готова к структурированию) и ТОЛЬКО
    в режиме htr+vlm при живом VLM. Ждём ≤ pair_wait_s; сосед пришёл —
    оба ушли вдвоём (счётчик paired); не пришёл — идём одни (timed_out,
    диспетчер сам решает, ждать ли ему окно).

    v6.3.0 (K-TEL-003): возвращает фактическое время ожидания и пишет
    событие в телеметрию — в прогоне 2026-11-16 пропуски пар были
    невидимы (4 соло из 44 циклов VLM).
    """
    t0 = time.monotonic()
    paired = False
    try:
        wait_s = float(PIPE.get("pair_wait_s", 30) or 0)
    except (TypeError, ValueError):
        wait_s = 0.0
    if wait_s <= 0:
        return 0.0
    with _PAIR_GATE["cv"]:
        _PAIR_GATE["count"] += 1
        n = _PAIR_GATE["count"]
        if n % 2 == 1:                     # нечётный — ждём соседа
            deadline = time.monotonic() + wait_s
            while _PAIR_GATE["count"] == n:
                left = deadline - time.monotonic()
                if left <= 0:
                    _PAIR_GATE["timed_out"] += 1
                    break
                _PAIR_GATE["cv"].wait(left)
            paired = _PAIR_GATE["count"] > n
        else:                              # чётный — будим ждущего
            _PAIR_GATE["paired"] += 1
            paired = True
        _PAIR_GATE["cv"].notify_all()
    waited = round(time.monotonic() - t0, 2)
    _TEL.log("pair_gate", page_id=str(page_id), paired=paired,
             wait_s=waited)
    return waited

# K-BUG-2 (аудит 2026-11-07): версия ключа кэша. Бампается при смене
# моделей/промптов по умолчанию, чтобы старые карточки не выдавались
# за новые после апгрейда пайплайна.
# v3 (пакет 4.0.0): движок чтения сменился на Surya 0.13.1 + TrOCR-cyr
# (HTR-исследование фаз 1–2) — карточки движка CRNN более не валидны.
# v4 (пакет 4.0.3): на T4 структурировщик сменился с 8B-AWQ (не
# стартует на sm75, vLLM 0.11.1) на Qwen3-VL-4B-Instruct fp16 — плюс
# карточки, собранные пока VLM лежал (записи пустые), больше не
# выдаются кэшем после подъёма VLM.
# v5 (пакет 4.0.4): подъём VLM на T4 (fp16-лестница по KV-потолку +
# attention-бэкенды TRITON_ATTN/FLASHINFER) — плюс карточки с упавшим
# VLM теперь вообще не пишутся в кэш (_vlm_dead_card).
# v6 (пакет 5.2.0, Problem 3): логика флагов изменилась кардинально
# (гейт по conf_b + детектор галлюцинаций TrOCR), промт VLM — пример
# из ДВУХ записей + правила группировки, ответ чинится salvage — все
# карточки живого прогона 2026-11-10 (90% флагов, 1 запись на страницу)
# собраны старой логикой и пересобираться должны заново.
# v6.1.1 (аудит 2026-11-14): v8 → v9 — фикс HTR-01 (кропы больше не
# поворачиваются на 90°) и BUG-01 (нумерация записей плотных страниц)
# меняет содержимое карточек: пересборка обязательна.
CACHE_KEY_VERSION = "v9"


def _cache_key(image_sha: str, mode: str, doc_type: str,
               profile: dict) -> str:
    """Составной ключ кэша: sha изображения × режим × тип × профиль.

    K-BUG-2 (аудит 2026-11-07): раньше ключом был только sha256 картинки —
    смена mode (htr -> htr+vlm), doc_type или промпта (profile) возвращала
    СТАРУЮ карточку: записи по старой инструкции, пустые records после
    подъёма VLM. Ключ — 64 hex, совместим с шардированием ShaCache.
    """
    import hashlib
    payload = json.dumps([CACHE_KEY_VERSION, image_sha, mode or "",
                          doc_type or "", profile or {}],
                         ensure_ascii=False, sort_keys=True)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _vlm_dead_card(card: dict | None, mode: str) -> bool:
    """Карточка собрана с упавшим VLM в режиме htr+vlm? (хотфикс 4.0.4)

    Такую нельзя класть в кэш: иначе после подъёма VLM страница
    навсегда останется без записей — до бампа ключа или /cache/clear.
    Чекпоинт-файл и ответ клиенту пишутся как раньше.
    """
    if mode != "htr+vlm" or not card:
        return False
    meta = ((card.get("data") or {}).get("meta") or {})
    vlm = meta.get("vlm") or {}
    return not bool(vlm.get("ok"))


def init_env() -> dict:
    """Прочитать WORK/cfg.json/api_token/ports/out_dir. Идемпотентно."""
    # K-BUG-7 (аудит 2026-11-07): гонка ленивой инициализации — два
    # параллельных первых запроса могли создать два EXEC/два JobsDB.
    with _INIT_LOCK:
        return _init_env_locked()


def _init_env_locked() -> dict:
    global WORK, CFG, TOKEN, PROFILES, OUT, PIPE, RCFG, READER, VLM
    global EXEC, _INITIALIZED

    WORK = Path(os.environ.get("GATEWAY_WORK", "/kaggle/working"))
    try:
        CFG = json.loads((WORK / "cfg.json").read_text(encoding="utf-8"))
    except Exception:
        CFG = {}
    try:
        TOKEN = (WORK / "api_token.txt").read_text(encoding="utf-8").strip()
    except Exception:
        TOKEN = ""
    try:
        PROFILES = json.loads(os.environ.get("GATEWAY_PROFILES", "{}"))
    except Exception:
        PROFILES = {}

    ports = CFG.get("ports", {}) or {}
    READER = "http://127.0.0.1:%d" % int(ports.get("reader", 9002))
    VLM = "http://127.0.0.1:%d" % int(ports.get("vlm", 9001))
    OUT = Path(CFG.get("out_dir", str(WORK / "out")))
    try:
        OUT.mkdir(parents=True, exist_ok=True)
    except Exception:                                   # pragma: no cover
        pass
    PIPE = CFG.get("pipeline", {}) or {}
    RCFG = CFG.get("reader", {}) or {}

    if EXEC is None:
        EXEC = ThreadPoolExecutor(
            max_workers=max(1, int(PIPE.get("workers", 4))))
    global _CACHE, _JOBS
    if _CACHE is None:
        _CACHE = ShaCache(WORK / "cache")
    if _JOBS is None:
        _JOBS = JobsDB(WORK / "queue.db")
        # На старте: незавершённые running (умерли с прошлой сессии)
        # -> error. Клиент (fs_books) делает свой retry по чекпоинтам.
        _JOBS.recover_running()
    _INITIALIZED = True
    _start_heartbeat()
    # v6.3.0 (K-REC-003): стартовая сводка — сколько карточек уже на
    # диске после прошлого прогона (после сбоя Kaggle сразу видно,
    # что продолжится, а что начнётся заново)
    try:
        done = len(list(OUT.glob("*.json")))
        if done:
            log.info("продолжение: на диске уже %d карточек в %s",
                     done, OUT)
    except Exception:                                   # noqa: BLE001
        pass
    return CFG


# ─────────────────────────────── helpers ──────────────────────────────────

def _profile_for(doc_type: str, override: dict) -> dict:
    return profile_for(doc_type, override, PROFILES)


def vlm_alive() -> tuple[bool, str]:
    """Живость VLM с кэшем 60с. K-OPT-007: быстрый fail при падении."""
    with _VLM_LOCK:
        if (time.time() - _VLM_STATE["checked_at"] < 60
                and _VLM_STATE["ok"] is not None):
            return _VLM_STATE["ok"], _VLM_STATE["error"]
        ok, err = False, "нет связи"
        try:
            r = requests.get(VLM + "/health", timeout=5).json()
            ok, err = bool(r.get("ok")), str(r.get("error", ""))
        except Exception as e:
            err = str(e)[:150]
        _VLM_STATE.update(checked_at=time.time(), ok=ok, error=err)
        return ok, err


def reset_vlm_cache() -> None:
    """Сбросить кэш vlm_alive (для тестов / при ошибке /structure)."""
    with _VLM_LOCK:
        _VLM_STATE.update(checked_at=0.0, ok=None, error="")


def _start_heartbeat() -> None:
    """v6.3.0 (K-REC-002): строка живости раз в 5 минут в gateway.log.

    После «Error Starting Kernel» на Kaggle (2026-11-16) было неясно,
    жив конвейер или завис; heartbeat отличает одно от другого без
    чтения полного лога. Демон-поток, одна строка: время/готово/
    в полёте/пары.
    """
    if getattr(_start_heartbeat, "_on", False):
        return
    _start_heartbeat._on = True

    def _beat() -> None:
        while True:
            time.sleep(300)
            try:
                with _STATS_LOCK:
                    line = (f"жив: готово {STATS['done']}, "
                            f"в полёте {STATS['in_flight']}, "
                            f"последняя {STATS['last']}")
                log.info("HEARTBEAT %s | спарено страниц: %d "
                         "(таймаутов соло: %d) | %s",
                         time.strftime("%H:%M:%S"),
                         _PAIR_GATE["paired"], _PAIR_GATE["timed_out"],
                         line)
            except Exception:                           # noqa: BLE001
                pass

    threading.Thread(target=_beat, daemon=True,
                     name="gateway-heartbeat").start()


def checkpoint(card: dict, sub: str = "") -> None:
    """Атомарная запись карточки + строки в pages.jsonl/metrics.jsonl."""
    d = OUT / sub if sub else OUT
    d.mkdir(parents=True, exist_ok=True)
    name = safe_name(card.get("page_id")) + ".json"
    # K-RACE-1 (аудит 2026-11-07): уникальный tmp — два потока, пишущие
    # одну страницу (дубль в батче / ретрай), раньше делили один tmp-путь
    # и портили JSON интерливингом.
    tmp = d / f"{name}.{os.getpid()}-{threading.get_ident()}-{uuid.uuid4().hex[:6]}.tmp"
    tmp.write_text(json.dumps(card, ensure_ascii=False, indent=1),
                   encoding="utf-8")
    os.replace(tmp, d / name)
    m = card.get("data", {}).get("meta", {})
    with _IO_LOCK:                                      # K-BUG-004
        with open(OUT / "pages.jsonl", "a", encoding="utf-8") as f:
            f.write(json.dumps({"page_id": card.get("page_id"), "sub": sub,
                                "ok": card.get("ok"),
                                "ts": card.get("ts")}, ensure_ascii=False) + "\n")
        with open(OUT / "metrics.jsonl", "a", encoding="utf-8") as f:
            f.write(json.dumps({
                "page_id": card.get("page_id"), "sub": sub,
                "total_s": card.get("duration_s"),
                "htr_s": (m.get("htr") or {}).get("elapsed_s"),
                "vlm_s": (m.get("vlm") or {}).get("elapsed_s"),
                "n_lines": (m.get("htr") or {}).get("n_lines"),
                "n_records": (m.get("vlm") or {}).get("n_records"),
            }, ensure_ascii=False) + "\n")


# ─────────────────────────────── pipeline ─────────────────────────────────

def pipeline(item: dict, mode: str | None = None, sub: str = "",
             deadline: float | None = None) -> dict:
    """Reader → (VLM) → assemble → checkpoint. Одна страница."""
    if EXEC is None:
        init_env()
    t0 = time.time()
    with _STATS_LOCK:
        STATS["in_flight"] += 1
    try:
        mode = mode or item.get("mode") or PIPE.get("mode", "htr+vlm")
        sub = sub or str(item.get("sub") or "")

        # K-BUG-006: не передаём None, иначе сервер упадёт на float(None)
        params = {k: v for k, v in
                  ((k, RCFG.get(k)) for k in
                   ("conf_min", "disag_max", "min_lines_east",
                    "pad_y", "pad_x", "min_line_h"))
                  if v is not None}

        t_read0 = time.monotonic()
        r = requests.post(
            READER + "/read",
            json={"image_b64": item.get("image_b64", ""),
                  "params": params,
                  # v6.3.0 (K-TEL-002): сквозной page_id — телеметрия
                  # читателя знает, чья это страница
                  "page_id": str(item.get("page_id", "") or "")},
            timeout=int(PIPE.get("timeout_read_s", 600)))
        draft = r.json()
        read_s = round(time.monotonic() - t_read0, 2)
        if not draft.get("ok"):
            raise RuntimeError("читатель: " + str(draft.get("error", "")))

        struct = None
        gate_wait_s = 0.0     # v6.3.0 (K-TEL-003): ожидание соседа в гейте
        if mode == "htr+vlm":
            # K-BUG-007: если чтение съело бюджет — VLM не зовём
            if deadline is not None and time.time() > deadline - 5:
                struct = {"ok": False,
                          "error": "бюджет страницы исчерпан чтением (timeout)"}
            else:
                ok, err = vlm_alive()
                if ok:
                    # v6.2.6 (K-PAIR-001): ждём соседа по слоту — оба
                    # /structure пары уходят на VLM одновременно, и
                    # диспетчер собирает их в один батч гарантированно
                    # (в v6.2.5 из 9 пар собралась 1 — окно 10 с
                    # проигрывало разбегу HTR 8–24 с)
                    # v6.3.0 (K-TEL-003): время ожидания — в телеметрию
                    gate_wait_s = _pair_gate(
                        str(item.get("page_id", "")))
                    try:
                        struct = requests.post(
                            VLM + "/structure",
                            json={
                                "image_b64": item.get("image_b64", ""),
                                "doc_type": item.get("doc_type", ""),
                                "profile": _profile_for(item.get("doc_type", ""),
                                                         item.get("profile", {})),
                                "lines": draft.get("lines") or [],
                                "mode": mode,
                                "page_id": item.get("page_id", ""),
                                "book": item.get("book", ""),
                            },
                            timeout=int(PIPE.get("timeout_vlm_s", 900))).json()
                    except Exception as e:              # pragma: no cover
                        struct = {"ok": False, "error": str(e)[:200]}
                        # K-BUG-14 (аудит 2026-11-07): сбрасываем кэш
                        # живости VLM, чтобы /health честно пере-проверил
                        reset_vlm_cache()
                else:
                    gate_wait_s = 0.0
                    struct = {"ok": False, "error": "VLM не поднят: " + err}

        card = assemble(item, draft, struct, mode, t0, profiles=PROFILES)
        checkpoint(card, sub=sub)
        # v6.3.0 (K-TEL-003): постраничная телеметрия шлюза — стена
        # страницы и её фазы без разбора логов
        _m = (card.get("data") or {}).get("meta") or {}
        _TEL.log("page",
                 page_id=str(card.get("page_id", "")),
                 book=str(card.get("book", "")),
                 mode=str(mode), read_s=read_s, gate_wait_s=gate_wait_s,
                 vlm_s=(_m.get("vlm") or {}).get("elapsed_s")
                    if mode == "htr+vlm" else None,
                 n_lines=(_m.get("htr") or {}).get("n_lines") or 0,
                 n_records=(_m.get("vlm") or {}).get("n_records") or 0,
                 total_s=card.get("duration_s"),
                 in_flight=STATS["in_flight"])
        # v6.2.5 (K-GPU-002): копим секунды фаз — /health показывает,
        # чем реально заняты GPU (HTR-вспышки vs VLM-конвейер)
        _vm = _m.get("vlm") or {}
        with _STATS_LOCK:
            STATS["done"] += 1
            STATS["last"] = str(card.get("page_id"))
            _PHASE["pages"] += 1
            _PHASE["htr_s"] = round(_PHASE["htr_s"] + float(
                (_m.get("htr") or {}).get("elapsed_s") or 0), 1)
            _PHASE["vlm_s"] = round(_PHASE["vlm_s"] + float(
                _vm.get("elapsed_s") or 0), 1)
            # v6.2.6 (K-OBS): очередь vs генерация — где живёт время VLM
            _PHASE["vlm_wait_s"] = round(_PHASE["vlm_wait_s"] + float(
                _vm.get("wait_s") or 0), 1)
            _PHASE["vlm_gen_s"] = round(_PHASE["vlm_gen_s"] + float(
                _vm.get("gen_s") or 0), 1)
        return card
    finally:
        with _STATS_LOCK:
            STATS["in_flight"] -= 1


# ─────────────────────────────── FastAPI ──────────────────────────────────

app = FastAPI(title="fs-htr gateway v3")


class OcrIn(BaseModel):
    image_b64: str = ""
    page_id: str = ""
    book: str = ""
    doc_type: str = ""
    mode: str = ""
    profile: dict = {}
    sub: str = ""
    force: bool = False          # обход кэша (переиндексация)
    # legacy v1 — принимаем, игнорируем
    prompt: str = ""
    model: str = ""
    max_tokens: int = 0
    temperature: float = -1.0
    seed: int = 0


class BatchIn(BaseModel):
    items: list = []
    doc_type: str = ""
    book: str = ""
    mode: str = ""
    sub: str = ""
    force: bool = False


def _auth(request: Request) -> None:
    if TOKEN:
        key = request.headers.get("X-API-Key", "")
        if key != TOKEN:
            raise HTTPException(401, "неверный или отсутствующий X-API-Key")


def _budget() -> int:
    return (int(PIPE.get("timeout_read_s", 600))
            + int(PIPE.get("timeout_vlm_s", 900)) + 120)


def _sha256_b64(image_b64: str) -> str | None:
    """sha256 от base64-декодированного изображения.

    None — если b64 битый: cache пропускается, pipeline идёт как
    раньше. Это нужно для legacy-тестов и запросов с невалидным b64.
    """
    import base64
    import hashlib
    try:
        return hashlib.sha256(
            base64.b64decode(image_b64, validate=False)).hexdigest()
    except Exception:
        return None


def _cached_response(card: dict, sha: str, sub: str,
                     page_id: str, book: str) -> dict:
    """Cache-hit: перезаписать файл, jsonl НЕ писать, вернуть как /ocr."""
    cached = dict(card)
    cached["image_sha256"] = sha
    if page_id:
        cached["page_id"] = page_id
    if book:
        cached["book"] = book
    try:
        d = OUT / sub if sub else OUT
        d.mkdir(parents=True, exist_ok=True)
        name = safe_name(cached.get("page_id")) + ".json"
        # K-RACE-1: уникальный tmp (см. checkpoint)
        tmp = d / f"{name}.{os.getpid()}-{threading.get_ident()}-{uuid.uuid4().hex[:6]}.tmp"
        tmp.write_text(
            json.dumps(cached, ensure_ascii=False, indent=1),
            encoding="utf-8")
        os.replace(tmp, d / name)
    except Exception as e:                       # pragma: no cover
        log.warning("cache-hit file write: %s", e)
    return {"ok": True, "card": cached,
            "a": {"ok": True,
                  "text": cached.get("data", {})
                              .get("transcription", ""),
                  "elapsed_s": cached.get("duration_s")},
            "cached": True}


def _job_push(sha: str | None, **kw) -> int | None:
    if _JOBS is None:
        return None
    return _JOBS.push(sha256=sha or "",
                       page_id=kw.get("page_id", ""),
                       book=kw.get("book", ""),
                       doc_type=kw.get("doc_type", ""),
                       mode=kw.get("mode", ""),
                       sub=kw.get("sub", ""))


def _job_start(job_id: int | None) -> None:
    if _JOBS is not None and job_id is not None:
        _JOBS.mark_running(job_id)


def _job_finish(job_id: int | None, *, card: dict | None = None,
                error: str = "") -> None:
    if _JOBS is None or job_id is None:
        return
    if error:
        _JOBS.mark_error(job_id, error)
    else:
        _JOBS.mark_done(job_id, card or {})


@app.get("/health")
def health() -> dict:
    try:
        rh = requests.get(READER + "/health", timeout=5).json()
    except Exception as e:
        rh = {"ok": False, "error": str(e)[:150]}
    vok, verr = vlm_alive()
    # v6.2.5 (K-GPU-002): детали VLM и раскладка GPU — чтобы вопрос
    # «чем заняты видюхи» решался одним GET /health, а не гаданием по
    # мониторам Kaggle (VLM — GPU 0 ~12.3 ГБ, HTR — GPU 1 ~3–4 ГБ;
    # «модель both» у бекенда — это ОБЕ МОДЕЛИ HTR+VLM, не обе GPU)
    vdet: dict = {}
    if vok:
        try:
            vdet = requests.get(VLM + "/health", timeout=5).json()
        except Exception:
            vdet = {}
    return {
        "ok": bool(rh.get("ok")),
        "backends": {"htr": bool(rh.get("ok")), "vlm": bool(vok)},
        "vlm_error": verr, "reader": rh, "stats": dict(STATS),
        "phase": dict(_PHASE),
        # v6.2.6 (K-OBS-001): спаривание и счётчики диспетчера VLM —
        # приёмка (deploy/acceptance.py) читает именно эти поля
        "pair_gate": {"paired": _PAIR_GATE["paired"],
                       "timed_out": _PAIR_GATE["timed_out"],
                       "pair_wait_s": float(PIPE.get("pair_wait_s", 30) or 0)},
        "vlm_dispatch": vdet.get("dispatch") or {},
        "vlm_effective": vdet.get("effective") or {},
        # v6.2.8 (K-OBS-002): счётчики допуска пар (K-ADM-003) —
        # приёмка различает «не батчит» и «тяжёлая пара честно соло»
        "vlm_admission": vdet.get("admission") or {},
        "layout": {
            "gpu0": "VLM (структурировщик, Qwen3-VL, ~12.3 ГБ)",
            "gpu1": "HTR-читатель (kansa + surya-det ∪ rfdetr, ~3–4 ГБ)",
            "note": ("VLM — узкое место конвейера (90%+ времени); "
                      "с v6.2.6 шлюз спаривает /structure-запросы, "
                      "и диспетчер VLM исполняет пары батчем "
                      "(max_num_seqs=2), счётчики — vlm_dispatch"),
        },
        "vlm_details": {k: vdet.get(k) for k in
                        ("model", "max_len", "vram_gb", "attn",
                         "structured_output")},
        "mode": PIPE.get("mode", "htr+vlm"),
        # K-OPT-001: клиент сверяет свой indexer.timeout_sec с этим лимитом
        "timeout_s": _budget(),
        "version": VERSION,
        "features": ["async"],   # v5.0: /ocr/async + /ocr/result/{id}
        "cache": _CACHE.stats() if _CACHE is not None else None,
        "jobs": (_JOBS.stats() if _JOBS is not None else None),
    }


def _ocr_response(card: dict) -> dict:
    """Единый формат успешного ответа /ocr и /ocr/result (карточка + v1-хвост)."""
    return {
        "ok": True, "card": card,
        "a": {"ok": True,
              "text": card.get("data", {}).get("transcription", ""),
              "elapsed_s": card.get("duration_s")},
    }


@app.post("/ocr")
def ocr(body: OcrIn, request: Request) -> dict:
    _auth(request)
    if not body.image_b64:
        raise HTTPException(400, "пустой image_b64")
    if EXEC is None:
        init_env()
    sha = _sha256_b64(body.image_b64)     # None -> cache пропускается
    mode = body.mode or PIPE.get("mode", "htr+vlm")
    sub = safe_name(str(body.sub or ""))   # K-BUG-9: санитизация пути
    # ── 1. Кэш (K-BUG-2: ключ учитывает mode/doc_type/profile) ──
    key = (None if sha is None
           else _cache_key(sha, mode, body.doc_type, body.profile))
    if not body.force and _CACHE is not None and key is not None:
        cached = _CACHE.get(key)
        if cached is not None:
            with _STATS_LOCK:
                STATS["cache_hits"] += 1
            resp = _cached_response(cached, sha, sub,
                                     body.page_id, body.book)
            jid = _job_push(sha, page_id=body.page_id, book=body.book,
                            doc_type=body.doc_type, mode=mode,
                            sub=sub)
            _job_finish(jid, card=resp["card"])
            return resp
    # ── 2. Pipeline ──
    jid = _job_push(sha, page_id=body.page_id, book=body.book,
                    doc_type=body.doc_type, mode=mode, sub=sub)
    _job_start(jid)
    budget = _budget()
    fut = EXEC.submit(pipeline, body.model_dump(),
                      deadline=time.time() + budget)
    try:
        card = fut.result(timeout=budget)
        if key is not None:
            card["image_sha256"] = sha
            if (_CACHE is not None
                    and not _vlm_dead_card(card, mode)):   # 4.0.4
                _CACHE.put(key, card)
        _job_finish(jid, card=card)
        return _ocr_response(card)
    except Exception as e:                              # pragma: no cover
        fut.cancel()
        with _STATS_LOCK:
            STATS["errors"] += 1
        _job_finish(jid, error=f"{type(e).__name__}: {e}"[:300])
        return {"ok": False, "error": f"{type(e).__name__}: {e}"}


# ───────────────── Problem 2 (v5.0): асинхронный режим ─────────────────

def _async_worker(jid: int | None, item: dict, mode: str, sub: str,
                   key: str | None, sha: str | None,
                   deadline: float) -> None:
    """Фоновое выполнение (fire-and-forget в EXEC): pipeline → JobsDB.

    Живёт в ThreadPoolExecutor шлюза; результат и ошибка попадают в
    queue.db, откуда их забирает GET /ocr/result/{id}. Падение воркера
    не роняет сервер: mark_error фиксирует причину.
    """
    _job_start(jid)
    try:
        card = pipeline(item, mode=mode, sub=sub, deadline=deadline)
        if key is not None:
            card["image_sha256"] = sha
            if (_CACHE is not None
                    and not _vlm_dead_card(card, mode)):   # 4.0.4
                _CACHE.put(key, card)
        _job_finish(jid, card=card)
    except Exception as e:
        with _STATS_LOCK:
            STATS["errors"] += 1
        _job_finish(jid, error=f"{type(e).__name__}: {e}"[:300])


@app.post("/ocr/async")
def ocr_async(body: OcrIn, request: Request) -> dict:
    """Принять страницу, сразу ответить job_id (без ожидания GPU).

    Кэш-хит отвечает готовой карточкой немедленно (status=done). Иначе —
    задача ставится в queue.db (queued) и запускается в EXEC; статус и
    результат — короткими опросами GET /ocr/result/{job_id}. Все запросы
    через туннель короткие → Cloudflare не режет (524 исчезает).
    """
    _auth(request)
    if not body.image_b64:
        raise HTTPException(400, "пустой image_b64")
    if EXEC is None:
        init_env()
    sha = _sha256_b64(body.image_b64)
    mode = body.mode or PIPE.get("mode", "htr+vlm")
    sub = safe_name(str(body.sub or ""))
    key = (None if sha is None
           else _cache_key(sha, mode, body.doc_type, body.profile))
    # ── 1. Кэш — мгновенно, без очереди ──
    if not body.force and _CACHE is not None and key is not None:
        cached = _CACHE.get(key)
        if cached is not None:
            with _STATS_LOCK:
                STATS["cache_hits"] += 1
            resp = _cached_response(cached, sha, sub,
                                    body.page_id, body.book)
            jid = _job_push(sha, page_id=body.page_id, book=body.book,
                            doc_type=body.doc_type, mode=mode, sub=sub)
            _job_finish(jid, card=resp["card"])
            return {"ok": True, "status": "done", "job_id": jid,
                    "card": resp["card"], "cached": True,
                    "a": resp["a"]}
    # ── 2. Постановка в очередь + фоновый запуск ──
    jid = _job_push(sha, page_id=body.page_id, book=body.book,
                    doc_type=body.doc_type, mode=mode, sub=sub)
    EXEC.submit(_async_worker, jid, body.model_dump(), mode, sub,
                key, sha, time.time() + _budget())
    return {"ok": True, "status": "queued", "job_id": jid}


@app.get("/ocr/result/{job_id}")
def ocr_result(job_id: int, request: Request) -> dict:
    """Статус/результат асинхронного задания. Короткий запрос — можно
    звать хоть каждые 3 с, Cloudflare доволен."""
    _auth(request)
    if _JOBS is None:
        init_env()
    if _JOBS is None:                                   # pragma: no cover
        raise HTTPException(404, "очередь заданий недоступна")
    j = _JOBS.get(int(job_id))
    if j is None:
        raise HTTPException(404, f"задание {job_id} не найдено")
    status = j.get("status")
    if status == "done":
        card = j.get("card") or {}
        resp = _ocr_response(card)
        resp.update({"status": "done", "job_id": j["id"]})
        return resp
    if status == "error":
        return {"ok": False, "status": "error", "job_id": j["id"],
                "error": j.get("error") or "ошибка обработки"}
    return {"ok": True, "status": status, "job_id": j["id"]}


@app.post("/ocr/batch")
def ocr_batch(body: BatchIn, request: Request) -> dict:
    _auth(request)
    items = body.items or []
    if not items:
        raise HTTPException(400, "пустой items")
    if EXEC is None:
        init_env()
    mode = body.mode or PIPE.get("mode", "htr+vlm")
    budget = _budget()
    cards: list[dict] = [None] * len(items)
    fut_map: dict = {}      # future -> (index, sha, key)
    # ── 1. cache-get для каждого ──
    for i, it in enumerate(items):
        data = dict(it)
        data.setdefault("doc_type", body.doc_type)
        data.setdefault("book", body.book)
        data["mode"] = mode
        # K-BUG-9: санитизация пути + K-BUG-2: ключ с mode/doc_type/profile
        data["sub"] = safe_name(str(data.get("sub") or body.sub or ""))
        sha = _sha256_b64(data.get("image_b64", ""))
        key = (None if sha is None
               else _cache_key(sha, mode, data.get("doc_type", ""),
                               data.get("profile") or {}))
        cached = (None if body.force or _CACHE is None or key is None
                  else _CACHE.get(key))
        if cached is not None:
            with _STATS_LOCK:
                STATS["cache_hits"] += 1
            resp = _cached_response(cached, sha, data["sub"],
                                     data.get("page_id", ""),
                                     data.get("book", ""))
            cards[i] = resp["card"]
            jid = _job_push(sha, page_id=data.get("page_id", ""),
                            book=data.get("book", ""),
                            doc_type=data.get("doc_type", ""),
                            mode=mode, sub=data["sub"])
            _job_finish(jid, card=resp["card"])
            continue
        jid = _job_push(sha, page_id=data.get("page_id", ""),
                        book=data.get("book", ""),
                        doc_type=data.get("doc_type", ""),
                        mode=mode, sub=data["sub"])
        _job_start(jid)
        # K-BUG-1 (аудит 2026-11-07): per-item deadline от момента сабмита.
        # Раньше один общий deadline на весь батч: после ~75-й страницы
        # (600+900+120=1620 c, 2 воркера, ~42 с/стр) VLM тихо отключался
        # на «хвосте» батча — карточки без records.
        fut = EXEC.submit(pipeline, data, deadline=time.time() + budget)
        fut_map[fut] = (i, sha, jid, key)
    # ── 2. pipeline для промахов ──
    for f, (i, sha, jid, key) in fut_map.items():
        try:
            card = f.result(timeout=budget)
            if key is not None:
                card["image_sha256"] = sha
                if (_CACHE is not None
                        and not _vlm_dead_card(card, mode)):   # 4.0.4
                    _CACHE.put(key, card)
            _job_finish(jid, card=card)
            cards[i] = card
        except Exception as e:                          # pragma: no cover
            f.cancel()
            with _STATS_LOCK:
                STATS["errors"] += 1
            _job_finish(jid, error=f"{type(e).__name__}: {e}"[:300])
            cards[i] = {"page_id": items[i].get("page_id", ""),
                          "ok": False,
                          "error": f"{type(e).__name__}: {e}"}
    return {"ok": all((c or {}).get("ok") for c in cards),
            "cards": cards, "mode": mode}


@app.get("/metrics")
def metrics() -> dict:
    rows: list[dict] = []
    p = OUT / "metrics.jsonl"
    if p.exists():
        for line in p.read_text(encoding="utf-8").splitlines():
            try:
                rows.append(json.loads(line))
            except Exception:                           # pragma: no cover
                pass
    return {
        "rows": rows[-500:],
        "totals": {"pages": len(rows),
                    "avg_total_s": round(
                        sum(r.get("total_s") or 0 for r in rows)
                        / max(1, len(rows)), 1)},
    }


@app.get("/cache/stats")
def cache_stats() -> dict:
    if _CACHE is None:
        return {"entries": 0, "size_bytes": 0, "dir": ""}
    return _CACHE.stats()


@app.post("/cache/clear")
def cache_clear(request: Request) -> dict:
    _auth(request)
    if _CACHE is None:
        return {"cleared": 0}
    n = _CACHE.clear()
    return {"cleared": n}


class RequeueIn(BaseModel):
    id: int | None = None
    all_errors: bool = False


@app.get("/jobs")
def jobs_list(status: str = "", limit: int = 200) -> dict:
    # K-BUG-3 (аудит 2026-11-07): листинг без card_json — полные
    # транскрипции не должны утекать через публичный cloudflare-туннель;
    # limit ограничен сверху (защита от дампа всей очереди).
    if _JOBS is None:
        return {"jobs": [], "stats": {"total": 0, "by_status": {}}}
    rows = _JOBS.list(status=status or None,
                      limit=max(1, min(int(limit), 1000)))
    for j in rows:
        j.pop("card", None)
    return {"jobs": rows, "stats": _JOBS.stats()}


@app.post("/jobs/requeue")
def jobs_requeue(body: RequeueIn, request: Request) -> dict:
    _auth(request)
    if _JOBS is None:
        return {"requeued": 0}
    if body.id is not None:
        ok = _JOBS.requeue(int(body.id))
        return {"requeued": 1 if ok else 0}
    if body.all_errors:
        return {"requeued": _JOBS.requeue_all_errors()}
    return {"requeued": 0}


@app.on_event("startup")
def _startup() -> None:
    if not _INITIALIZED:
        init_env()
    log.info("gateway v%s: reader=%s vlm=%s out=%s",
             VERSION, READER, VLM, OUT)


if __name__ == "__main__":
    port = int(os.environ.get("GATEWAY_PORT", "8000"))
    uvicorn.run(app, host="0.0.0.0", port=port, log_level="warning")