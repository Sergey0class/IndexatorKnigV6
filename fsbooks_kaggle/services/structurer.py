"""Structurer (GPU 0): Qwen3-VL + vLLM. FastAPI /structure

v6.3.0 (K-RET-001..003/K-OBS-003/K-TEL-001 — разбор ПОЛНОГО прогона
2026-11-16, 82 карточки, vlm.log+app.log+меты карточек):
  • диагноз проседаний: страница 17-R упёрлась в лимит 2048 (finish=
    length) → «умный повтор» с расширенным лимитом headroom≈5300 ток
    монополизировал движок на 263,1 с (мета карточки 17-R); все
    обращения к движку идут под _ENGINE_LOCK — первые генерации
    следующей пары стояли в очереди замка ([18-L+17-R] 99,2 с, соло
    [18-R] 193,1 с), барьер шлюза истёк, диспетчер простаивал до
    218 с, стена страницы — 385 с;
  • K-RET-001: расширенный повтор выполняется ТОЛЬКО при пустой
    очереди диспетчера (_JOB_Q.qsize()==0) — при живой очереди кусок
    сразу идёт в сплит (половины батчем, вывод у каждой короче);
  • K-RET-002: кап расширенного лимита min(headroom, max_tokens+1024)
    вместо полного остатка контекста;
  • K-RET-003: в refs-режиме (дефолт) расширенный повтор отключён
    вовсе: refs-ответ в ~2,7 раза короче лимита, обрезка = патология
    декодера — правильный ответ сплит, а не слепой повтор (температура
    0 воспроизведёт тот же обрезок);
  • K-OBS-003: честные метрики движка — engine_busy_s (LLM.chat под
    замком) и lock_wait_s (ожидание _ENGINE_LOCK) считаются в
    _chat/_chat_many, цикл пишет их в лог/телеметрию/meta (прежний
    «gen=…» цикла включал ожидание замка и показывал фантомные 193 с);
  • K-TEL-001: тихая телеметрия — каждая страница/цикл/повтор пишутся
    в vlm_telemetry.jsonl (services/telemetry.py), без спама в общий
    лог; каталог — env TELEMETRY_DIR или /kaggle/working/logs.

v6.2.9 (K-ADM-004/K-TST-002 — хотфикс после контрольного прогона
приёмки 2026-11-16, отчёт acceptance_report):
  • прогон ПОДТВЕРДИЛ архитектуру: генерации 25,7/22,9/18,6 с на
    разворотах 0005/0007/0009 против 77,3/232,9/245,0 с у v6.2.7
    (3–13×), стена приёмки 174,7 с против 544 с, посты 0,0–0,2 с
    (прегенерации чистые, ни одного ретрая), KV-бюджет захвачен
    ИНТРОСПЕКЦИЕЙ движка (15616 = логу; спавн-процесс EngineCore
    не форвардит логи через logging родителя — запасной канал
    K-ADM-002 сработал как задумано);
  • K-ADM-004: критерий допуска пары — сумма n_seq НАИБОЛЬШИХ
    worst-запросов × 1,05 ≤ KV (vLLM с max_num_seqs=2 исполняет
    не более 2 запросов одновременно; ожидающие KV не потребляют).
    Прежняя сумма ВСЕХ worst отвергала пару «плотная(2 чанка)+сосед"
    ВСЕГДА: 16147 > 14872, хотя топ-2 = 11208 ≤ 14872 — именно это
    дало E.batched=0 в контрольном прогоне;
  • аттрибуция cyc_s: генерации цикла (диспетчер) и пост (поток
    вызывающего) теперь РАЗДЕЛЬНЫ в meta — честный учёт после
    K-POST-001 (gen_s перестал включать первые генерации).

v6.2.8 (K-OUT-005/K-ADM-001..003/K-POST-001 — «refs + admission +
посты в вызывающих», архитектура и доказательства — песочница v6.2.8,
отчёты T1–T5):
  • ДЕФОЛТ vlm.out_style="refs" + vlm.max_tokens=2048: выходной контракт
    K-OUT-004 включён по умолчанию (T1: выход −35…55% ток, gen p90
    84→50 с; T2: на всех 61 реальной странице записи refs≡full
    посимвольно — 194 записи, 690 персон);
  • ADMISSION (K-ADM-001..003): перед батчем диспетчер считает
    worst-токены каждого запроса (текст — токенизатором движка,
    картинка — ceil(W/28)×ceil(H/28) подготовленного изображения,
    выход — max_tokens) и пускает пару только если
    (worst_A+worst_B)×1,05 ≤ KV-бюджет. KV-бюджет — из лога vLLM
    («GPU KV cache size: N tokens»), иначе интроспекция движка,
    иначе консервативный фоллбек 13 000 (K-ADM-002). Отклонённая
    пара — голова соло, сосед возвращается в голову очереди.
    В full-стиле это правило работало бы НИКОГДА (2×9991×1,05 >
    KV любой сессии T4) — в refs худшая пара книги 13 777 ≤ 14 128
    (T3);
  • ПОСТЫ В ВЫЗЫВАЮЩИХ (K-POST-001): диспетчер исполняет ТОЛЬКО
    первые генерации группы и сразу переходит к следующему циклу;
    разбор/гидрация/валидация/ретраи выполняются в потоках
    вызвавших /structure — параллельно. Все обращения к движку —
    под _ENGINE_LOCK (LLM.chat офлайн-апи не потокобезопасен);
  • счётчики допуска и KV видны в /health (admission.*), каждый
    цикл пишет worst против KV в лог.

v6.2.6 (K-BAT-4/K-VAL/K-OBS — разбор прогона v6.2.5):
  • ДИСПЕТЧЕР v2: окно 10 → 20 с (фактический разбег прибытия пар
    8–24 с в прогоне v6.2.5 собирал пары 1 раз из 9); каждый цикл
    ПИШЕТСЯ В ЛОГ («цикл VLM: батч 21-R+22-L …» / «соло …») и
    считается в счётчиках /health — батчинг перестал быть
    невидимым (в v6.2.5 у диспетчера не было ни одной строки
    лога об успешном цикле — диагностика заняла разбор 10 карточек
    по секундам);
  • wait_s/gen_s: /structure теперь честно делит своё elapsed_s на
    «ждать в очереди» и «генерировать» — видно, где потеряно время;
  • vlm.out_style="refs" (K-OUT-004, эксперимент): компактный выходной
    контракт + гидрация — включается только после A/B приёмки;
  • валидаторы K-VAL-001..004: notes-простыни, даты без месяца,
    год вне книги, мега-записи (0023-R).
Причина всех изменений — один и тот же корень: в v6.2.5
"исправление" было отправлено, но НЕ проверено на живом стенде
(см. deploy/acceptance.py — теперь это гейт перед полным прогоном).

v6.2.5 (K-BAT-3): диспетчер страниц. Раньше /structure держал
_GPU_LOCK на ВСЁ время разбора страницы: при indexer.concurrency=2
бекенд присылал две страницы, но VLM-движок работал строго по одной —
max_num_seqs=2 простаивал (батчился только на половинках сплита,
K-BAT-1). Теперь все /structure попадают в очередь к одному
диспетчеру: он собирает до max_num_seqs страниц (окно batch_wait_s,
дефолт 10 с — вторая страница приходит с разбегом ~HTR, 9–18 с) и
пускает их ПЕРВЫЕ генерации одним LLM.chat (реальный параллелизм
декода на одной GPU). Пост-обработка и редкие повторы/сплиты — как
раньше, по одной; одна страница в очереди — соло-путь 1:1 v6.2.4.

Перенос из kaggle_htr_v2_1_fix2.ipynb (ячейка 6). Логика 1:1; vLLM
импортируется ЛЕНИВО (внутри init_engine) — на импорте модуля нет.

Хотфикс 4.0.4 (лог запуска 2026-11-10 01:14): на T4 (sm75, 15 ГБ)
две новые причины падения — KV-кэша не хватает на 8192 токенов у
4B-fp16 (потолок 4144 — длины контекста теперь из таблицы
проверенных FP16_LADDER), а авто-attention FLASHINFER падает на
JIT-линковке «ld: cannot find -lcuda» (лечится dev-симлинком из
envfix.ensure_libcuda_link).

Хотфикс 4.0.5 (лог запуска 2026-11-10 13:10): конвейер поднялся, но
первая проба 4B с явным VLLM_ATTENTION_BACKEND=TRITON_ATTN умирала
гарантированно — ViT Qwen3-VL в vLLM 0.11.1 принимает только
FLASH_ATTN/TORCH_SDPA/XFORMERS/ROCM_AITER_FA («Qwen3-VL does not
support AttentionBackendEnum.TRITON_ATTN backend now»), а взлетало
авто (декодер — FLASHINFER). Для Qwen3-VL план бэкендов вырожден в
авто (минус ~1 мин пустых проб на каждом старте), провал авто
помечает мёртвой модель, а не бэкенд (иначе KV-ошибка одной модели
убила бы всю лестницу). VRAM в /health — device-уровень (веса в
дочернем EngineCore, torch-метрика родителя показывала 0.00).

Хотфикс 4.0.6 (аудит совета сторонней ИИ 2026-11-10): в
GuidedDecodingParams(json=...) уходил ПРИМЕР-словарь, а не JSON Schema —
xgrammar (пин vLLM 0.11.1 — xgrammar==0.1.25) молча компилировал его в
грамматику «любой валидный JSON», т.е. структура ответа не ограничивалась
вовсе (живой тест: root ::= number|string|true|false|null|array|object;
никаких TypeError и никакого ухода в plain — рассказка про
outlines/TypeError не подтвердилась, но суть претензии оказалась верной).
Теперь build_prompt возвращает настоящую JSON Schema (поля всех профилей),
а _sampling идёт по лестнице structured_outputs (vLLM >=0.10; deprecated
guided_decoding удаляют в 0.12) → guided_decoding → guided_json → plain,
и отказ больше не молчит, а пишется в лог. Режим виден в meta.sampling.

Запуск:
    CUDA_VISIBLE_DEVICES=0 VLM_PORT=9001 python -m fsbooks_kaggle.services.structurer

VLM_DISABLE=1 — режим «htr only» (smoke не прошёл), /structure возвращает
{"ok": False, "error": "VLM отключён по конфигу"}.
"""
from __future__ import annotations

import base64
import gc
import io
import json
import logging
import os
import re
import sys
import threading
import time
from pathlib import Path
from queue import Empty, Queue

from fastapi import FastAPI
from PIL import Image
from pydantic import BaseModel

from .structurer_logic import (
    BadJSON,
    build_prompt,
    build_refs_prompt,
    extract_json,
    hydrate_refs,
    salvage_json,
    validate_records,
)
from .telemetry import get_writer as _tel_writer

LOG = logging.getLogger("vlm")
logging.basicConfig(level=logging.INFO,
                    format="%(asctime)s %(levelname)s vlm: %(message)s")

# v6.3.0 (K-TEL-001): тихая телеметрия (no-op без каталога)
_TEL = _tel_writer("vlm_telemetry")

# K-BUG-010: T0 — ДО init_engine (иначе NameError при первом вызове)
T0 = time.time()


# ──────────────────────────────── state ───────────────────────────────────

class _State:
    ready: bool = False
    ok: bool = False
    error: str = ""
    model: str = ""
    quant: str = ""
    attempts: list = []
    t_load_s: float = 0.0
    vram_gb: float = 0.0
    structured_output: bool = False
    max_len: int = 0          # 4.0.4: контекст поднятого движка
    attn_backend: str = ""    # 4.0.4: TRITON_ATTN / FLASHINFER / auto
    kv_tokens: int = 0        # v6.2.8 (K-ADM-002): захваченный KV-бюджет
    kv_source: str = ""       # v6.2.8: log:… / engine / "" (фоллбек)


STATE = _State()
LLM = None
CFG: dict = {}
V: dict = {}


def init_env() -> dict:
    global CFG, V
    CFG = json.loads(os.environ.get("VLM_CFG", "{}"))
    V = CFG.get("vlm", {})
    return CFG


# ───────────────────────────── vLLM kwargs ────────────────────────────────

def _llm_kwargs(model: str, quant: str | None, max_len: int,
                util: float = 0.90) -> list[dict]:
    """Наборы аргументов: от богатых к бедным (совместимость vLLM).

    5.3.2: gpu_memory_utilization — параметром (адаптивный потолок по
    фактической свободной памяти, см. _util_headroom), а не константа
    из конфига: раньше ВСЕ ступени лестницы требовали 0.90×total и
    при занятой GPU бились в один и тот же потолок по три раза.
    v6.1.2 (K-DISK): model резолвится в локальный каталог датасета
    fsbooks-assets (env FSBOOKS_ASSETS / /kaggle/input) — веса не
    качаются с HF; нет датасета → repo_id как раньше (K-DISK-1).
    Логика лестницы (_is_awq/_is_qwen3_vl) работает по repo_id ДО
    резолва — имена каталогов датасета сохраняют подстроки awq/
    qwen3-vl, так что и по пути классификация остаётся верной.
    """
    from fsbooks_kaggle.deploy.models_local import resolve_model
    base = {
        "model": resolve_model(model), "dtype": "float16",
        "gpu_memory_utilization": float(util),
        "max_model_len": int(max_len), "enforce_eager": True,
        "swap_space": 2, "disable_log_stats": True,
        "max_num_seqs": int(V.get("max_num_seqs", 2)),
        # v6.2.4 (K-MM-001): раньше видео не указывалось → vLLM 0.11.1
        # ставит неуказанной модальности лимит 999 (config/multimodal.py:
        # «Defaults to 999 for each modality») и ПРОФИЛИРУЕТ её дамми-
        # видео: бюджет encoder-кэша 151 250 ток. (~4 ГБ из 14,5) → на
        # KV-кэш остаётся 0,57 ГБ = 4 144 токена → контекст 4096,
        # параллелизм 1, «ответ VLM обрезан/битый» на плотных страницах.
        # video: 0 исключает видео из расчёта бюджета
        # (multimodal/registry.py:172-175 — в dummy-профилирование идут
        # только модальности с limit > 0). Сверено с исходниками wheel
        # vllm==0.11.1 (BaseDummyOptions.count = Field(999, ge=0)).
        "limit_mm_per_prompt": {"image": 1, "video": 0},
    }
    if quant:
        base["quantization"] = quant
    variants = [dict(base)]
    v2 = dict(base); v2.pop("limit_mm_per_prompt", None); variants.append(v2)
    v3 = dict(v2); v3.pop("max_num_seqs", None); variants.append(v3)
    v4 = dict(v3); v4.pop("swap_space", None); variants.append(v4)
    return variants


# ────────────── хотфикс 4.0.4: лестница fp16 по KV-потолку GPU ────────────
# Лог запуска 2026-11-10 01:14–01:27 (T4 ×2, 15 ГБ): 4B-fp16 влезает по
# весам (8,68 ГБ), но при gpu_memory_utilization=0.90 на KV-кэш остаётся
# 0,57 ГБ — а 8192 токена требуют 1,12 ГБ: «ValueError: … estimated
# maximum model length is 4144». Поэтому у известных fp16-моделей длины
# контекста — из таблицы проверенных прогоном: 4B — только 4096; 2B
# (веса ~4,4 ГБ) проходит KV-проверку и на 8192 — подтверждено тем же
# логом: 2B@8192 упала позже, уже на flashinfer-линковке.
# v6.2.4 (K-MM-001): «0,57 ГБ на KV» было СЛЕДСТВИЕМ видео-бюджета
# (151 250 ток., см. _llm_kwargs). С video:0 у 4B освобождается ~4 ГБ
# → KV ≈ 3,2–3,6 ГБ ≈ 22–25k токенов: 8192 (1,12 ГБ на запрос)
# проходит снова, и 2 параллельных запроса (2,24 ГБ) тоже. 4096
# остаётся запасной ступенью: не взлетит 8192 — лестница шагнёт вниз.
FP16_LADDER: tuple[tuple[str, tuple[int, ...]], ...] = (
    ("Qwen/Qwen3-VL-4B-Instruct", (8192, 4096)),
    ("Qwen/Qwen3-VL-2B-Instruct", (8192, 4096)),
)

FP16_MODELS: tuple[str, ...] = tuple(m for m, _ in FP16_LADDER)


def _is_awq(name: str) -> bool:
    """Репозиторий с AWQ-квантом — по имени (…-AWQ-4bit и т.п.)."""
    return "awq" in (name or "").lower()


def _is_qwen3_vl(name: str) -> bool:
    """Модель архитектуры Qwen3-VL — по имени репозитория.

    Хотфикс 4.0.5: у ViT Qwen3-VL в vLLM 0.11.1 свой белый список
    attention-бэкендов (FLASH_ATTN/TORCH_SDPA/XFORMERS/ROCM_AITER_FA)
    — любой явный override из нашей лестницы роняет конструктор.
    """
    return "qwen3-vl" in (name or "").lower().replace("_", "-")


def _gpu_cap() -> int:
    """Compute capability активной GPU: 75 (T4), 80 (A100), 89 (L40S)…

    Без CUDA — консервативно 75: лучше лестница fp16, чем
    гарантированно мёртвый на sm<80 AWQ.
    """
    try:
        import torch
        maj, mnr = torch.cuda.get_device_capability()
        return maj * 10 + mnr
    except Exception:
        return 75


def _vram_used_gb() -> float:
    """Занято на GPU (ГБ) — device-уровень.

    Хотфикс 4.0.5: vLLM поднимает веса в дочернем EngineCore (spawn),
    поэтому torch-метрика родителя стабильно показывала 0.00 ГБ.
    cudaMemGetInfo (total − free) видит все процессы устройства;
    запасной вариант — прежняя torch-метрика, крайний — 0.0.
    """
    try:
        import torch
        free, total = torch.cuda.mem_get_info()
        return round((total - free) / 1e9, 2)
    except Exception:
        pass
    try:
        import torch
        return round(torch.cuda.max_memory_allocated() / 1e9, 2)
    except Exception:
        return 0.0


def _util_headroom(free_b: int | None, total_b: int | None,
                   cfg_util: float) -> float:
    """Потолок gpu_memory_utilization по ФАКТИЧЕСКИ свободной памяти.

    Лог запуска 2026-11-11 04:30: на GPU 0 сидел осиротевший EngineCore
    (~10,9 ГБ из 14,56), свободно 4,42 ГБ — а все три ступени лестницы
    требовали 0.90×total = 13,11 ГБ и падали одинаково («Free memory on
    device (4.42/14.56) is less than desired (0.9, 13.11)»): сжатие
    модели НЕ помогало, лестница не спускалась вовсе. Теперь утиль
    режется до 0.92×(free/total) с полом 0.25: при ЧАСТИЧНО занятой
    GPU младшие модели (2B ≈ 4,4 ГБ весов) реально поднимаются; при
    полностью занятой (свободно меньше весов) лестница честно
    исчерпывается — но это уже лечится гигиеной GPU/killpg (deploy),
    а не структурировщиком. Нет данных о памяти → cfg как был.
    """
    if not free_b or not total_b or total_b <= 0:
        return float(cfg_util)
    head = 0.92 * (float(free_b) / float(total_b))
    return round(min(float(cfg_util), max(0.25, head)), 3)


def _ok_cache_entry_valid(cached) -> bool:
    """Запись vllm_ok.json годится к переиспользованию? (v6.2.4, K-MM-001)

    Только с меткой kv="mm-v2" — конфигурация, поднятая с video:0.
    Записи до фикса поднимались с задушенным KV (контекст 4096) и
    вернули бы обрезку ответов, заняв первое место лестницы.
    """
    return isinstance(cached, dict) and cached.get("kv") == "mm-v2"


def build_candidates(model: str, fallbacks: list[str], max_len: int,
                     cap: int, cached: dict | None = None) -> list[tuple]:
    """Лестница кандидатов (model, quant, max_len, label) по GPU.

    sm80+: как раньше — AWQ-модели из cfg (auto; принудительный
    quantization="awq" убран: у репозиториев cyankiwi конфиг
    compressed-tensors, и явный «awq» давал ValidationError).
    sm<80 (T4): AWQ пропускается, лестница — fp16: известные модели
    из FP16_LADDER с длинами контекста по убыванию (до v6.2.4 у 4B
    было только 4096 — KV-потолок при задушенном видео-бюджете;
    с video:0 первой ступенью снова 8192, 4096 — запасная),
    кастомные из cfg — как раньше (max_len, затем 4096).
    Кэш — первым, но AWQ-запись не переносится на sm<80, и не
    переиспользуется запись с чужой архитектуры (поле cap).
    """
    sm80 = cap >= 80
    out: list[tuple] = []
    if cached:
        _cm = str(cached.get("model") or "")
        ok_cache_entry = (
            not (_is_awq(_cm) and not sm80)
            and int(cached.get("cap", cap)) == cap
            # v6.1.2 (K-DISK): запись с путём из отвязанного датасета
            # (каталога больше нет) — пропускаем, лестница пойдёт с
            # начала и перезапишет кэш
            and not (_cm.startswith("/")
                     and not os.path.isdir(_cm)))
        if ok_cache_entry:
            out.append((cached["model"],
                        None if cached.get("quant") in (None, "auto")
                        else cached["quant"],
                        int(cached["max_len"]),
                        "кэш: " + str(cached.get("label", ""))[:40]))
    if sm80:
        if model:
            out.append((model, None, max_len, "основная, AWQ-авто"))
        for fm in fallbacks:
            out.append((fm, None, max_len, f"fallback {fm}"))
        if model:
            out.append((model, None, 4096, "основная, 4096"))
    else:
        ladder = [x for x in [model, *fallbacks] if x and not _is_awq(x)]
        for fm, _lens in FP16_LADDER:
            if fm not in ladder:
                ladder.append(fm)
        known_lens = dict(FP16_LADDER)
        for fm in ladder:
            lens = known_lens.get(fm) or (max_len, 4096)
            seen: set[int] = set()
            for ml in lens:
                if ml in seen:
                    continue
                seen.add(ml)
                out.append((fm, None, ml, f"fp16 (sm{cap})"))
    # 4.0.4: кэш-запись, совпадающая со ступенью лестницы, — не повод
    # пробовать ту же конфигурацию дважды
    dedup: list[tuple] = []
    uniq: set[tuple] = set()
    for c in out:
        k = (c[0], c[1], c[2])
        if k in uniq:
            continue
        uniq.add(k)
        dedup.append(c)
    return dedup


# ───────── хотфикс 4.0.4/4.0.5: attention-бэкенды vLLM на T4 ─────────────
# Лог 2026-11-10 01:14: авто-выбор vLLM 0.11.1 на sm75 — FLASHINFER, чей
# JIT линкует ядра командой «… -lcuda» — без dev-симлинка libcuda.so это
# «/usr/bin/ld: cannot find -lcuda». Отсюда 4.0.4: ensure_libcuda_link +
# TRITON_ATTN первым на sm<80. Лог 2026-11-10 13:10 (4.0.5): vLLM 0.11.1
# вообще не держит ЯВНЫЙ override для ViT Qwen3-VL — «Qwen3-VL does not
# support AttentionBackendEnum.TRITON_ATTN backend now» (ViT принимает
# только FLASH_ATTN/TORCH_SDPA/XFORMERS/ROCM_AITER_FA), первая проба
# умирала в конструкторе, а взлетало авто (декодер FLASHINFER). Поэтому
# для Qwen3-VL — только авто; TRITON_ATTN первым остаётся для НЕ-qwen3-vl
# моделей на sm<80; на sm80+ (FA2) — авто первым.
def _attention_backends(sm80: bool, model: str = "") -> list[str]:
    """Порядок бэкендов внимания: "" = авто (выбор vLLM).

    Хотфикс 4.0.5: для Qwen3-VL — ТОЛЬКО авто: явный override (любой
    из лестницы) роняет конструктор ViT (см. лог 13:10 — первая проба
    4B@TRITON_ATTN умерла на RuntimeError, авто поднялось с первой
    попытки). Проверено по исходнику vLLM 0.11.1 (qwen3_vl.py).
    """
    if _is_qwen3_vl(model):
        return [""]
    return ["", "TRITON_ATTN"] if sm80 else ["TRITON_ATTN", ""]


def _max_tokens_cap(cfg_tokens: int, model_len: int) -> int:
    """Лимит генерации: max_model_len минус запас на промпт с картинкой.

    Хотфикс 4.0.4: на T4 у 4B контекст 4096 — прежний дефолт max_tokens
    4096 съедал его целиком, не оставляя места промпту (~600 токенов
    картинки при стороне 1536 + ~700 промпта). Резерв 2048, но не
    меньше 1024; явно меньшие лимиты (smoke max_tokens=64) не трогаем.
    """
    if model_len <= 0:
        return int(cfg_tokens)
    return min(int(cfg_tokens), max(1024, model_len - 2048))


def _attempt_plan(model: str, quant: str | None, mlen: int, sm80: bool,
                  util: float = 0.90):
    """4.0.4: плоское произведение attention-бэкенды × kwargs-варианты.

    init_engine идёт по нему одним циклом: TypeError → следующий kwargs
    (тот же бэкенд), общая ошибка → бэкенд помечается мёртвым
    (dead_attn) и пропускается до конца лестницы.
    4.0.5: бэкенды зависят от модели (Qwen3-VL — только авто).
    5.3.2: util протаскивается в каждый вариант kwargs (адаптивный
    потолок по свободной памяти).
    """
    for attn in _attention_backends(sm80, model):
        for kw in _llm_kwargs(model, quant, mlen, util):
            yield attn, kw


# ───────────────────────────── init_engine ────────────────────────────────

# ────────── v6.2.8 (K-ADM-002): захват KV-бюджета из лога vLLM ──────────
# vLLM 0.11.1 (V1) при инициализации EngineCore логирует строку
# «GPU KV cache size: 15,616 tokens» (формат подтверждён боевыми
# vlm.log: сессии 14128 и 15616 ток). В MP-режиме записи
# форвардятся в родительский процесс через Python logging —
# достаточно повесить хендлер ДО init_engine и распарсить сообщение.
# Это единственный надёжный способ узнать ёмкость KV: она зависит от
# профилирования памяти и меняется между сессиями (±1,5k ток).
_KV_LOG_RE = re.compile(
    r"GPU KV cache size:\s*(\d[\d,\. \s]*)tokens", re.I)
_KV_FALLBACK = 13000     # консервативно ниже обеих наблюдённых сессий;
                         # типичная refs-пара 12 380 ≤ 13 000 — батчится
                         # даже на фоллбеке (T3), тяжёлые — честно соло
_KV_HANDLER_ON = False


class _KvLogHandler(logging.Handler):
    """Ловит «GPU KV cache size: N tokens» из любых дочерних логгеров."""

    def emit(self, record: logging.LogRecord) -> None:
        try:
            msg = record.getMessage() or ""
        except Exception:                               # pragma: no cover
            return
        m = _KV_LOG_RE.search(msg)
        if not m:
            return
        try:
            n = int(m.group(1).replace(",", "").replace(" ", "")
                    .replace("\u00a0", "").replace(".", ""))
        except ValueError:                              # pragma: no cover
            return
        if n > 0:
            STATE.kv_tokens = n
            STATE.kv_source = "log:" + (record.name or "?")[:40]


def _install_kv_log_handler() -> None:
    """Идемпотентно повесить KV-хендлер (до init_engine)."""
    global _KV_HANDLER_ON
    if _KV_HANDLER_ON:
        return
    h = _KvLogHandler(level=logging.INFO)
    logging.getLogger().addHandler(h)
    logging.getLogger("vllm").addHandler(h)
    _KV_HANDLER_ON = True


def _kv_from_engine() -> int:
    """KV-бюджет интроспекцией движка (best-effort, V0/V1-совместимо)."""
    try:
        eng = getattr(LLM, "llm_engine", None)
        cc = getattr(eng, "cache_config", None)
        if cc is None and eng is not None:
            vc = getattr(eng, "vllm_config", None)
            cc = getattr(vc, "cache_config", None) if vc is not None else None
        if cc is not None:
            ngb = getattr(cc, "num_gpu_blocks", None)
            bs = (getattr(cc, "cache_block_size", None)
                  or getattr(cc, "block_size", None))
            if ngb and bs:
                return int(ngb) * int(bs)
    except Exception:                                   # pragma: no cover
        pass
    return 0


def _kv_budget() -> int:
    """Эффективный KV-бюджет admission, ток.

    cfg vlm.kv_budget: >0 — явное значение; 0 — авто (захват из лога →
    интроспекция → фоллбек 13 000); <0 — батчинг выключен (возвращает
    -1: правило допуска никогда не соберёт пару).
    """
    try:
        cfg_kv = int(V.get("kv_budget", 0) or 0)
    except (TypeError, ValueError):                      # pragma: no cover
        cfg_kv = 0
    if cfg_kv > 0:
        return cfg_kv
    if cfg_kv < 0:
        return -1
    if STATE.kv_tokens > 0:
        return STATE.kv_tokens
    n = _kv_from_engine()
    if n > 0:
        STATE.kv_tokens = n
        STATE.kv_source = "engine"
        return n
    return _KV_FALLBACK


# ───────── v6.2.8 (K-ADM-001): worst-токены запроса до генерации ─────────
# Текст — токенизатором поднятого движка (точность 100%), картинка —
# ceil(W/28)×ceil(H/28) подготовленного изображения (патч 14, merge 2×2;
# страница 1536×1100 → 55×40 = 2200 — совпадает с замером T3), выход —
# эффективный max_tokens. Фоллбеки (движка ещё нет / тесты): текст
# len/2,8 (кириллица ~2,5–3,2 симв/ток, округляем ВВЕРХ), картинка 2200.
_TOK_CACHE: list = []


def _get_tok():
    """Токенизатор движка (кэш); None — если недоступен."""
    if _TOK_CACHE:
        return _TOK_CACHE[0]
    tok = None
    try:
        if LLM is not None:
            tok = LLM.get_tokenizer()
    except Exception:                                   # pragma: no cover
        tok = None
    _TOK_CACHE.append(tok)
    return tok


def _text_tokens(text: str) -> int:
    tok = _get_tok()
    if tok is not None:
        try:
            return len(tok.encode(text))
        except Exception:                               # pragma: no cover
            pass
    # Фоллбек (движка нет — только тесты/патология): реальная плотность
    # refs-промптов книги 1,70–2,23 симв/ток (T5.2 по 61 странице);
    # делитель 1,6 ЗАВЫШАЕТ оценку — admission безопасно консервативен
    return int(len(text or "") / 1.6) + 1


def _img_tokens(image_b64: str) -> int:
    """Vision-токены Qwen3-VL подготовленной картинки (K-ADM-001)."""
    try:
        img = Image.open(io.BytesIO(base64.b64decode(image_b64)))
        w, h = img.size
        return max(256, ((h + 27) // 28) * ((w + 27) // 28))
    except Exception:                                   # pragma: no cover
        return 2200


def _req_worst(messages: list) -> int:
    """Worst-оценка запроса в токенах: текст + картинка + max_tokens.

    Admission сравнивает СУММУ worst двух страниц с KV-бюджетом с
    запасом 1,05: преемпция vLLМ (пересчёт с нуля) стоит дороже соло.
    """
    text, img_tok = "", 0
    try:
        for part in (messages[0].get("content") or []):
            if part.get("type") == "text":
                text = part.get("text") or ""
            elif part.get("type") == "image_url":
                b64 = str(part.get("image_url", {}).get("url", ""))
                img_tok = _img_tokens(b64.split(",", 1)[-1])
    except Exception:                                   # pragma: no cover
        pass
    cap = _max_tokens_cap(int(V.get("max_tokens", 2048)), STATE.max_len)
    return _text_tokens(text) + img_tok + int(cap)


# v6.2.8 (K-POST-001): единая блокировка движка. LLM.chat офлайн-апи
# не потокобезопасен, а с переносом постов в потоки вызывающих
# батч диспетчера и ретраи вызывающих могут столкнуться. RLock:
# вложенных вызовов из одного потока нет, но реентерабельность —
# дешёвая страховка от будущих рефакторингов.
_ENGINE_LOCK = threading.RLock()

# v6.3.0 (K-OBS-003): честные метрики движка — разделяем время
# ВНУТРИ LLM.chat (busy — движок реально работает) и ожидание замка
# (lock_wait — очередь за движком; в полном прогоне 2026-11-16 именно
# она раздувала «gen=» циклов до 99–193 с при норме 13–19 с).
_ENGINE_STATS = {"busy_s": 0.0, "lock_wait_s": 0.0, "calls": 0}
_ES_LOCK = threading.Lock()


def _engine_stat(busy: float, lock_wait: float) -> None:
    """Учесть одно обращение к движку (K-OBS-003/K-TEL-001)."""
    with _ES_LOCK:
        _ENGINE_STATS["busy_s"] += busy
        _ENGINE_STATS["lock_wait_s"] += lock_wait
        _ENGINE_STATS["calls"] += 1


def _engine_snapshot() -> dict:
    """Снимок счётчиков движка (для дельт цикла и /health)."""
    with _ES_LOCK:
        return dict(_ENGINE_STATS)


_ADM_SAFETY = 1.05


def init_engine() -> bool:
    """Перебор кандидатов с учётом compute capability GPU. Кэш — первым (K-OPT-004).

    Хотфикс 4.0.2: перед импортом vllm чиним exec-биты triton (ptxas) —
    после восстановления сессии Kaggle из persistence у бинарников
    пропадает +x, и triton-JIT (нужен и vLLM) падает Permission denied.
    Хотфикс 4.0.3: vLLM 0.11.1 требует sm80+ для AWQ (compressed-tensors);
    на T4 (sm75) все AWQ-сборки падают. Лестницу строит build_candidates().
    Хотфикс 4.0.4: 1) dev-симлинк libcuda.so (envfix.ensure_libcuda_link)
    — без него JIT-линковка FLASHINFER падает «ld: cannot find -lcuda»;
    2) на sm<80 внимание — сперва TRITON_ATTN (без JIT-линковки), затем
    авто/FLASHINFER; 3) JIT-кэш flashinfer — в persistent /kaggle/working.
    Хотфикс 4.0.5: для Qwen3-VL — только авто-attention (явный override
    роняет ViT-конструктор в vLLM 0.11.1); провал авто помечает модель
    мёртвой (dead_attn — только для явных бэкендов); VRAM — device-уровень.
    """
    global LLM
    from ..deploy.envfix import ensure_triton_exec, ensure_libcuda_link
    ensure_triton_exec()
    ensure_libcuda_link()
    # v6.2.8 (K-ADM-002): хендлер лога — ДО лестницы: строка
    # «GPU KV cache size: N tokens» пишется при инициализации движка
    _install_kv_log_handler()
    # JIT-кэш flashinfer переживает перезапуск сессии только в
    # /kaggle/working (сборка ядер ~2–4 мин); вне Kaggle — дефолт ~/.cache
    if Path("/kaggle/working").is_dir():
        os.environ.setdefault("FLASHINFER_JIT_DIR",
                              "/kaggle/working/cache/flashinfer")
    import torch
    from vllm import LLM as _LLM

    cap = _gpu_cap()
    sm80 = cap >= 80
    LOG.info("GPU: compute capability %s — %s", cap,
             "sm80+, AWQ-сборки доступны" if sm80 else
             "ниже 80: лестница fp16, AWQ пропускаю")

    # 5.3.2: адаптивный потолок gpu_memory_utilization — по свободной
    # памяти устройства (device-уровень, видит и ЧУЖИЕ процессы).
    # Замер один раз, до лестницы: mem_get_info дёшев, но лишние
    # CUDA-вызовы в цикле попыток ни к чему.
    cfg_util = float(V.get("gpu_memory_utilization", 0.90))
    mem_free = mem_total = None
    try:
        mem_free, mem_total = torch.cuda.mem_get_info()
    except Exception:
        pass
    util = _util_headroom(mem_free, mem_total, cfg_util)
    if util < cfg_util:
        LOG.warning("GPU занята посторонними процессами: свободно %.2f "
                    "из %.2f ГБ — gpu_memory_utilization урезан %.2f → "
                    "%.2f (пол 0.25; если и это не взлетит — см. "
                    "gpu-гигиену в ячейке запуска / Restart сессии)",
                    (mem_free or 0) / 1e9, (mem_total or 0) / 1e9,
                    cfg_util, util)

    awq_skipped = [x for x in [str(V.get("model", "")),
                               *[str(t) for t in V.get("fallback_models", [])]]
                   if x and _is_awq(x)]
    if awq_skipped and not sm80:
        LOG.warning("sm%s: пропускаю AWQ-модели (vLLM 0.11.1 требует "
                    "sm80+): %s", cap, awq_skipped)

    ok_cache = Path(os.environ.get("VLM_OK_CACHE",
                                     "/kaggle/working/vllm_ok.json"))
    try:
        cached = json.loads(ok_cache.read_text(encoding="utf-8"))
    except Exception:
        cached = None
    # v6.2.4 (K-MM-001): запись кэша, поднятая ДО фикса video:0, несёт
    # задушенный контекст (4B@4096) и по правилам лестницы встаёт
    # ПЕРВОЙ — фикс молча не сработал бы на существующем /kaggle/working.
    # Действительна только конфигурация с меткой kv="mm-v2" (движок
    # поднят уже с выключенным видео-профилированием).
    if not _ok_cache_entry_valid(cached):
        cached = None

    candidates = build_candidates(
        str(V.get("model", "")),
        [str(t) for t in V.get("fallback_models", [])],
        int(V.get("max_model_len", 8192)), cap, cached)
    if not candidates:                               # pragma: no cover
        LOG.error("лестница кандидатов пуста")
        return False

    dead_attn: set[str] = set()   # 4.0.4/4.0.5: ЯВНЫЕ бэкенды, уронившие движок
    for model, quant, mlen, label in candidates:
        model_dead = False   # 4.0.5: авто упало для ЭТОЙ модели (KV/веса)
        for attn, kw in _attempt_plan(model, quant, mlen, sm80, util):
            if attn in dead_attn or model_dead:
                continue    # мёртвый бэкенд/модель — следующая проба
            try:
                # env наследуется спавнящимся EngineCore — ДО LLM()
                if attn:
                    os.environ["VLLM_ATTENTION_BACKEND"] = attn
                else:
                    os.environ.pop("VLLM_ATTENTION_BACKEND", None)
                LOG.info("пробую %s (%s, len=%s, attn=%s)…",
                         model, quant or "auto", mlen, attn or "auto")
                LLM = _LLM(**kw)
                STATE.model = model
                STATE.quant = quant or "auto"
                STATE.max_len = int(mlen)
                STATE.attn_backend = attn or "auto"
                STATE.ready = True
                STATE.ok = True
                STATE.t_load_s = round(time.time() - T0, 1)
                try:
                    ok_cache.write_text(json.dumps({
                        "model": model, "quant": quant or "auto",
                        "max_len": int(mlen), "label": label, "cap": cap,
                        "kv": "mm-v2",
                    }, ensure_ascii=False), encoding="utf-8")
                except Exception:                       # pragma: no cover
                    pass
                STATE.vram_gb = _vram_used_gb()
                # v6.2.8 (K-ADM-002): KV-бюджет — сразу после подъёма;
                # лог-строка могла уже прийти (хендлер висит), движок —
                # вот он: добираем интроспекцией, если лог промолчал
                kv = _kv_budget()
                LOG.info("OK: %s | квант %s | attn %s | len %s | "
                         "VRAM %.2f ГБ | KV admission: %s ток (%s)",
                         model, STATE.quant, STATE.attn_backend, mlen,
                         STATE.vram_gb, kv,
                         STATE.kv_source or "фоллбек 13000")
                return True
            except TypeError as e:                     # pragma: no cover
                LOG.warning("аргументы не приняты vLLM: %s", e)
                continue
            except Exception as e:                     # pragma: no cover
                msg = f"{type(e).__name__}: {str(e)[:300]}"
                STATE.attempts.append({"model": model,
                                        "quant": quant or "auto",
                                        "max_len": mlen,
                                        "attn": attn or "auto",
                                        "error": msg})
                LOG.warning("не взлетело: %s", msg)
                LLM = None
                gc.collect()
                try:
                    torch.cuda.empty_cache()
                except Exception:
                    pass
                # kwargs-варианты тут бессмысленны (те же аргументы) —
                # 4.0.5: явный бэкенд умирает машинно-глобально (JIT-линковка,
                # неподдержан архитектурой), авто — по-модельно: KV-потолок
                # или битые веса одной модели не должны выключать авто
                # у остальных кандидатов лестницы
                if attn:
                    dead_attn.add(attn)
                else:
                    model_dead = True
                continue
    return False


# ─────────────────────────── sampling / generate ──────────────────────────

def _sampling(max_tokens: int | None = None,
              schema: dict | None = None, *, cap: bool = True,
              temperature: float | None = None):
    """SamplingParams; при schema — structured outputs.

    4.0.6: лестница structured_outputs (vLLM >=0.10; deprecated
    guided_decoding удаляют в 0.12) → guided_decoding → guided_json →
    plain; каждый шаг вниз пишется в лог (раньше — молчаливый except:
    pass, конвейер тихо жил без ограничения формата).

    v6.3.3 (FIX-A3): temperature=None → из конфига (как прежде);
    явное значение — анти-цикловый повтор (случайность ломает
    детерминизм repetition loop при t=0).
    """
    from vllm import SamplingParams
    # 4.0.4: лимит генерации ограничен контекстом движка (минус запас
    # на промпт с картинкой) — на T4 у 4B контекст всего 4096
    tok_req = int(max_tokens or V.get("max_tokens", 2048))
    # 5.2.0: cap=False — токены как есть (вызывающий код уже вычел промпт
    # из контекста: «умный повтор» из _structure_locked)
    tok = _max_tokens_cap(tok_req, STATE.max_len) if cap else tok_req
    temp = (float(V.get("temperature", 0.0))
            if temperature is None else float(temperature))
    base = dict(temperature=temp, top_p=1.0,
                max_tokens=tok)
    if schema is not None:
        # 4.0.6: schema — настоящая JSON Schema (structurer_logic.
        # ANSWER_SCHEMA), а не пример-словарь, как было до хотфикса
        try:
            from vllm.sampling_params import StructuredOutputsParams
            return (SamplingParams(structured_outputs=StructuredOutputsParams(
                                       json=schema), **base),
                    "structured_outputs")
        except Exception as e:                              # pragma: no cover
            LOG.info("structured_outputs не принят (%s) — legacy-ветка",
                     str(e)[:100])
        try:
            from vllm.sampling_params import GuidedDecodingParams
            return (SamplingParams(guided_decoding=GuidedDecodingParams(
                                       json=schema), **base),
                    "guided_decoding")
        except Exception as e:                              # pragma: no cover
            LOG.info("guided_decoding не принят (%s) — guided_json",
                     str(e)[:100])
        try:                                            # pragma: no cover
            return SamplingParams(guided_json=schema, **base), "guided_json"
        except Exception as e:                              # pragma: no cover
            LOG.warning("structured output недоступен (%s) — plain text, "
                        "полагаемся на extract_json + повтор", str(e)[:120])
    return SamplingParams(**base), None


def _chat(messages, sp):
    """vLLM 0.10/0.33: LLM.chat возвращает list, list[list] или
    RequestOutput. Разворачиваем до RequestOutput.

    v6.2.0 (K-CTX-001): ValueError о переполнении контекста (декодер-промпт
    длиннее max_model_len) конвертируется в _CtxOverflow — маркер для
    адаптивной нарезки страницы в _records_for_lines. Раньше ошибка
    всплывала наверх как есть → «structure failed» и страница целиком
    без записей (30/69 боевых карточек).
    """
    for chat_kw in ({"chat_template_kwargs": {"enable_thinking": False}}, {}):
        try:
            # v6.2.8 (K-POST-001): все обращения к движку — под единой
            # блокировкой (батч диспетчера / ретраи вызывающих / smoke).
            # v6.3.0 (K-OBS-003): замок и работа движка — раздельные
            # метрики (ожидание в очереди больше не выдаётся за генерацию)
            t_l0 = time.monotonic()
            with _ENGINE_LOCK:
                t_lk = time.monotonic() - t_l0
                t_b0 = time.monotonic()
                out = LLM.chat(messages, sampling_params=sp, use_tqdm=False,
                               **chat_kw)
                t_busy = time.monotonic() - t_b0
            _engine_stat(t_busy, t_lk)
            _TEL.log("engine_call", n=1,
                     page_id=getattr(_PG_TLS, "page_id", "") or "",
                     lock_wait_s=round(t_lk, 2), busy_s=round(t_busy, 2))
            while isinstance(out, list) and len(out) == 1:
                out = out[0]
            return out
        except TypeError:
            continue
        except ValueError as e:
            if _is_ctx_overflow(e):
                raise _CtxOverflow(str(e)) from e
            raise
    raise RuntimeError("llm.chat не принял вызов")


def _chat_many(convs: list, sp) -> list:
    """v6.2.2 (K-BAT-1): ОДИН вызов vLLM на СПИСОК диалогов (батч).

    vLLM ≥0.10 принимает список диалогов в LLM.chat и возвращает
    list[RequestOutput] В ПОРЯДКЕ диалогов. max_num_seqs=2 (конфиг) —
    запросы раунда исполняются ДРУГ ПАРАЛЛЕЛЬНО другу: wall time
    батча ≈ самой долгой генерации, а не сумме (боевые 0004-R:
    4 последовательные генерации × 60–90 с = 234 с на страницу).

    ValueError о переполнении контекста — _CtxOverflow: vLLM отклоняет
    ВЕСЬ батч, виновник неизвестен — вызывающий (_generate_batch)
    разжимает батч на одиночные вызовы, каждый решает свою судьбу сам.
    """
    for chat_kw in ({"chat_template_kwargs": {"enable_thinking": False}}, {}):
        try:
            # v6.2.8 (K-POST-001): под единой блокировкой движка
            # v6.3.0 (K-OBS-003): ожидание замка != работа движка
            t_l0 = time.monotonic()
            with _ENGINE_LOCK:
                t_lk = time.monotonic() - t_l0
                t_b0 = time.monotonic()
                out = LLM.chat(convs, sampling_params=sp, use_tqdm=False,
                               **chat_kw)
                t_busy = time.monotonic() - t_b0
            _engine_stat(t_busy, t_lk)
            _TEL.log("engine_batch", n=len(convs),
                     page_id=getattr(_PG_TLS, "page_id", "") or "",
                     lock_wait_s=round(t_lk, 2), busy_s=round(t_busy, 2))
            if not isinstance(out, list):
                out = [out]
            if len(out) != len(convs):        # обёртка список-списков
                flat = []
                for item in out:
                    if isinstance(item, list):
                        flat.extend(item)
                    else:
                        flat.append(item)
                out = flat
            if len(out) != len(convs):
                raise RuntimeError(
                    f"llm.chat(батч {len(convs)}) вернул {len(out)} "
                    "результатов — порядок ответов неоднозначен")
            return out
        except TypeError:
            continue
        except ValueError as e:
            if _is_ctx_overflow(e):
                raise _CtxOverflow(str(e)) from e
            raise
    raise RuntimeError("llm.chat не принял вызов")


def _generate(messages, schema: dict | None, max_tokens: int | None = None,
              temperature: float | None = None):
    """Generate: structured → plain при отказе.

    5.2.0: возвращает (text, sp_kind, finish_reason, prompt_len) — по ним
    _structure_locked отличает обрезку (finish_reason='length') и считает
    запас контекста для «умного повтора» с расширенным лимитом.

    5.3.1 (финальный обзор): явный max_tokens больше НЕ перекрывается
    контекстным капом. До фикса _sampling звался с дефолтным cap=True —
    «расширенный лимит» повтора зажимался обратно до max(1024,
    max_len-2048), повтор генерировал ТОт ЖЕ обрезок (temperature=0) и
    съедал 75–125 с впустую. cap=False — ровно для этого флага и
    заведён (комментарий в _sampling существовал с 5.2.0, но его никто
    не передавал). cap=True остаётся только пути по умолчанию
    (max_tokens=None → cfg.max_tokens, ограниченный контекстом).

    v6.3.3 (FIX-A3): temperature — анти-цикловый повтор (см. _sampling).
    """
    sp, sp_kind = _sampling(max_tokens=max_tokens, schema=schema,
                            cap=max_tokens is None, temperature=temperature)
    try:
        out = _chat(messages, sp)
        o = out.outputs[0]
        if sp_kind:
            STATE.structured_output = True
        return (o.text, sp_kind, getattr(o, "finish_reason", None),
                len(getattr(out, "prompt_token_ids", None) or ()))
    except Exception as e:                              # pragma: no cover
        if sp_kind and ("guided" in str(e).lower()
                        or "structured" in str(e).lower()):
            LOG.warning("structured output с картинкой не поддержан (%s) — plain",
                        str(e)[:120])
            sp2, _ = _sampling(max_tokens=max_tokens,
                               cap=max_tokens is None,
                               temperature=temperature)
            out = _chat(messages, sp2)
            o = out.outputs[0]
            STATE.structured_output = False
            return (o.text, None, getattr(o, "finish_reason", None),
                    len(getattr(out, "prompt_token_ids", None) or ()))
        raise


def _generate_batch(reqs: list) -> list:
    """v6.2.2 (K-BAT-1): ПЕРВЫЕ генерации нескольких кусков — одним
    вызовом vLLM.

    reqs: [(messages, schema), ...] — у всех кусков одного раунда
    параметры одинаковы (та же schema, max_tokens по умолчанию/капу),
    поэтому один SamplingParams на весь батч. Возвращает список
    (text, sp_kind, finish, plen) В ПОРЯДКЕ reqs.

    Разжимание батча на одиночные _generate — только когда виновник в
    батче НЕИЗВЕСТЕН и одиночный путь знает больше:
      • _CtxOverflow — vLLM отклонил весь батч (виновник не виден),
        каждый кусок в одиночном режиме либо пройдёт, либо честно
        уйдёт в свой сплит;
      • отказ structured outputs (guided/structured в тексте) — тот же
        fallback, что у одиночного _generate.
    Прочие ошибки идут наверх как есть: скрытая деградация в
    последовательный режим (молча терять параллельность) запрещена.
    """
    if not reqs:
        return []
    if len(reqs) == 1:
        return [_generate(reqs[0][0], reqs[0][1])]
    sp, sp_kind = _sampling(max_tokens=None, schema=reqs[0][1], cap=True)
    try:
        outs = _chat_many([m for m, _ in reqs], sp)
    except _CtxOverflow:
        return [_generate(m, s) for m, s in reqs]
    except Exception as e:                              # pragma: no cover
        if sp_kind and ("guided" in str(e).lower()
                        or "structured" in str(e).lower()):
            LOG.warning("structured output в батче не поддержан (%s) — "
                        "по одному", str(e)[:120])
            return [_generate(m, s) for m, s in reqs]
        raise
    results = []
    for out in outs:
        o = out.outputs[0]
        results.append((o.text, sp_kind, getattr(o, "finish_reason", None),
                        len(getattr(out, "prompt_token_ids", None) or ())))
    if sp_kind:
        STATE.structured_output = True
    return results


# ────────────────────────────── prepare_image ─────────────────────────────

def prepare_image(image_b64: str) -> str:
    side = int(V.get("image_max_side", 1536))
    q = int(V.get("image_quality", 85))
    img = Image.open(io.BytesIO(base64.b64decode(image_b64))).convert("RGB")
    w, h = img.size
    if max(w, h) > side:
        k = side / max(w, h)
        img = img.resize((max(1, int(w * k)), max(1, int(h * k))),
                          Image.LANCZOS)
    buf = io.BytesIO()
    img.save(buf, "JPEG", quality=q)
    return base64.b64encode(buf.getvalue()).decode()


# ─────────────────────────────── FastAPI ─────────────────────────────────

app = FastAPI(title="structurer v3")


class StructureIn(BaseModel):
    image_b64: str = ""
    doc_type: str = ""
    profile: dict = {}
    lines: list = []
    mode: str = "htr+vlm"
    page_id: str = ""
    book: str = ""


@app.get("/health")
def health() -> dict:
    # v6.2.6 (K-OBS-001): эффективные значения конфига и счётчики
    # диспетчера. Разбор прогона v6.2.5 показал: без них невозможно
    # понять, работал ли батчинг (1 батч на 9 пар) и какой max_tokens
    # реально активен (cfg.json с прошлой сессии молча держал 4096).
    # v6.2.8 (K-OBS-002): + KV-бюджет admission (значение/источник/cfg)
    # и счётчики допуска пар — приёмка проверяет, что допроизошло и
    # почему (тяжёлая пара — легитимный соло).
    return {"ok": STATE.ok, "ready": STATE.ready, "error": STATE.error,
            "model": STATE.model, "quant": STATE.quant,
            "max_len": STATE.max_len, "attn": STATE.attn_backend,
            "vram_gb": STATE.vram_gb, "t_load_s": STATE.t_load_s,
            "attempts": STATE.attempts,
            "structured_output": STATE.structured_output,
            "effective": {
                "max_tokens": _max_tokens_cap(int(V.get("max_tokens", 2048)),
                                              int(STATE.max_len or 0)),
                "max_num_seqs": int(V.get("max_num_seqs", 2)),
                "batch_wait_s": float(V.get("batch_wait_s", 12) or 0),
                "out_style": str(V.get("out_style", "refs")),
                "cfg_max_tokens": int(V.get("max_tokens", 2048)),
                "kv_budget": _kv_budget(),
                "kv_source": STATE.kv_source or "fallback-13000",
                "kv_cfg": V.get("kv_budget", 0),
                # v6.3.3 (FIX-A): антицикловые рычаги — приёмка 5b
                # проверяет их активность (инцидент 2026-11-20:
                # каскад 7-L/7-R 753/921 с без них)
                "page_deadline_s": float(V.get("page_deadline_s", 780)
                                          or 0),
                "extended_retry_per_page": int(
                    V.get("extended_retry_per_page", 1)),
                "loop_temperature": float(V.get("loop_temperature", 0.2)),
            },
            "admission": {
                "admit_ok": _DISPATCH_STATS["admit_ok"],
                "admit_reject": _DISPATCH_STATS["admit_reject"],
                "last": _DISPATCH_STATS["last_admit"],
            },
            # v6.3.0 (K-OBS-003/K-TEL-001): честные метрики движка
            # (busy vs ожидание замка) и состояние телеметрии
            "engine": _engine_snapshot(),
            "telemetry": _TEL.stats(),
            "dispatch": dict(_DISPATCH_STATS)}


# v6.2.5 держал _GPU_LOCK «для небатчевого пути», но НИКТО его не брал
# (мёртвый код с момента появления диспетчера) — убран, чтобы не
# создавать иллюзию синхронизации (K-OBS, разбор v6.2.6).


# ────────────── v6.2.5 (K-BAT-3): диспетчер батчинга страниц ──────────────
# Все /structure идут через ОДИН поток-диспетчер: до max_num_seqs
# страниц за цикл, их первые генерации — одним LLM.chat (движок vLLM
# декодирует их параллельно, max_num_seqs=2). Очередь FIFO.
#
# v6.2.8 (K-ADM-003/K-POST-001) — диспетчер v3:
#   • первые генерации группы допускаются по KV-правилу
#     (worst_A+worst_B)×1,05 ≤ KV — см. _req_worst/_kv_budget;
#     отклонённая пара: голова исполняется соло, сосед возвращается
#     в голову очереди (FIFO сохранён; лайвлока нет — голова всегда
#     исполняется);
#   • диспетчер исполняет ТОЛЬКО первые генерации и СРАЗУ берёт
#     следующий цикл — пост-обработка (разбор/гидрация/валидация/
#     ретраи) идёт в потоках вызвавших /structure (K-POST-001);
#   • все обращения к движку — под _ENGINE_LOCK: батч диспетчера и
#     редкие ретраи вызывающих сериализуются (LLM.chat не
#     потокобезопасен), но посты больше не блокируют следующую пару
#     (в v6.2.6 соло-посты внутри цикла стоили +26/+207 с);
#   • каждый цикл пишет в лог worst против KV и причину решения.
_JOB_Q: Queue = Queue()
_DISPATCHER_LOCK = threading.Lock()
_DISPATCHER_ON = False
_STATS_LOCK = threading.Lock()
_DISPATCH_STATS = {"cycles": 0, "batched": 0, "solo": 0,
                   "pages": 0, "sum_wait_s": 0.0, "sum_gen_s": 0.0,
                   "last": "", "admit_ok": 0, "admit_reject": 0,
                   "last_admit": ""}
# прегенерации батча для ТЕКУЩЕЙ страницы (кладёт _run_page, читает
# _structure_locked в начале чанк-цикла; thread-local — с v6.2.8
# _run_page исполняется в потоке ВЫЗЫВАЮЩЕГО, у каждого свой TLS)
_PG_TLS = threading.local()


def _first_round_chunks(body) -> list:
    """Куски ПЕРВОГО раунда страницы: [(lines, image_b64), …].

    Зеркально чанкованию _structure_locked: 1 чанк обычно, 2 —
    плотная страница (> chunk_lines строк). Диспетчер собирает первые
    запросы ВСЕХ кусков — у 2-чанковой страницы обе половины уходят в
    один батч (в v6.2.4 чанки исполнялись строго последовательно).
    """
    lines = body.lines or []
    chunk_thr = int(V.get("chunk_lines", 65))
    chunks = _split_chunks(lines, chunk_thr)
    if len(chunks) == 1:
        return [(lines, body.image_b64)]
    return [(ch, _crop_image_to_lines(body.image_b64, ch))
            for ch in chunks]


def _run_page(body, t0: float, pregens) -> dict:
    """Выполнить страницу (с прегенерациями диспетчера или без).

    v6.2.8 (K-POST-001): вызывается в ПОТОКЕ ВЫЗЫВАЮЩЕГО /structure —
    посты двух страниц пары идут параллельно; ретраи внутри берут
    _ENGINE_LOCK (обращения к движку сериализованы глобально).
    v6.3.0 (K-TEL-001): page_id — в TLS: телеметрии ретраев нужно
    знать, чья это страница, без изменения сигнатур (фейки тестов
    с 4 аргументами остаются валидны).
    """
    if pregens:
        _PG_TLS.pregens = list(pregens)
    _PG_TLS.page_id = str(getattr(body, "page_id", "") or "")
    # v6.3.3 (FIX-A4): дедлайн страницы — каскад генераций (повторы/
    # сплиты) не работает дольше vlm.page_deadline_s (дефолт 780 с —
    # с запасом до timeout_vlm_s=900 шлюза: гейтвей успеет получить
    # ответ с salvage, а не уронить страницу в фолбэк «недоступен»).
    # 0/отрицательное — выключено. Счётчик расширенных повторов — тоже
    # на страницу (FIX-A2): у половин сплита больше СВОИХ повторов нет.
    _PG_TLS.extended_used = 0
    try:
        deadline_s = float(V.get("page_deadline_s", 780) or 0)
    except (TypeError, ValueError):
        deadline_s = 0.0
    _PG_TLS.deadline = (time.monotonic() + deadline_s) if deadline_s > 0 \
        else None
    try:
        return _structure_locked(body, t0)
    finally:
        _PG_TLS.pregens = None
        _PG_TLS.deadline = None


def _collect_jobs(n_max: int, wait_s: float) -> list:
    """Взять голову и дособрать до n_max работ в окне wait_s."""
    jobs = [_JOB_Q.get()]
    if n_max > 1 and wait_s > 0:
        deadline = time.monotonic() + wait_s
        while len(jobs) < n_max:
            left = deadline - time.monotonic()
            if left <= 0:
                break
            try:
                jobs.append(_JOB_Q.get(timeout=left))
            except Empty:
                break
    return jobs


def _dispatch_cycle() -> None:
    """Один цикл диспетчера v3 (v6.2.8 — K-ADM-003 + K-POST-001).

    1) собрать работы в окне batch_wait_s;
    2) построить первые запросы и посчитать worst-токены (K-ADM-001);
    3) выбрать группу допуска: расширять, пока (Σ worst)×1,05 ≤ KV;
       отклонённые — в голову очереди (их возьмёт следующий цикл);
    4) исполнить первые генерации группы одним LLM.chat (пара —
       реальный параллелизм декода);
    5) раздать прегенерации, разбудить вызывающих — посты пойдут в ИХ
       потоках параллельно; диспетчер НЕ ждёт и берёт следующий цикл.
    """
    n_max = max(1, int(V.get("max_num_seqs", 2)))
    _bw = V.get("batch_wait_s", 12)
    wait_s = float(_bw) if _bw is not None else 12.0
    jobs = _collect_jobs(n_max, wait_s)
    ids = [getattr(jb["body"], "page_id", "?") or "?" for jb in jobs]
    t_cycle = time.monotonic()          # окно закрыто — старт исполнения
    for jb in jobs:
        jb["wait_s"] = max(0.0, t_cycle - jb["t_mono"])

    # ── K-ADM-001: первые запросы + worst-токены каждого запроса ──
    per_reqs: list[list] = []
    per_req_worst: list[list[int]] = []
    for jb in jobs:
        reqs: list = []
        try:
            for lines, b64 in _first_round_chunks(jb["body"]):
                messages, schema = _build_request(
                    jb["body"].doc_type, jb["body"].profile, lines, b64)
                reqs.append((messages, schema))
        except Exception as e:                        # pragma: no cover
            LOG.warning("страница %s: первые запросы не собрались "
                        "(%s) — соло-путь без прегенераций",
                        getattr(jb["body"], "page_id", "?"),
                        str(e)[:120])
        per_reqs.append(reqs)
        per_req_worst.append([_req_worst(m) for m, _s in reqs])

    # ── K-ADM-003/004: группа допуска (голова исполняется всегда) ──
    # v6.2.9 (K-ADM-004): критерий — сумма n_seq НАИБОЛЬШИХ worst
    # среди запросов группы × 1,05 ≤ KV. Планировщик vLLM держит в
    # бегущих не более max_num_seqs запросов (ожидающие KV не
    # потребляют), поэтому для «плотная страница (2 чанка) + сосед"
    # достаточно убедиться, что два самых тяжёлых влезают. Прежняя
    # сумма ВСЕХ worst отвергала такие пары всегда (контрольный
    # прогон 2026-11-16: 0005+0007 = 16147 > 14872 при топ-2
    # 11208 ≤ 14872 — единственная причина E.batched=0).
    kv = _kv_budget()
    n_seq = max(1, int(V.get("max_num_seqs", 2)))

    def _topn(ws: list) -> int:
        return sum(sorted(ws, reverse=True)[:n_seq])

    sel = [0]
    if len(jobs) > 1 and kv > 0:
        flat = list(per_req_worst[0])
        for i in range(1, len(jobs)):
            cand = flat + per_req_worst[i]
            if _topn(cand) * _ADM_SAFETY <= kv:
                sel.append(i)
                flat = cand
            else:
                break
    group = [jobs[i] for i in sel]
    group_ids = [ids[i] for i in sel]
    group_worst = _topn([w for i in sel for w in per_req_worst[i]])
    # отклонённые — в голову очереди (обратный порядок = прямой FIFO)
    for jb in reversed([j for i, j in enumerate(jobs) if i not in sel]):
        _JOB_Q.queue.appendleft(jb)

    kind = "батч %d" % len(group) if len(group) > 1 else "соло"
    if len(jobs) > 1:
        pair_top = _topn(per_req_worst[0] + per_req_worst[1])
        with _STATS_LOCK:
            if len(group) > 1:
                _DISPATCH_STATS["admit_ok"] += 1
                _DISPATCH_STATS["last_admit"] = (
                    "пара [%s] top%d=%d<=%d" % ("+".join(group_ids),
                                                n_seq, group_worst, kv))
            else:
                _DISPATCH_STATS["admit_reject"] += 1
                _DISPATCH_STATS["last_admit"] = (
                    "пара [%s] отклонена: top%d=%d>%d — голова соло"
                    % ("+".join(ids[:2]), n_seq, pair_top,
                       int(kv / _ADM_SAFETY)))
        why = (" top%d=%d/%d" % (n_seq, group_worst, kv)
               if len(group) > 1 else
               " admission: top%d=%d>%d" % (n_seq, pair_top,
                                            int(kv / _ADM_SAFETY)))
    else:
        why = (" top%d=%d/%d" % (n_seq, group_worst, kv) if kv > 0 else "")
    LOG.info("цикл VLM: %s [%s] — первые генерации%s",
             kind, "+".join(group_ids), why)

    # ── первые генерации группы одним вызовом движка ──
    reqs = [r for i in sel for r in per_reqs[i]]
    owners = [gi for gi, i in enumerate(sel) for _ in per_reqs[i]]
    pregens: list = [None] * len(group)
    cyc_s = 0.0            # v6.2.9: wall фазы генераций (для meta)
    eng_busy = 0.0         # v6.3.0 (K-OBS-003): движок реально работал
    eng_lock_wait = 0.0    # v6.3.0: очередь за _ENGINE_LOCK в этом цикле
    if reqs:
        try:
            snap0 = _engine_snapshot()
            t_g0 = time.monotonic()
            gens = _generate_batch(reqs)
            cyc_s = round(time.monotonic() - t_g0, 1)
            snap1 = _engine_snapshot()
            eng_busy = round(snap1["busy_s"] - snap0["busy_s"], 1)
            eng_lock_wait = round(snap1["lock_wait_s"]
                                  - snap0["lock_wait_s"], 1)
            per_job: dict[int, list] = {gi: [] for gi in range(len(group))}
            for (msgs, schema), gen, gi in zip(reqs, gens, owners):
                per_job[gi].append((msgs, schema, *gen))
            for gi, lst in per_job.items():
                if lst:
                    pregens[gi] = lst
        except Exception as e:
            # батч целиком не прошёл — страницы исполняются полностью
            # в потоках вызывающих (ретраи/сплиты сами решат судьбу)
            LOG.warning("первые генерации группы не прошли (%s) — "
                        "страницы по одной в потоках вызывающих",
                        str(e)[:120])
            pregens = [None] * len(group)
            cyc_s = 0.0

    # ── раздать прегенерации и разбудить вызывающих (K-POST-001) ──
    for jb, pg in zip(group, pregens):
        jb["pregens"] = pg
        jb["cyc_s"] = cyc_s
        jb["event"].set()
    with _STATS_LOCK:
        _DISPATCH_STATS["cycles"] += 1
        if len(group) > 1:
            _DISPATCH_STATS["batched"] += 1
        else:
            _DISPATCH_STATS["solo"] += 1
        _DISPATCH_STATS["pages"] += len(group)
        _DISPATCH_STATS["sum_wait_s"] = round(
            _DISPATCH_STATS["sum_wait_s"]
            + sum(float(jb.get("wait_s") or 0) for jb in group), 1)
        _DISPATCH_STATS["last"] = f"{kind} [{'+'.join(group_ids)}]"
    # v6.3.0 (K-OBS-003): «gen=» больше не врёт — рядом с wall цикла
    # печатаются работа движка и ожидание замка (в прогоне 2026-11-16
    # «gen=193,1 с» у соло [18-R] был на ~90% ожиданием чужого ретрая)
    wall_s = round(time.monotonic() - t_cycle, 1)
    LOG.info("цикл VLM завершён: %s [%s] wall=%.1f с "
             "(движок %.1f с, ожидание замка %.1f с)",
             kind, "+".join(group_ids), wall_s, eng_busy, eng_lock_wait)
    _TEL.log("cycle", kind=kind, pages="+".join(group_ids),
             wall_s=wall_s, engine_busy_s=eng_busy,
             lock_wait_s=eng_lock_wait, cyc_s=cyc_s,
             n_reqs=len(reqs), admit_top=group_worst, kv=kv,
             queue_left=_JOB_Q.qsize())


def _dispatcher_main() -> None:
    while True:
        try:
            _dispatch_cycle()
        except Exception:                           # pragma: no cover
            LOG.exception("цикл диспетчера упал — продолжаю")


def _ensure_dispatcher() -> None:
    """Запустить диспетчер (лениво, один раз, идемпотентно)."""
    global _DISPATCHER_ON
    if _DISPATCHER_ON:
        return
    with _DISPATCHER_LOCK:
        if _DISPATCHER_ON:
            return
        threading.Thread(target=_dispatcher_main, daemon=True,
                         name="vlm-dispatch").start()
        _DISPATCHER_ON = True
        LOG.info("диспетчер VLM v3: окно %.0f с, admission "
                 "(Σworst)×%.2f ≤ KV (KV: %s ток, %s), посты — в "
                 "потоках вызывающих",
                 float(V.get("batch_wait_s", 12) or 0), _ADM_SAFETY,
                 _kv_budget(), STATE.kv_source or "фоллбек 13000")


@app.post("/structure")
def structure(body: StructureIn) -> dict:
    if os.environ.get("VLM_DISABLE") == "1":
        return {"ok": False,
                "error": "VLM отключён по конфигу (smoke не прошёл)",
                "records": [], "vlm_notes": []}
    if not STATE.ok:
        return {"ok": False,
                "error": "VLM не поднялся (см. /health, smoke.json)",
                "records": [], "vlm_notes": []}
    t0 = time.time()
    # v6.2.5 (K-BAT-3): работа уходит в очередь диспетчера — первые
    # генерации двух страниц исполняются одним батчем vLLM.
    # v6.2.8 (K-POST-001): диспетчер будит нас, когда первые генерации
    # готовы (событие), а пост-обработка выполняется ЗДЕСЬ, в потоке
    # вызывающего — параллельно с соседом по паре; диспетчер в это
    # время уже ведёт следующую пару. Все генерации (ретраи, сплиты)
    # берут _ENGINE_LOCK — движок один, сериализация честная.
    _ensure_dispatcher()
    jb = {"body": body, "t0": t0, "t_mono": time.monotonic(),
          "event": threading.Event(), "pregens": None,
          "wait_s": None, "gen_s": None}
    _JOB_Q.put(jb)
    timeout_s = float(V.get("job_timeout_s", 3600) or 3600)
    if not jb["event"].wait(timeout_s):             # pragma: no cover
        return {"ok": False,
                "error": "таймаут очереди VLM (диспетчер не ответил)",
                "records": [], "vlm_notes": []}
    t_job0 = time.monotonic()
    try:
        result = _run_page(body, t0, jb["pregens"])
    except Exception as e:                          # pragma: no cover
        LOG.exception("structure failed (пост в вызывающем)")
        result = {"ok": False, "error": f"{type(e).__name__}: {e}",
                  "records": [], "vlm_notes": []}
    finally:
        jb["gen_s"] = round(time.monotonic() - t_job0, 1)
        with _STATS_LOCK:
            _DISPATCH_STATS["sum_gen_s"] = round(
                _DISPATCH_STATS["sum_gen_s"] + jb["gen_s"], 1)
    if isinstance(result, dict):
        meta = result.get("meta") or {}
        meta["wait_s"] = round(float(jb.get("wait_s") or 0), 1)
        meta["gen_s"] = jb.get("gen_s")
        # v6.2.9: генерации цикла отдельно от поста (K-POST-001 развёл
        # фазы по потокам — приёмка суммирует cyc_s+gen_s)
        meta["cyc_s"] = jb.get("cyc_s")
        # v6.3.0 (K-OBS-003): честные метрики движка в meta карточки
        es = _engine_snapshot()
        meta["engine_calls"] = es["calls"]
        meta["engine_busy_s"] = round(es["busy_s"], 1)
        meta["engine_lock_wait_s"] = round(es["lock_wait_s"], 1)
        result["meta"] = meta
    # v6.3.0 (K-TEL-001): постраничная телеметрия — всё, что нужно
    # для разбора скорости без ручного парсинга логов
    _TEL.log("page",
             page_id=str(getattr(body, "page_id", "") or ""),
             book=str(getattr(body, "book", "") or ""),
             ok=bool(result.get("ok")),
             n_records=len(result.get("records") or []),
             n_notes=len(result.get("vlm_notes") or []),
             wait_s=round(float(jb.get("wait_s") or 0), 1),
             cyc_s=jb.get("cyc_s"), gen_s=jb.get("gen_s"),
             elapsed_s=round(time.time() - t0, 1),
             out_style=str(V.get("out_style", "full")),
             max_tokens=int(V.get("max_tokens", 2048)))
    return result


def _parse_json_lenient(text: str) -> tuple[dict | None, bool]:
    """extract_json, при обрезанном ответе — salvage. → (data, salvaged).

    5.2.0 (Problem 3): ответ VLM на плотной странице резался на лимите
    токенов посреди записи; ремонт закрывает скобки по последней целой
    записи и возвращает спасённые данные вместо полного провала.
    """
    try:
        return extract_json(text), False
    except Exception:
        pass
    data = salvage_json(text)
    if isinstance(data, dict):
        return data, True
    return None, False


# ── v6.1 (P2-5): чанкование плотных страниц ──

# v6.2.0 (K-CTX-001): переполнение контекста Qwen3-VL-4B на T4
# (max_model_len=4096). Боевые логи vlm.log: 30/69 карточек — «structure
# failed» после ValueError «decoder prompt (length 4097..4745) is longer
# than the maximum model length of 4096»; существующее чанкование >65 строк
# не помогало — страницы 26–60 строк тоже переполнялись (картинка ~2000
# vision-токенов + строки + инструкции). Фикс: запрос, отклонённый по
# контексту, РЕЖЕТСЯ на части (кроп уменьшает и vision-токены), записи
# сливаются с дедупом по source_lines и перенумерацией. Резать больше
# некуда — честный ok=False с причиной.

_CTX_OVERFLOW_RE = re.compile(
    r"decoder prompt.*longer than the maximum model length", re.I)


class _CtxOverflow(ValueError):
    """Промпт не влез в контекст модели (vLLM rejects запрос целиком)."""


class _OutputOverflow(Exception):
    """v6.2.1 (K-OUT-001, баг 4): ответ VLM обрезан лимитом токенов или
    не парсится — записи теряются. Поднимается _generate_records,
    ловится _records_for_lines: кусок режется пополам; на маленьком
    куске отдаётся salvage (если спаслось) или честный BadJSON.

    salvage — частично распарсенные данные (могут быть None)."""

    def __init__(self, msg: str, salvage: dict | None = None):
        super().__init__(msg)
        self.salvage = salvage


def _is_ctx_overflow(exc: BaseException) -> bool:
    """ValueError-подобная ошибка переполнения контекста (по тексту vLLM).
    RuntimeError с тем же текстом — НЕ переполнение (см. тесты)."""
    return (isinstance(exc, ValueError)
            and bool(_CTX_OVERFLOW_RE.search(str(exc) or "")))


class _PageDeadline(Exception):
    """v6.3.3 (FIX-A4): бюджет страницы исчерпан (vlm.page_deadline_s).

    Инцидент 2026-11-20 (Ефановка 1871, 7-L): каскад «обрезка → повтор
    3072 → повтор-JSON → сплит → у половин снова обрезка…» работал
    921 с — гейтвей (timeout_vlm_s=900) отдал фолбэк-карточку без
    записей, а VLM продолжал жечь GPU ещё ~20 мин впустую. Дедлайн
    останавливает каскад ЗАРАНЕЕ: спасённые записи едут в salvage,
    страница отвечает ДО таймаута шлюза.

    НЕ ловится промежуточными обработчиками (_records_for_lines /
    _split_and_merge / _solve_parts_rounds) — только верхним
    _structure_locked."""

    def __init__(self, msg: str, salvage: dict | None = None):
        super().__init__(msg)
        self.salvage = salvage


def _page_deadline_left() -> float | None:
    """Сколько осталось до дедлайна страницы (с); None — выключен."""
    dl = getattr(_PG_TLS, "deadline", None)
    if not dl:
        return None
    return dl - time.monotonic()


def _looks_looped(text: str) -> bool:
    """v6.3.3 (FIX-A1): ответ модели — цикл повторов (repetition loop).

    Инцидент 2026-11-20: страница 7-R (ВСЕГО 18 строк HTR!) сгенерировала
    2048 токенов — это не плотность (нормальный refs-ответ на 18 строк —
    ~400 токенов), а ЗАЦИКЛИВАНИЕ декодера при temperature=0. Каждый
    «расширенный повтор» того же промпта давал тот же цикл (233 с
    впустую), и только сплит с маленькими кусками цикл рвал.

    Два независимых признака (достаточно одного):
      • по строкам: ≥10 непустых строк, и уникальных < 50% — модель
        гоняет одни и те же записи по кругу;
      • по сжатию: zlib-доля < 0.12 на тексте ≥1500 символов —
        циклы сжимаются на порядок лучше живого JSON.
    """
    t = str(text or "")
    if len(t) < 400:
        return False
    lines = [ln.strip() for ln in t.splitlines() if ln.strip()]
    if len(lines) >= 10:
        uniq = len(set(lines))
        if uniq / len(lines) < 0.5:
            return True
    if len(t) >= 1500:
        try:
            import zlib
            if len(zlib.compress(t.encode("utf-8"))) / len(t) < 0.12:
                return True
        except Exception:                             # pragma: no cover
            pass
    return False


# минимум строк в куске: ниже — не режем (промпт всё равно не уменьшится
# заметно), отдаём честную ошибку
_MIN_CTX_CHUNK_LINES = 12
# глубина рекурсивной нарезки: защита от вырожденных случаев
_MAX_CTX_SPLITS = 4


def _records_for_lines(doc_type: str, profile: dict, lines: list,
                        image_b64: str, depth: int = 0, pregen=None):
    """Записи для набора строк; при переполнении контекста/обрезке
    ответа кусок РЕЖЕТСЯ пополам и части идут отдельными запросами.

    v6.2.5 (K-BAT-3): pregen — уже выполненная первая генерация
    (батч диспетчера собрал её вместе с соседней страницей);
    передаётся только на ВЕРХНЕМ вызове (depth=0), рекурсивные
    сплиты всегда генерируют сами.

    v6.2.1 (K-OUT-001, баг 4): ТА ЖЕ механика для ОБРЕЗКИ ответа и
    BadJSON — раньше salvage молча терял записи на плотных страницах
    («ответ VLM обрезан лимитом токенов» в боевых vlm_notes), а BadJSON
    оставлял страницу без записей вовсе (инцидент 0010-R).

    v6.2.2 (K-BAT-1): половины сплита исполняются БАТЧЕМ — одним
    вызовом vLLM (см. _solve_parts_rounds): wall time плотной
    страницы ≈ (число раундов) × (самая долгая генерация), а не сумма
    всех генераций (боевые 0004-R: 234 с на страницу из 4
    последовательных генераций).

    Возвращает (data, sp_kind, note) — как _generate_records. Кроп картинки
    берётся от ИСХОДНОГО образа: у половины вдвое больше вертикальных
    пикселей при prepare_image(1536) и вдвое меньше vision-токенов.
    """
    if depth == 0:
        # v6.3.3 (FIX-A2): бюджет расширенных повторов — на кусок
        # верхнего уровня (рекурсивные сплиты делят его дальше; прямые
        # вызовы из тестов каждый раз начинают с чистого счётчика)
        _PG_TLS.extended_used = 0
    try:
        # pregen передаётся ТОЛЬКО когда есть (батч диспетчера): старые
        # патчи/фейки _generate_records с 4 аргументами остаются валидны
        if pregen is not None:
            return _generate_records(doc_type, profile, lines, image_b64,
                                     pregen=pregen)
        return _generate_records(doc_type, profile, lines, image_b64)
    except _OutputOverflow as e:
        return _split_or_salvage_out(doc_type, profile, lines, image_b64,
                                     depth, e)
    except _CtxOverflow as e:
        return _split_and_merge(doc_type, profile, lines, image_b64,
                                depth, e, mode="ctx")
    except ValueError as e:            # путь без конвертации в _chat
        if _is_ctx_overflow(e):
            return _split_and_merge(doc_type, profile, lines, image_b64,
                                    depth, e, mode="ctx")
        raise


def _split_or_salvage_out(doc_type, profile, lines, image_b64, depth, err):
    """Ответ обрезан/нечитаем и записи теряются (K-OUT-001).

    Кусок > _MIN_CTX_CHUNK_LINES строк режется пополам — половины
    меньше → JSON короче → не режется лимитом. Резать некуда (маленький
    кусок/исчерпана глубина) — отдаём спасённые целые записи с честной
    заметкой; если не спаслось ничего — честный BadJSON наверх.
    """
    if depth >= _MAX_CTX_SPLITS or len(lines) <= _MIN_CTX_CHUNK_LINES:
        salv = getattr(err, "salvage", None)
        if isinstance(salv, dict) and salv.get("records"):
            return salv, None, (
                "ответ VLM обрезан лимитом токенов — сохранены целые "
                "записи (salvage); кусок меньше порога нарезки")
        raise BadJSON(str(err)) from err
    return _split_and_merge(doc_type, profile, lines, image_b64,
                            depth, err, mode="out")


# заметка о сплите для каждого mode (K-OUT-001/K-CTX-001, тексты
# сохранены из v6.2.0/v6.2.1 — на них завязаны заметки карточек и тесты)
_SPLIT_NOTE = {
    "out": "ответ VLM обрезан/битый ({n} строк) — "
           "кусок разбит на {k} части",
    "ctx": "переполнение контекста ({n} строк) — "
           "кусок разбит на {k} части",
}


def _split_and_merge(doc_type, profile, lines, image_b64, depth, err,
                     mode: str):
    """Сплит куска пополам → раундовый батч — слияние (v6.2.2).

    Единая реализация для обеих причин (v6.2.1 держала два зеркальных
    метода — _split_and_merge_out/_split_and_merge_ctx — с разницей
    только в guard-исключении и тексте заметки):
      • mode="out" — обрезка вывода/BadJSON (K-OUT-001);
      • mode="ctx" — переполнение контекста (K-CTX-001).

    Половины БЕЗ перекрытия (как в v6.2.1): дедуп по source_lines при
    перекрытии не спасает от «одиночная строка vs пара» на стыке, а
    строгие половины дают предсказуемое полное покрытие строк. Кроп
    — от исходного образа (vision-токены тоже уменьшаются).
    """
    give_up = (_CtxOverflow(f"переполнение контекста: {err}") if mode == "ctx"
               else BadJSON(f"обрезка вывода: {err}"))
    if depth >= _MAX_CTX_SPLITS or len(lines) <= _MIN_CTX_CHUNK_LINES:
        raise give_up from err
    half = len(lines) // 2
    parts = [lines[:half], lines[half:]]
    if not parts[0] or not parts[1]:    # режется некуда — сдаёмся
        raise give_up from err
    head = _SPLIT_NOTE[mode].format(n=len(lines), k=len(parts))
    results, split_notes = _solve_parts_rounds(
        doc_type, profile, parts, image_b64, depth + 1)
    merged: dict = {"records": []}
    sp_kind = None
    notes: list[str] = [head] + split_notes
    for d, kind, note in results:
        sp_kind = sp_kind or kind
        if note:
            notes.append(note)
        merged["records"].extend((d or {}).get("records") or [])
    return merged, sp_kind, "; ".join(notes)


def _solve_parts_rounds(doc_type, profile, parts, image_b64, depth):
    """Куски одного сплита — раундами по ОДНОМУ вызову vLLM (K-BAT-1).

    Раунд: первые генерации ВСЕХ ожидающих кусков — одним батчем
    (_generate_batch → один LLM.chat; max_num_seqs=2 — параллельно).
    Пост-обработка каждого куска — та же, что в одиночном пути
    (_generate_records с pregen: ретраи одиночные, salvage там же);
    куски, которых не хватило, режутся пополам и попадают в СЛЕДУЮЩИЙ
    раунд (их половины снова батчем).

    → (results, split_notes): results — список (data, sp_kind, note)
    по порядку исходных parts; split_notes — заметки промежуточных
    сплитов в порядке раундов.
    """
    results: list = [None] * len(parts)
    split_notes: list[str] = []
    # кроп каждой части — ОДИН раз (не пересчитывается в раундах)
    work = [{"idx": i, "lines": p, "depth": depth,
             "b64": _crop_image_to_lines(image_b64, p)}
            for i, p in enumerate(parts)]
    while work:
        # v6.3.3 (FIX-A4): дедлайн страницы — новый раунд генераций не
        # начинается, если бюджет исчерпан; собранное уезжает в salvage
        dl_left = _page_deadline_left()
        if dl_left is not None and dl_left <= 0:
            salv: dict = {"records": []}
            for d, _k, _n in [r for r in results if r]:
                salv["records"].extend((d or {}).get("records") or [])
            _TEL.log("page_deadline_hit", stage="split_round",
                     page_id=getattr(_PG_TLS, "page_id", "") or "",
                     parts_left=len(work),
                     salvage_records=len(salv["records"]))
            raise _PageDeadline(
                f"бюджет страницы исчерпан (осталось кусков: {len(work)})",
                salvage=salv)
        reqs = [_build_request(doc_type, profile, j["lines"], j["b64"])
                for j in work]
        gens = _generate_batch(reqs)
        next_work = []
        for j, req, gen in zip(work, reqs, gens):
            try:
                results[j["idx"]] = _generate_records(
                    doc_type, profile, j["lines"], j["b64"],
                    pregen=(req[0], req[1], *gen))
            except _OutputOverflow as e:
                salv = getattr(e, "salvage", None)
                if (j["depth"] >= _MAX_CTX_SPLITS
                        or len(j["lines"]) <= _MIN_CTX_CHUNK_LINES):
                    if isinstance(salv, dict) and salv.get("records"):
                        results[j["idx"]] = (salv, None, (
                            "ответ VLM обрезан лимитом токенов — сохранены "
                            "целые записи (salvage); кусок меньше порога "
                            "нарезки"))
                    else:
                        raise BadJSON(str(e)) from e
                    continue
                half = len(j["lines"]) // 2
                sub = [j["lines"][:half], j["lines"][half:]]
                if not sub[0] or not sub[1]:
                    raise BadJSON(f"обрезка вывода: {e}") from e
                split_notes.append(_SPLIT_NOTE["out"].format(
                    n=len(j["lines"]), k=2))
                for s in sub:
                    next_work.append({"idx": j["idx"], "lines": s,
                                      "depth": j["depth"] + 1,
                                      "b64": _crop_image_to_lines(
                                          image_b64, s)})
            except _CtxOverflow as e:
                if (j["depth"] >= _MAX_CTX_SPLITS
                        or len(j["lines"]) <= _MIN_CTX_CHUNK_LINES):
                    raise _CtxOverflow(f"переполнение контекста: {e}") from e
                half = len(j["lines"]) // 2
                sub = [j["lines"][:half], j["lines"][half:]]
                if not sub[0] or not sub[1]:
                    raise _CtxOverflow(
                        f"переполнение контекста: {e}") from e
                split_notes.append(_SPLIT_NOTE["ctx"].format(
                    n=len(j["lines"]), k=2))
                for s in sub:
                    next_work.append({"idx": j["idx"], "lines": s,
                                      "depth": j["depth"] + 1,
                                      "b64": _crop_image_to_lines(
                                          image_b64, s)})
            except ValueError as e:
                # путь без конвертации в _chat/_generate_batch — тот же
                # контракт, что у _records_for_lines: ValueError с текстом
                # vLLM о переполнении промпта = _CtxOverflow для сплита;
                # прочие ValueError — наверх (как было в v6.2.1)
                if not _is_ctx_overflow(e):
                    raise
                if (j["depth"] >= _MAX_CTX_SPLITS
                        or len(j["lines"]) <= _MIN_CTX_CHUNK_LINES):
                    raise _CtxOverflow(f"переполнение контекста: {e}") from e
                half = len(j["lines"]) // 2
                sub = [j["lines"][:half], j["lines"][half:]]
                if not sub[0] or not sub[1]:
                    raise _CtxOverflow(
                        f"переполнение контекста: {e}") from e
                split_notes.append(_SPLIT_NOTE["ctx"].format(
                    n=len(j["lines"]), k=2))
                for s in sub:
                    next_work.append({"idx": j["idx"], "lines": s,
                                      "depth": j["depth"] + 1,
                                      "b64": _crop_image_to_lines(
                                          image_b64, s)})
        work = next_work
    # несколько кусков могли писать в один idx (последующие сплиты
    # заменяют результат родителя) — порядок results по parts сохранён
    return results, split_notes


def _split_chunks(lines: list, max_lines: int, overlap: int = 5) -> list[list]:
    """Разбить строки на 2 чанка по порядку чтения с перекрытием.

    Граница — у середины, но со сдвигом к ближайшему «прыжку» по y
    (стык полос таблицы — режем МЕЖДУ записями, не внутри). Возвращает
    список из 1 элемента (влезает целиком) или 2."""
    n = len(lines)
    if n <= max_lines:
        return [lines]

    def y_mid(ln):
        bb = ln.get("bbox_norm")
        if (isinstance(bb, (list, tuple)) and len(bb) == 4
                and all(isinstance(v, (int, float)) for v in bb)):
            return (float(bb[1]) + float(bb[3])) / 2
        return None

    mids = [y_mid(ln) for ln in lines]
    center = n // 2
    window = max(3, n // 10)
    best_cut, best_gap = center, -1.0
    for i in range(max(1, center - window), min(n - 1, center + window) + 1):
        a, b = mids[i - 1], mids[i]
        if a is not None and b is not None:
            gap = abs(b - a)
            if gap > best_gap:
                best_gap, best_cut = gap, i
    # N5 (Этап 3): клэмп — при малых n перекрытие не должно делать чанк «a»
    # равным всему списку (тогда чанк «b» пуст, а «a» превышает лимит,
    # ради которого резали). Оба чанка всегда непустые.
    a = lines[:min(best_cut + overlap, n - 1)]
    b = lines[best_cut:]
    return [a, b]


def _crop_image_to_lines(image_b64: str, lines: list) -> str:
    """Обрезать изображение до y-диапазона чанка (±5% высоты, не тоньше
    15%) и вернуть b64: каждая половина при prepare_image(1536) получает
    вдвое больше пикселей по вертикали."""
    ys = []
    for ln in lines:
        bb = ln.get("bbox_norm")
        if (isinstance(bb, (list, tuple)) and len(bb) == 4
                and all(isinstance(v, (int, float)) for v in bb)):
            ys += [float(bb[1]), float(bb[3])]
    img = Image.open(io.BytesIO(base64.b64decode(image_b64))).convert("RGB")
    W, H = img.size
    if not ys:
        return image_b64
    pad = max(2, int(0.05 * H))
    y1 = max(0, int(min(ys) * H) - pad)
    y2 = min(H, int(max(ys) * H) + pad)
    if y2 - y1 < 0.15 * H:
        return image_b64
    buf = io.BytesIO()
    img.crop((0, y1, W, y2)).save(buf, "JPEG", quality=95)
    return base64.b64encode(buf.getvalue()).decode()


def _build_request(doc_type: str, profile: dict, lines: list,
                   image_b64: str) -> tuple[list, dict]:
    """Промпт+схема+messages для куска (вынесено из _generate_records:
    нужно и одиночному пути, и батч-раунду K-BAT-1).

    v6.2.6 (K-OUT-004): при cfg vlm.out_style="refs" — компактный
    контракт (build_refs_prompt); ответ гидратируется обратно в полную
    форму в _structure_locked (hydrate_refs) — валидаторы и карточки
    не меняются."""
    if str(V.get("out_style", "full")) == "refs":
        prompt, schema = build_refs_prompt(doc_type, profile, lines)
    else:
        prompt, schema = build_prompt(doc_type, profile, lines)
    messages = [{
        "role": "user",
        "content": [
            {"type": "image_url",
             "image_url": {"url": "data:image/jpeg;base64,"
                                   + prepare_image(image_b64)}},
            {"type": "text", "text": prompt},
        ],
    }]
    return messages, schema


def _generate_records(doc_type: str, profile: dict, lines: list,
                      image_b64: str, pregen=None):
    """Один проход VLM: промпт → генерация → (data|None, sp_kind, notes).

    Умный повтор (5.2.0/5.3.1) сохранён: обрезка по лимиту + запас
    контекста → повтор с расширенным лимитом; затем повтор с требованием
    JSON без structured output.

    v6.2.1 (K-OUT-001, баг 4): повтор с расширенным лимитом берёт РЕАЛЬНЫЙ
    остаток контекста (headroom > 256 — на T4 с max_len=4096 прежнее
    условие headroom > tok_cap + 256 было невыполнимо никогда: промпт
    2000+ + кап 2048 ≥ 4096). Обрезка с потерей записей и BadJSON
    поднимают _OutputOverflow — _records_for_lines режет кусок пополам,
    а не сдаётся salvage'ем с потерянными записями.

    v6.2.2 (K-BAT-1): pregen = (messages, schema, text, sp_kind, finish,
    plen) — уже выполненная первая генерация (батч-раунд передал её
    сюда); без pregen генерирует сам — одиночный путь не изменился.
   Retry-логика (повтор/салваж) всегда выполняется здесь — в единственном
    месте.

    v6.2.2 (K-BAT-2): повтор при обрезке делается ТОЛЬКО если новый
    лимит длиннее УЖЕ СГЕНЕРИРОВАННОГО ответа. При finish="length"
    генерация упёрлась в min(max_tokens, max_len − plen): если
    headroom ≤ этой величины, повтор с temperature=0 выдаст ПРЕФИКС
    уже имеющегося ответа (короче или равный) — 50–90 с впустую на
    каждом обрезанном куске (боевые 0004-R: до 4 таких генераций
    подряд)."""
    if pregen is not None:
        messages, schema, text, sp_kind, finish, plen = pregen
    else:
        messages, schema = _build_request(doc_type, profile, lines,
                                          image_b64)
        text, sp_kind, finish, plen = _generate(messages, schema)
    cfg_tokens = int(V.get("max_tokens", 2048))
    tok_cap = _max_tokens_cap(cfg_tokens, STATE.max_len)
    data, salvaged = _parse_json_lenient(text)
    if data is not None and salvaged and not data.get("records"):
        data = None
    note = ""
    # v6.2.1 (K-OUT-001): повтор с расширенным лимитом при ОБРЕЗКЕ —
    # и когда JSON не спасался вовсе, и когда salvage потерял хвост.
    # Лимит повтора — РЕАЛЬНЫЙ остаток контекста (headroom > 256);
    # прежнее условие headroom > tok_cap + 256 на T4 (max_len=4096,
    # промпт 2000+ и кап 2048) не выполнялось НИКОГДА — мёртвый код.
    #
    # v6.2.2 (K-BAT-2): + guard полезности. При finish="length"
    # сгенерировано ровно gen_len = min(кап, max_len − plen) токенов:
    # если headroom ≤ gen_len, повтор с temperature=0 вернёт ПРЕФИКС
    # уже имеющегося ответа — впустую (боевые 0004-R: до 4 генераций
    # подряд, из них 2 — такие бесполезные повторы).
    if finish == "length" and plen:
        headroom = int(STATE.max_len or 0) - int(plen or 0) - 64
        gen_len = int(tok_cap or 0)
        if STATE.max_len:
            gen_len = min(gen_len,
                          max(0, int(STATE.max_len) - int(plen or 0)))
        # ── v6.3.0 (K-RET-001/002/003) — расширенный повтор только при
        # ВСЕХ условиях: full-стиль (в refs обрезка = патология декодера,
        # правильный путь — сплит в _records_for_lines), ПУСТАЯ очередь
        # диспетчера (повтор 17-R на 263,1 с держал _ENGINE_LOCK, пока
        # следующая пара стояла в очереди: [18-L+17-R] 99,2 с, соло
        # [18-R] 193,1 с, стена страницы 385 с) и КАП лимита
        # min(headroom, max_tokens+1024) вместо полного остатка контекста
        # (5300 ток ≈ 263 с на T4 при 19 ток/с).
        refs_now = str(V.get("out_style", "full")) == "refs"
        queue_busy = _JOB_Q.qsize() > 0
        retry_cap = int(tok_cap or 0) + 1024
        # v6.3.2 (Q-3): refs-обрезка — НЕ патология декодера. Полный
        # прогон 2026-11-17: 16 страниц с gen_len=2048 (плотные —
        # записи × люди × source_lines), каждая ушла в сплит-путь:
        # 92–136 с движка вместо 12–20 с у обычных страниц. Расширенный
        # повтор теперь разрешён и в refs; guard живой очереди
        # сохранён (повтор держит _ENGINE_LOCK — не мешаем соседям).
        #
        # ── v6.3.3 (FIX-A1/A2/A3/A4) — инцидент 2026-11-20 (Ефановка
        # 1871, страницы 7-R/7-L: 753/921 с): расширенный повтор при
        # ЗАЦИКЛИВАНИИ декодера (t=0, модель гоняет одни и те же
        # записи до лимита) — та же детерминированная ошибка за 233 с.
        # Теперь: (1) цикл детектируется (_looks_looped); (2) расширенных
        # повторов — не больше vlm.extended_retry_per_page на СТРАНИЦУ
        # (было: каждый чанк/половина сплита делал свой повтор — 7-L
        # набрал 4×retry_extended); (3) повтор при цикле идёт с
        # vlm.loop_temperature (случайность рвёт цикл) и антицикловой
        # инструкцией; (4) дедлайн страницы (vlm.page_deadline_s)
        # останавливает каскад с сохранением salvage.
        looped = _looks_looped(text)
        used = int(getattr(_PG_TLS, "extended_used", 0) or 0)
        budget = max(0, int(V.get("extended_retry_per_page", 1)))
        dl_left = _page_deadline_left()
        if looped:
            _TEL.log("loop_detected",
                     page_id=getattr(_PG_TLS, "page_id", "") or "",
                     gen_len=gen_len, finish=str(finish or ""))
        if queue_busy:
            _TEL.log("retry_skipped",
                     page_id=getattr(_PG_TLS, "page_id", "") or "",
                     refs=refs_now, queue_busy=queue_busy,
                     headroom=headroom, gen_len=gen_len, looped=looped)
        elif dl_left is not None and dl_left <= 0:
            _TEL.log("page_deadline_hit", stage="retry",
                     page_id=getattr(_PG_TLS, "page_id", "") or "",
                     salvage_records=len((data or {}).get("records") or []))
            raise _PageDeadline(
                "бюджет страницы исчерпан до расширенного повтора",
                salvage=(data if (data or {}).get("records") else None))
        elif used >= budget:
            _TEL.log("retry_skipped",
                     page_id=getattr(_PG_TLS, "page_id", "") or "",
                     refs=refs_now, queue_busy=False,
                     headroom=headroom, gen_len=gen_len, looped=looped,
                     reason="budget", used=used, budget=budget)
        elif headroom > 256 and headroom > gen_len and retry_cap > gen_len:
            _PG_TLS.extended_used = used + 1
            retry_temp = (float(V.get("loop_temperature", 0.2))
                          if looped else None)
            if looped:
                # антицикловая инструкция + температура: при t=0 повтор
                # даст тот же цикл (инцидент 7-L: 4 повтора подряд)
                messages[0]["content"][1]["text"] = (
                    messages[0]["content"][1]["text"] +
                    "\n\nВНИМАНИЕ: в предыдущем ответе записи ПОВТОРЯЛИСЬ. "
                    "Каждая запись — РОВНО ОДИН раз. Не дублируй записи.")
            _TEL.log("retry_extended",
                     page_id=getattr(_PG_TLS, "page_id", "") or "",
                     limit=min(headroom, retry_cap), headroom=headroom,
                     gen_len=gen_len, looped=looped,
                     temperature=(retry_temp if retry_temp is not None
                                  else float(V.get("temperature", 0.0))))
            # temperature передаётся ТОЛЬКО при антицикловом повторе —
            # фейки тестов с сигнатурой (messages, schema, max_tokens)
            # остаются валидны (конвенция модуля)
            if retry_temp is None:
                text, sp_kind, finish, plen = _generate(
                    messages, schema, max_tokens=min(headroom, retry_cap))
            else:
                text, sp_kind, finish, plen = _generate(
                    messages, schema, max_tokens=min(headroom, retry_cap),
                    temperature=retry_temp)
            d2, sal2 = _parse_json_lenient(text)
            if d2 is not None and sal2 and not d2.get("records"):
                d2 = None
            if d2 is not None:
                n_old = len((data or {}).get("records") or [])
                n_new = len(d2.get("records") or [])
                # v6.3.3 (FIX-A3): при ЦИКЛЕ старый salvage — мусор
                # (N копий одной записи), сравнение «n_new ≥ n_old»
                # оставляло бы его победителем чистого ответа повтора;
                # парсированный ответ антициклового повтора всегда прав
                if data is None or n_new >= n_old or looped:
                    data, salvaged = d2, sal2
                    note = ("ответ обрезан лимитом токенов — повтор с "
                            "расширенным лимитом"
                            + (" (антицикловый, t="
                               + str(retry_temp) + ")" if looped else ""))
    if data is None:
        # v6.3.3 (FIX-A4): дедлайн действует и на повтор-JSON
        dl_left = _page_deadline_left()
        if dl_left is not None and dl_left <= 0:
            _TEL.log("page_deadline_hit", stage="json_retry",
                     page_id=getattr(_PG_TLS, "page_id", "") or "",
                     salvage_records=0)
            raise _PageDeadline("бюджет страницы исчерпан до повтора JSON",
                                salvage=None)
        # v6.3.3 (FIX-A3): повтор-JSON при цикле — тоже с температурой
        looped2 = _looks_looped(text)
        messages[0]["content"][1]["text"] = (
            messages[0]["content"][1]["text"] +
            "\n\nПРЕДЫДУЩИЙ ОТВЕТ БЫЛ НЕПРАВИЛЬНЫМ" +
            (". Записи ПОВТОРЯЛИСЬ — каждая запись РОВНО ОДИН раз"
             if looped2 else "") +
            ". Верни ТОЛЬКО один валидный JSON-объект, без текста вокруг.")
        if looped2:
            text, sp_kind, finish, plen = _generate(
                messages, None,
                temperature=float(V.get("loop_temperature", 0.2)))
        else:
            text, sp_kind, finish, plen = _generate(messages, None)
        data, salvaged = _parse_json_lenient(text)
        if data is None:
            raise _OutputOverflow(
                "JSON не парсится и не чинится salvage")
        note = "потребовался повторный запрос JSON"
    if salvaged and finish == "length":
        # v6.2.1 (K-OUT-001): ответ реально обрезан — записи в хвосте
        # потеряны. На куске, который можно порезать, спасённые записи
        # НЕ финал: режем пополам и берём больше. Salvage поедет с
        # исключением как страховка маленького куска.
        # v6.3.3 (FIX-A3): salvage ЦИКЛИВШЕГОСЯ ответа — мусор (N копий
        # одной записи): не спасаем его, кусок честно режется/падает
        raise _OutputOverflow(
            "ответ VLM обрезан лимитом токенов (salvage)",
            salvage=(None if _looks_looped(text) else data))
    if salvaged:
        note = (note + "; " if note else "") + \
            "ответ VLM не был чистым JSON — сохранены целые записи (salvage)"
    return data, sp_kind, note


# v6.2.6 (K-VAL-003): год книги из названия («Kazan. Birth Records 1908
# (1908)» → 1908). Берём ПОСЛЕДНИЙ 4-значный год в скобках, иначе первый.
_BOOK_YEAR_RE = re.compile(r"(1[5-9]\d{2}|20[0-4]\d)")


def _book_year(book: str) -> int | None:
    """Год книги из её названия; None — если не найден."""
    years = _BOOK_YEAR_RE.findall(str(book or ""))
    try:
        return int(years[-1]) if years else None
    except (ValueError, IndexError):                   # pragma: no cover
        return None


def _max_line_n(lines: list) -> int:
    """Максимальный НОМЕР строки (поле n) — у чанков нумерация сквозная
    (страница 80 строк → второй чанк до №80), поэтому validate_records и
    hydrate_refs должны проверять диапазон по максимальному n, а не по
    len(chunk). Полного списка без n не бывает (reader нумерует всегда)."""
    best = 0
    for i, ln in enumerate(lines or []):
        if isinstance(ln, dict):
            n = ln.get("n")
            if isinstance(n, (int, float)) and not isinstance(n, bool):
                best = max(best, int(n))
            else:
                best = max(best, i + 1)
        else:
            best = max(best, i + 1)
    return best or len(lines or [])


def _structure_locked(body: StructureIn, t0: float) -> dict:
    try:
        lines = body.lines or []
        # v6.1 (P2-5, аудит B7): плотные страницы (> vlm.chunk_lines
        # строк, дефолт 65) — ДВА чанка по порядку чтения с перекрытием
        # 5 строк: каждая половина получает вдвое больше вертикальных
        # пикселей при 1536, записи у границы не теряются (дедуп по
        # source_lines), лимит токенов перестаёт резать JSON.
        # v6.2.0 (K-CTX-001): каждый запрос идёт через _records_for_lines —
        # при переполнении контекста кусок режется дальше рекурсивно.
        chunk_thr = int(V.get("chunk_lines", 65))
        chunks = _split_chunks(lines, chunk_thr)
        # v6.2.5 (K-BAT-3): прегенерации батча диспетчера (если первую
        # генерацию этой страницы выполнили вместе с соседней) — по
        # одной на чанк; потребляются один раз и только на верхнем
        # вызове _records_for_lines
        pgs = getattr(_PG_TLS, "pregens", None)
        _PG_TLS.pregens = None
        records: list[dict] = []
        notes: list[str] = []
        sp_kind = None
        # v6.2.6 (K-VAL-003): год книги из её названия («…1908 (1908)»)
        # — для проверки «год в дате вне года книги» (в прогоне v6.2.5:
        # 1895/1897/1915/1846 при книге 1908 — 6 из 10 страниц)
        book_year = _book_year(body.book)
        # v6.2.6 (K-OUT-004): при refs-контракте ответ модели гидратируется
        # в полную форму ДО валидаторов (возрасты/родства в refs нет —
        # это осознанная жертва скорости, см. structurer_logic.K-OUT-004)
        refs_mode = str(V.get("out_style", "full")) == "refs"
        if len(chunks) == 1:
            data, sp_kind, note = _records_for_lines(
                body.doc_type, body.profile, lines, body.image_b64,
                pregen=(pgs[0] if pgs else None))
            if note:
                notes.append(note)
            if refs_mode and isinstance(data, dict):
                data = hydrate_refs(data, _max_line_n(lines))
            recs, vnotes = validate_records(data, _max_line_n(lines),
                                            book_year=book_year)
            records, notes = recs, notes + vnotes
        else:
            seen_keys: set[tuple] = set()
            for ci, ch in enumerate(chunks, 1):
                sub_b64 = _crop_image_to_lines(body.image_b64, ch)
                data, kind, note = _records_for_lines(
                    body.doc_type, body.profile, ch, sub_b64,
                    pregen=(pgs[ci - 1] if pgs and ci - 1 < len(pgs)
                            else None))
                sp_kind = sp_kind or kind
                if note:
                    notes.append(f"чанк {ci}/{len(chunks)}: {note}")
                if refs_mode and isinstance(data, dict):
                    data = hydrate_refs(data, _max_line_n(lines))
                recs, vnotes = validate_records(data, _max_line_n(lines),
                                                book_year=book_year)
                notes.extend(vnotes)
                for r in recs:
                    key = tuple(r.get("source_lines") or [])
                    if key and key in seen_keys:
                        continue          # запись из зоны перекрытия
                    if key:
                        seen_keys.add(key)
                    records.append(r)
            # v6.1.1 (BUG-01, аудит 2026-11-14): validate_records нумерует
            # записи ЛОКАЛЬНО для каждого чанка (n = 1..k) — после слияния
            # двух чанков номера дублировались ([1, 2, 3, 2]) и вставка в
            # SQLite падала: UNIQUE constraint failed (records.book_id,
            # page_id, rec_n) — плотная страница (> 65 строк) оставалась
            # без записей. Перенумеровываем итоговый список 1..N.
            for idx, rec in enumerate(records, 1):
                rec["n"] = idx
            notes.insert(0, f"страница разбита на {len(chunks)} части "
                            f"({len(lines)} строк) — плотная")
        return {
            "ok": True, "records": records, "vlm_notes": notes,
            "meta": {"model": STATE.model,
                     "elapsed_s": round(time.time() - t0, 1),
                     "sampling": sp_kind, "n_records": len(records)},
        }
    except _PageDeadline as e:
        # v6.3.3 (FIX-A4): бюджет страницы исчерпан — каскад остановлен.
        # Спасённые записи (куски, успевшие до дедлайна) — валидный
        # частичный результат: лучше дать пользователю 1-2 записи со
        # честной заметкой, чем фолбэк-карточку «недоступен» на 900-й
        # секунде (инцидент 7-L: 0 записей после 921 с работы GPU).
        salv = (e.salvage or {}).get("records") or []
        # локальная переменная records может быть не определена, если
        # дедлайн сработал в первом же чанке — берём через locals()
        got = list(locals().get("records") or []) + list(salv)
        if got:
            for idx, rec in enumerate(got, 1):
                rec["n"] = idx
            LOG.warning("бюджет страницы исчерпан (%.0f с) — сохранено "
                        "записей: %d", time.time() - t0, len(got))
            return {
                "ok": True, "records": got,
                "vlm_notes": [f"страница превысила бюджет "
                              f"({int(float(V.get('page_deadline_s', 780)))} с)"
                              " — сохранены записи, успевшие до дедлайна; "
                              "переиндексируй страницу позже (force)"],
                "meta": {"model": STATE.model,
                         "elapsed_s": round(time.time() - t0, 1),
                         "sampling": None, "n_records": len(got)},
            }
        LOG.warning("бюджет страницы исчерпан (%.0f с), записей нет",
                    time.time() - t0)
        return {"ok": False, "error": f"_PageDeadline: {e}",
                "records": [],
                "vlm_notes": ["VLM не уложился в бюджет страницы — "
                              "попробуй индексировать эту страницу "
                              "отдельно позже (режим force)"]}
    except _CtxOverflow as e:
        # v6.2.0 (K-CTX-001): страница не влезла в контекст даже после
        # рекурсивной нарезки — честный ok=False с причиной (не пустое
        # «structure failed»); HTR-часть страницы остаётся живой
        LOG.warning("переполнение контекста, страница без записей: %s", e)
        return {"ok": False, "error": f"{type(e).__name__}: {e}",
                "records": [],
                "vlm_notes": ["VLM недоступен: переполнение контекста "
                              "даже после разбиения страницы"]}
    except Exception as e:                              # pragma: no cover
        LOG.exception("structure failed")
        return {"ok": False, "error": f"{type(e).__name__}: {e}",
                "records": [], "vlm_notes": []}


# ─────────────────────────────── smoke ────────────────────────────────────

def smoke() -> None:
    """Этап 0: init_engine + 10 текстовых запросов + 1 с картинкой."""
    import torch
    out = {"component": "vlm (GPU 0)", "ok": False}
    t0 = time.time()
    if not CFG:
        init_env()
    if not init_engine():
        out.update(error="все конфигурации не взлетели",
                   attempts=STATE.attempts,
                   verdict="vlm отключён — конвейер работает в режиме htr")
        p = Path(os.environ.get("SMOKE_OUT", "/kaggle/working")) / "smoke_vlm.json"
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps(out, ensure_ascii=False, indent=1),
                     encoding="utf-8")
        print(json.dumps(out, ensure_ascii=False, indent=1))
        return
    load_s = time.time() - t0
    sp, _ = _sampling(max_tokens=64)
    t1 = time.time()
    n_tok = 0
    for i in range(10):
        outs = _chat([{"role": "user",
                       "content": [{"type": "text", "text": f"Слово {i}"}]}],
                      sp)
        n_tok += len(outs.outputs[0].token_ids)
    gen_s = time.time() - t1
    img = Image.new("RGB", (640, 300), (250, 248, 244))
    from PIL import ImageDraw
    d = ImageDraw.Draw(img)
    d.rectangle([30, 40, 600, 70], fill=(20, 20, 20))
    d.rectangle([30, 140, 500, 170], fill=(20, 20, 20))
    buf = io.BytesIO(); img.save(buf, "JPEG", quality=85)
    b64 = base64.b64encode(buf.getvalue()).decode()
    t2 = time.time()
    try:
        # 5.2.0: _generate возвращает 4-кортеж (text, sp_kind, finish,
        # prompt_len) — прежняя распаковка в 2 переменные роняла smoke
        # с ValueError и маскировала результат картиночной пробы
        text, _sp_kind, _finish, _plen = _generate(
            [{"role": "user", "content": [
                {"type": "image_url",
                 "image_url": {"url": "data:image/jpeg;base64," + b64}},
                {"type": "text", "text": "Что на картинке? Ответь одним словом."}]}],
            None)
        img_ok = bool(text and text.strip())
    except Exception as e:                              # pragma: no cover
        img_ok = False
        LOG.warning("картиночный запрос упал: %s", e)
    out.update({
        "ok": True, "load_s": round(load_s, 1),
        "model": STATE.model, "quant": STATE.quant,
        "max_len": STATE.max_len, "attn": STATE.attn_backend,
        "gpu_cap": _gpu_cap(),
        "text_10req_s": round(gen_s, 1),
        "tok_per_s": round(n_tok / max(0.001, gen_s), 1),
        "image_req_ok": img_ok,
        "image_req_s": round(time.time() - t2, 1),
        "vram_gb": _vram_used_gb(),
        "verdict": f"{STATE.model} на одной T4 — работает "
                   f"(attn={STATE.attn_backend}, len={STATE.max_len})",
    })
    p = Path(os.environ.get("SMOKE_OUT", "/kaggle/working")) / "smoke_vlm.json"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(out, ensure_ascii=False, indent=1),
                 encoding="utf-8")
    print(json.dumps(out, ensure_ascii=False, indent=1))


# ─────────────────────────────── startup ──────────────────────────────────

@app.on_event("startup")
def _startup():
    import threading

    def _load():
        # K-BUG-4 (аудит 2026-11-07): любое исключение (включая ImportError
        # vllm/torch на этапе init_engine) раньше убивало поток молча —
        # STATE.ready навсегда False, runner ждал 1800 с в пустую.
        try:
            if not CFG:
                init_env()
            if os.environ.get("VLM_DISABLE") == "1":
                STATE.ready = True
                STATE.error = "отключён по конфигу (smoke не прошёл)"
                LOG.warning("структурировщик отключён — конвейер в режиме htr")
                return
            if init_engine():
                LOG.info("структурировщик готов: %s", STATE.model)
            else:
                STATE.ready = True
                STATE.error = "ни одна конфигурация не взлетела"
                LOG.error("VLM не поднялся — конвейер деградирует до htr")
        except Exception as e:
            STATE.ready = True
            STATE.error = f"{type(e).__name__}: {str(e)[:300]}"
            LOG.error("VLM startup упал: %s", STATE.error)

    threading.Thread(target=_load, daemon=True).start()


if __name__ == "__main__":
    if "--smoke" in sys.argv:
        smoke()
    else:
        import uvicorn
        port = int(os.environ.get("VLM_PORT", "9001"))
        uvicorn.run(app, host="127.0.0.1", port=port, log_level="warning")