# -*- coding: utf-8 -*-
"""Reader v6 (GPU 1): ПРОДАКШН-рецепт K1.1 — kansa-large основной + селективный TrOCR-кросс.

Утверждённый рецепт (реестр v1.2, K1.1 6 GOAL из 6; проверено живым
чтением в slim v3.1 — метрика 15/20 single, 16/20 окна, CER@90 0,0%
воспроизводится с нуля в чистой сессии):

  • подача A1: детекция на enc(2600) (LANCZOS + JPEG q88 roundtrip);
  • кропы A2/R2: строки кропаются из ОРИГИНАЛА, bbox масштабируются
    из det-координат через sx=orig_W/det_W, sy=orig_H/det_H
    (урок фикса №17: bbox принадлежат тому изображению, по которому
    они получены; здесь — det-масштаб);
  • детекция Б1: surya(2600) ∪ rfdetr preview@1152 (изолированный
    subprocess на transformers 5.x, Е2) — union, НЕ замена: surya-боксы
    как есть, rfdetr добавляет только новое (IoU>=0.30 / поглощение>=0.70
    / гиганты 3.2×med_h или 12% страницы);
  • фильтр h >= 18 px при входе 2600 и w >= 8 (эквивалент 12.5 при 1800);
  • чтение В1/В3: kansa-large — ОСНОВНОЙ текст карточки (greedy,
    max_new_tokens=96; beam НЕ нужен — Г-2: beam==greedy, а на 4.57.6
    у kansa ломается); surya-rec как читатель выпал (SURYA ОСТАЁТСЯ
    ДЕТЕКТОРОМ);
  • фильтр карандашных пометок Б3 (слэш-даты/низкоconf-мусор, чистые
    числа шапок не трогать) — по kansa text+conf;
  • латинский фильтр Г-6: есть буквы, нет кириллицы → дроп штампа
    микрофильма («No», «X», «XI»…); чистые числа не трогаем;
  • канонизация повторов Г-1 С ФИКСОМ K1.1: эталон кластера = самое
    длинное вхождение (тай-брейк conf), замена только при conf<0,75 —
    замен 385→19, состав фраз сохранён (K1.1 §7.2);
  • селективный TrOCR-кросс В2: ТОЛЬКО строки conf_k<0,6 (медиана
    2/страницу, +0,8–1,1 с/стр; полный кросс не добавлял ни одной фразы
    при 61% времени — K1);
  • флаги: conf_k<0,6; расхождение читателей >0,30 при надёжном втором
    мнении (conf_b>=0,85 + анти-церковнославянский гейт); пустое чтение;
    смаз (laplacian<60);
  • Г-4: дамп всех чтений с уверенностями (text_k_raw/conf_k/text_b/
    conf_b) — в карточке, для очереди проверки и обучающих пар K2.

Откат: cfg.reader.engine = "surya" → боевой reader_surya v5.3.2
(ничего не удалялось); engine="crnn" → legacy v3.

Инфраструктурные грабли, учтённые здесь (не наступать повторно):
  1) kansa перезалита на HF с transformers 5.1 («TokenizersBackend»):
     AutoTokenizer 4.57 имя не резолвит → класс токенизатора берётся по
     model_type из config.json (RoBERTa → RobertaTokenizerFast) —
     инцидент №11, проверено на 4.57.6;
  2) Persistence Kaggle калечит HF-кэш между сессиями (пустые файлы,
     битые JSON/симлинки) → валидация кэша каждой модели + wipe +
     перекачка (инциденты №5–№6, 30 тестов);
  3) rfdetr-воркер: PYTHONPATH сервиса (pylibs) обязан ВЫЧИЩАТЬСЯ —
     иначе transformers 4.57.6 из pylibs затенит 5.22.2 в rfdetr_env
     (в K1 ядро жило без PYTHONPATH; в v6 сервисы получают его от
     runner.build_env — v6-адаптация Е2);
  4) Surya == 0.13.1 строго (0.14+ теряет langs → латиница, CER 103,6%);
     патчи совместимости с transformers 4.57.6 — классовые атрибуты;
  5) координаты bbox в выдаче — det-масштаба, bbox_norm = bbox/[W,H]
     det-изображения (контракт карточек; UI подсветки — по bbox_norm).

Запуск:
    CUDA_VISIBLE_DEVICES=1 READER_PORT=9002 \
        python -m fsbooks_kaggle.services.reader_kansa
"""
from __future__ import annotations

import base64
import io
import json
import logging
import math
import os
import re
import shutil
import statistics
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any

from fastapi import FastAPI
from PIL import Image
from pydantic import BaseModel

LOG = logging.getLogger("reader6")
logging.basicConfig(level=logging.INFO,
                    format="%(asctime)s %(levelname)s reader6: %(message)s")

# v6.3.0 (K-TEL-002): тихая телеметрия чтения (no-op без каталога)
from .telemetry import get_writer as _tel_writer  # noqa: E402

_TEL = _tel_writer("reader_telemetry")

KANSA_MODEL = "Kansallisarkisto/cyrillic-large-handwritten"
TROCR_DEFAULT = "cyrillic-trocr/trocr-handwritten-cyrillic"
READER_MAIN = KANSA_MODEL

# ── rfdetr (Б1/Е2): изолированный воркер, живёт рядом с модулем ──
# v6.1.2 (K-DISK): тяжёлая обвязка воркера — в RUNTIME-корне
# (/kaggle/tmp, env FSBOOKS_RUNTIME; без env — work-каталог, как в
# v6.1.1) — квота /kaggle/working больше не тратится.
from fsbooks_kaggle.config import runtime_dir as _runtime_dir
from fsbooks_kaggle.deploy.models_local import (
    assets_summary as _assets_summary,
    local_rfdetr_pth as _local_rfdetr_pth,
    local_surya_det as _local_surya_det,
    resolve_model as _resolve_model,
)

RFDETR_WORKER = Path(__file__).resolve().parent / "rfdetr_worker.py"
RFDETR_USERBASE = _runtime_dir() / "rfdetr_env"
RFDETR_HF_CACHE = _runtime_dir() / "hf_cache_rfdetr"
RFDETR_TMP = _runtime_dir() / "rfdetr_tmp"
RFDETR_MAX_SIZE = 1152     # демо-тюнинг Kansallisarkisto, лучший баланс
RFDETR_THRESHOLD = 0.25


# ───────────────────────── нормализация (для канонизации) ─────────────────────────

ARCHAIC = str.maketrans({"ѣ": "е", "і": "и", "ѳ": "ф", "ѵ": "и",
                         "ѡ": "о", "Ѣ": "е", "І": "и", "Ѳ": "ф",
                         "Ѵ": "и", "Ѻ": "о"})


def norm_txt(s: str) -> str:
    """Нормализация как в метриках K1 (проверяется тестом)."""
    s = (s or "").lower().translate(ARCHAIC)
    s = re.sub(r"[-—–]", " ", s)
    s = re.sub(r"[ъь]", "", s)
    s = re.sub(r"[^а-я0-9 ]+", " ", s)
    return re.sub(r"\s+", " ", s).strip()


# ─────────────────────────────── state ───────────────────────────────

class _State:
    ready: bool = False
    error: str = ""
    engine: str = "kansa-large (prod K1.1)"
    cross_model: str = ""
    rfdetr: str = ""            # "ok" | "degraded: причина" | ""
    t_load_s: float = 0.0
    vram_gb: float = 0.0
    det_s: float = 0.0
    kansa_s: float = 0.0
    cross_s: float = 0.0


STATE = _State()
DEV: str = "cpu"
CFG: dict = {}


def init_env() -> dict:
    """CFG/DEV из env (READER_CFG — cfg.json целиком, контракт v3/v4/v5)."""
    global CFG, DEV
    CFG = json.loads(os.environ.get("READER_CFG", "{}"))
    device_pref = CFG.get("reader", {}).get("device", "cuda")
    try:
        import torch  # lazy
        DEV = ("cuda" if device_pref == "cuda" and torch.cuda.is_available()
               else "cpu")
    except Exception:
        DEV = "cpu"
    return CFG


def _vram() -> float:
    if DEV == "cuda":
        try:
            import torch
            return round(torch.cuda.max_memory_allocated() / 1e9, 2)
        except Exception:
            return 0.0
    return 0.0


# ─────────────────── surya 0.13.1 × transformers 4.57.6 ───────────────────

def surya_compat_patches(notes: list[str] | None = None) -> bool:
    """Патчи совместимости surya 0.13.1 × transformers 4.57.6 (стенд v3.10;
    дословно из боевого reader_surya.py — на веса не влияют)."""
    try:
        from surya.recognition.model.config import SuryaOCRConfig
        SuryaOCRConfig.has_no_defaults_at_init = True

        from transformers import PretrainedConfig

        def _get_text_config(self, *args, **kwargs):
            dec = self.decoder
            if isinstance(dec, dict):
                dec = PretrainedConfig(**dec)
            return dec

        SuryaOCRConfig.get_text_config = _get_text_config
        if notes is not None:
            notes.append("патчи 0.13.1×4.57.6 применены")
        return True
    except ImportError:
        return False  # 0.14+: конфиг в другом модуле — патчи не нужны
    except Exception as e:  # noqa: BLE001
        if notes is not None:
            notes.append(f"патч конфига не удался: {type(e).__name__}")
        return False


def poly_to_bbox(poly: Any) -> list[float] | None:
    """Полигон/flat-список/bbox → [x1, y1, x2, y2]."""
    try:
        if not poly:
            return None
        pts = list(poly)
        if not pts:
            return None
        if all(isinstance(x, (int, float)) for x in pts):
            if len(pts) < 4 or len(pts) % 2 != 0:
                return None
            xs = [float(pts[i]) for i in range(0, len(pts), 2)]
            ys = [float(pts[i]) for i in range(1, len(pts), 2)]
        else:
            xs = [float(p[0]) for p in pts]
            ys = [float(p[1]) for p in pts]
        return [min(xs), min(ys), max(xs), max(ys)]
    except Exception:
        return None


class SuryaDetector:
    """Surya 0.13.1 — ТОЛЬКО детекция строк (recognition выпал по В3;
    боевой вызов det([img]) с дефолтами, как в R0/R2/K1)."""

    def __init__(self):
        notes: list[str] = []
        self.patched = surya_compat_patches(notes)
        for n in notes:
            LOG.info("surya: %s", n)
        from surya.detection import DetectionPredictor
        # v6.1.2 (K-DISK): чекпоинт из датасета fsbooks-assets, если
        # приаттачен (локальный каталог вместо s3://-скачки в ~/.cache);
        # без датасета — None → дефолтный s3://text_detection/2025_02_28
        ckpt = _local_surya_det()
        if ckpt is not None:
            LOG.info("surya-det: чекпоинт из датасета: %s", ckpt)
        self.det = DetectionPredictor(checkpoint=str(ckpt)
                                      if ckpt is not None else None)

    def detect(self, det_img: Image.Image):
        t0 = time.perf_counter()
        det_pred = self.det([det_img])
        t_det = time.perf_counter() - t0
        polys = [p.polygon for p in det_pred[0].bboxes]
        boxes = [poly_to_bbox(p) for p in polys]
        polys = [p for p, b in zip(polys, boxes) if b is not None]
        boxes = [b for b in boxes if b is not None]
        return polys, boxes, t_det


# ─────────────────── уверенности чтения (механизм боя v5) ───────────────────

def _clamp01_exp(x: float) -> float:
    return round(min(1.0, max(0.0, 2.718 ** x)), 4)


def mean_token_conf(tok_row: list, lp_row: list, eos, pad) -> float | None:
    """Уверенность последовательности по логверам её токенов (без спец-тов)."""
    dead = set()
    for special in (eos, pad):
        if special is None:
            continue
        if isinstance(special, (list, tuple, set)):
            dead.update(int(s) for s in special)
        else:
            dead.add(int(special))
    tot, cnt = 0.0, 0
    for tok, lp in zip(tok_row, lp_row):
        if int(tok) in dead:
            continue
        tot += float(lp)
        cnt += 1
    return _clamp01_exp(tot / cnt) if cnt > 0 else None


def disagreement(a: str, b: str) -> float:
    try:
        from rapidfuzz.distance import Levenshtein as _Lev
        return float(_Lev.normalized_distance(a or "", b or ""))
    except Exception:
        import difflib
        if not a and not b:
            return 0.0
        return 1.0 - difflib.SequenceMatcher(
            None, a or "", b or "").ratio()


def disagreement_norm(a: str, b: str, min_len: int = 4) -> float | None:
    """P2-1 (аудит B4, v6.1): расхождение читателей по НОРМАЛИЗОВАННЫМ
    копиям (ѣ→е, і→и, ъ→∅, ѳ→ф, регистр) — дореформенная орфография
    больше не флагует согласные чтения ('лет'/'лѣтъ' 0.50→0.00;
    'сын Яков'/'сынъ Іаковъ' 0.36→0.13). Guard len>=4 (находка I.5:
    rapidfuzz-асимметрия на коротких строках) — пары короче: None,
    флаг расхождения не ставится (lowconf-флаг остаётся).

    Гейт (а) на дампах K1: в прод-условиях (селективный кросс) не
    добавляет ни одного нового флага; снятые — только короткие пары,
    уже флагнутые по conf_k<0.60 (test_v6_acceptance)."""
    na, nb = norm_txt(a or ""), norm_txt(b or "")
    if min(len(na), len(nb)) < min_len:
        return None
    return disagreement(na, nb)


# 5.2.0: комбинирующие диакритики и архаичные ЦС-буквы — маркеры
# галлюцинаций TrOCR-cyr; ѣ/і/ъ — легитимная дореформенная орфография.
_CS_MARKS = re.compile("[\u0483-\u0489\u0300-\u036F]")
_CS_ARCHAIC = re.compile("[ѡѵѧѫѩѿꙋⷬ-ⷿ]")


def cross_looks_hallucinated(text_b: str) -> bool:
    if not text_b:
        return False
    marks = len(_CS_MARKS.findall(text_b)) \
        + len(_CS_ARCHAIC.findall(text_b))
    if marks >= 2:
        return True
    n = max(1, len(text_b))
    return marks / n > 0.08


# ─────────────── самовосстановление HF-кэша (Е1, инциденты №5–№6) ───────────────

def hf_model_cache_dir(model_id: str) -> str:
    base = os.environ.get("HF_HUB_CACHE") or os.path.join(
        os.environ.get("HF_HOME", os.path.expanduser("~/.cache/huggingface")),
        "hub")
    return os.path.join(base, "models--" + model_id.replace("/", "--"))


def validate_hf_cache(model_id: str) -> list[str]:
    problems: list[str] = []
    root = hf_model_cache_dir(model_id)
    if not os.path.isdir(root):
        return problems
    snap_root = os.path.join(root, "snapshots")
    if not os.path.isdir(snap_root):
        return [f"нет snapshots: {snap_root}"]
    snaps = [os.path.join(snap_root, d)
             for d in sorted(os.listdir(snap_root))]
    if not snaps:
        return [f"снапшоты пусты: {snap_root}"]
    for snap in snaps:
        for dirpath, _dirs, files in os.walk(snap):
            for fn in sorted(files):
                p = os.path.join(dirpath, fn)
                if os.path.islink(p) and not os.path.exists(p):
                    problems.append(f"битая ссылка: {fn}")
                    continue
                try:
                    size = os.path.getsize(p)
                except OSError:
                    problems.append(f"не читается: {fn}")
                    continue
                if size == 0:
                    problems.append(f"пустой файл (0 байт): {fn}")
                elif fn.endswith(".json"):
                    try:
                        with open(p, "r", encoding="utf-8") as f:
                            json.load(f)
                    except Exception as e:  # noqa: BLE001
                        problems.append(
                            f"битый JSON: {fn} ({type(e).__name__})")
    return problems


def ensure_hf_model(model_id: str) -> None:
    problems = validate_hf_cache(model_id)
    if not problems:
        return
    LOG.warning("кэш HF повреждён (%s): %s", model_id, problems[:4])
    shutil.rmtree(hf_model_cache_dir(model_id), ignore_errors=True)
    LOG.info("каталог удалён, %s скачается заново", model_id)


_CORRUPT_HINTS = ("not a valid json", "safetensor", "deserializ",
                  "unexpected end", "corrupt", "checksum")


def _retry_or_raise(loader, model_id: str, what: str, e: Exception):
    root = hf_model_cache_dir(model_id)
    if not os.path.isdir(root):
        raise e  # кэша нет вовсе — это не повреждение
    LOG.warning("%s: %s: %s — чищу кэш и перекачиваю", what,
                type(e).__name__, e)
    shutil.rmtree(root, ignore_errors=True)
    try:
        return loader(model_id)
    except Exception as e2:  # noqa: BLE001
        raise RuntimeError(
            f"{what}: после чистки кэша всё ещё падает — проверь "
            f"Internet=ON и место на диске. Исходная ошибка: {e2!r}") from e2


def _load_with_cache_retry(loader, model_id: str, what: str):
    try:
        return loader(model_id)
    except (OSError, ValueError, EOFError) as e:
        return _retry_or_raise(loader, model_id, what, e)
    except Exception as e:  # noqa: BLE001
        if any(h in str(e).lower() for h in _CORRUPT_HINTS):
            return _retry_or_raise(loader, model_id, what, e)
        raise


# ───── токенизатор kansa (инцидент №11: репозиторий перезалит с v5) ─────

_TOKENIZER_CLASS_ERR = "does not exist or is not currently imported"


def _resolve_tokenizer_class(model_id: str):
    """Класс токенизатора по model_type из config.json (без Auto-имён).

    kansa — vision-encoder-decoder, токенизатор живёт у ДЕКОДЕРА
    (roberta → RobertaTokenizerFast). Приоритет — fast-класс."""
    from transformers import AutoConfig
    from transformers.models.auto.configuration_auto import CONFIG_MAPPING
    from transformers.models.auto.tokenization_auto import TOKENIZER_MAPPING
    cfg = AutoConfig.from_pretrained(model_id)
    dec = getattr(cfg, "decoder", None)
    model_type = (getattr(dec, "model_type", None)
                  or getattr(cfg, "model_type", None))
    cls = None
    if model_type and model_type in CONFIG_MAPPING:
        try:
            pair = TOKENIZER_MAPPING[CONFIG_MAPPING[model_type]]
            cls = (pair[1] or pair[0]) if pair else None
        except (KeyError, IndexError, TypeError):
            cls = None
    if cls is None:
        raise RuntimeError(f"для {model_id} не нашли класс токенизатора "
                           f"(model_type={model_type!r})")
    return cls


def _load_tokenizer(model_id: str):
    """AutoTokenizer с фолбэком для v5-репозиториев (№11, проверено 4.57.6)."""
    from transformers import AutoTokenizer
    try:
        return AutoTokenizer.from_pretrained(model_id)
    except ValueError as e:
        if _TOKENIZER_CLASS_ERR not in str(e):
            return _load_with_cache_retry(
                AutoTokenizer.from_pretrained, model_id, "AutoTokenizer")
        LOG.info("[tokenizer] %s: репозиторий сохранён transformers v5 "
                 "(«TokenizersBackend») — беру класс по model_type", model_id)
    except (OSError, EOFError):
        return _load_with_cache_retry(
            AutoTokenizer.from_pretrained, model_id, "AutoTokenizer")
    cls = _resolve_tokenizer_class(model_id)
    LOG.info("[tokenizer] → %s (прямой вызов, минуя Auto)", cls.__name__)
    return _load_with_cache_retry(cls.from_pretrained, model_id, cls.__name__)


# ─────────────────────── читатели строк (В1/В2) ───────────────────────

class KansaReader:
    """kansa-large — ОСНОВНОЙ читатель (TrOCR-архитектура, DINOv2 0.6B;
    лейблы нормализованы ѣ→е і→и — совпадает с norm()). greedy,
    max_new_tokens=96 (длинные подписи не режутся). Beam НЕ нужен (Г-2).
    Работает в основном процессе на transformers 4.57.6 (K1, вопрос №1
    реестра)."""

    def __init__(self, model_id: str, device: str):
        import torch
        from transformers import (AutoImageProcessor,
                                  VisionEncoderDecoderModel)
        self.torch = torch
        ensure_hf_model(model_id)
        self.img_processor = _load_with_cache_retry(
            AutoImageProcessor.from_pretrained, model_id, "AutoImageProcessor")
        self.tokenizer = _load_tokenizer(model_id)
        model = _load_with_cache_retry(
            VisionEncoderDecoderModel.from_pretrained, model_id,
            "VisionEncoderDecoderModel(kansa)")
        self.model = model.to(device).eval()
        if device.startswith("cuda"):
            self.model = self.model.half()
        self.device = device
        self.model_id = model_id

    def _seq_confidences(self, gen) -> list[float | None]:
        return TrOCRCross._seq_confidences(self, gen)

    def read_crops(self, crops: list[Image.Image],
                   batch: int = 16) -> list[tuple[str, float | None]]:
        out: list[tuple[str, float | None]] = []
        for off in range(0, len(crops), batch):
            chunk = crops[off:off + batch]
            try:
                pv = self.img_processor(images=chunk,
                                        return_tensors="pt").pixel_values
                pv = pv.to(self.device)
                if self.device.startswith("cuda"):
                    pv = pv.half()
                with self.torch.no_grad():
                    gen = self.model.generate(
                        pv, max_new_tokens=96, num_beams=1,
                        output_scores=True, return_dict_in_generate=True)
                texts = self.tokenizer.batch_decode(
                    gen.sequences, skip_special_tokens=True)
                confs = self._seq_confidences(gen)
                for j, t in enumerate(texts):
                    conf = confs[j] if j < len(confs) else None
                    out.append((t.strip(), conf))
            except Exception as e:  # noqa: BLE001
                LOG.warning("kansa батч %d упал: %s", off // batch, e)
                out.extend([("", None)] * len(chunk))
        return out


class TrOCRCross:
    """TrOCR-cyr — селективный кросс-читатель (В2): второе мнение ТОЛЬКО
    на строках conf_k<0,6 (медиана 2/страницу). Уверенность — средний
    logprob токенов (greedy sequences_scores не заполняет)."""

    def __init__(self, model_id: str, device: str):
        import torch
        from transformers import TrOCRProcessor, VisionEncoderDecoderModel
        self.torch = torch
        ensure_hf_model(model_id)
        self.processor = _load_with_cache_retry(
            TrOCRProcessor.from_pretrained, model_id, "TrOCRProcessor")
        model = _load_with_cache_retry(
            VisionEncoderDecoderModel.from_pretrained, model_id,
            "VisionEncoderDecoderModel(TrOCR)")
        self.model = model.to(device).eval()
        if device.startswith("cuda"):
            self.model = self.model.half()
        self.device = device
        self.model_id = model_id

    def _seq_confidences(self, gen) -> list[float | None]:
        B = gen.sequences.shape[0]
        ss = getattr(gen, "sequences_scores", None)
        if ss is not None and len(ss) == B:
            return [_clamp01_exp(float(v)) for v in ss]
        scores = getattr(gen, "scores", None) or ()
        if not scores or B == 0:
            return [None] * B
        torch, seqs = self.torch, gen.sequences
        T = min(len(scores), int(seqs.shape[1]) - 1)
        if T <= 0:
            return [None] * B
        eos = getattr(self.model.config, "eos_token_id", None)
        pad = getattr(self.model.config, "pad_token_id", None)
        cols = []
        for t in range(T):
            logp = torch.log_softmax(scores[t].to(torch.float32), dim=-1)
            tok_t = seqs[:, t + 1]
            cols.append(logp.gather(1, tok_t.unsqueeze(1)).squeeze(1)
                        .to(torch.float64))
        lp_rows = torch.stack(cols, dim=1).cpu().tolist()
        tok_rows = seqs[:, 1:T + 1].cpu().tolist()
        return [mean_token_conf(tr, lr, eos, pad)
                for tr, lr in zip(tok_rows, lp_rows)]

    def read_crops(self, crops: list[Image.Image],
                   batch: int = 16) -> list[tuple[str, float | None]]:
        out: list[tuple[str, float | None]] = []
        for off in range(0, len(crops), batch):
            chunk = crops[off:off + batch]
            try:
                pv = self.processor(images=chunk,
                                    return_tensors="pt").pixel_values
                pv = pv.to(self.device)
                if self.device.startswith("cuda"):
                    pv = pv.half()
                with self.torch.no_grad():
                    # P2-6 (v6.1): num_beams=4 + length_penalty=1.0 —
                    # селективный вызов (медиана 2 строки/страницу после
                    # P2-11, потолок 10), цена — доли секунды; у beam
                    # search заполняется sequences_scores, поэтому
                    # уверенности идут из неё (см. _seq_confidences)
                    gen = self.model.generate(
                        pv, max_length=256, num_beams=4,
                        length_penalty=1.0,
                        output_scores=True, return_dict_in_generate=True)
                texts = self.processor.tokenizer.batch_decode(
                    gen.sequences, skip_special_tokens=True)
                confs = self._seq_confidences(gen)
                for j, t in enumerate(texts):
                    conf = confs[j] if j < len(confs) else None
                    out.append((t.strip(), conf))
            except Exception as e:  # noqa: BLE001
                LOG.warning("TrOCR батч %d упал: %s", off // batch, e)
                out.extend([("", None)] * len(chunk))
        return out


# ───────────── union-детекция (Б1): surya приоритет, rfdetr добавляет ─────────────

IOU_DEDUP = 0.30
CONTAIN = 0.70
GIANT_H_MED = 3.2
GIANT_H_FRAC = 0.12
RFDETR_MIN_H = 15


def iou(a, b) -> float:
    ix = max(0.0, min(a[2], b[2]) - max(a[0], b[0]))
    iy = max(0.0, min(a[3], b[3]) - max(a[1], b[1]))
    inter = ix * iy
    ua = (a[2] - a[0]) * (a[3] - a[1]) + (b[2] - b[0]) * (b[3] - b[1]) - inter
    return inter / ua if ua > 0 else 0.0


def cover_frac(a, b) -> float:
    """Какая доля площади a лежит внутри b."""
    ix = max(0.0, min(a[2], b[2]) - max(a[0], b[0]))
    iy = max(0.0, min(a[3], b[3]) - max(a[1], b[1]))
    inter = ix * iy
    sa = max(1.0, (a[2] - a[0]) * (a[3] - a[1]))
    return inter / sa


def merge_boxes_surya_priority(surya: list[list[float]],
                               rfdetr: list[list[float]],
                               page_h: float) -> tuple[list, int, float]:
    """surya-боксы КАК ЕСТЬ + rfdetr добавляет только новое (K1, Б1).

    v6.2.2 (K-DUP-1, боевые карточки 0001–0007, 2026-11-15): проверка
    против surya стала ДВУСТОРОННЕЙ. Прежняя ловила только «rfdetr-бокс
    лежит внутри surya» (cover_frac(b, k)), но не наоборот: ШИРОКИЙ
    rfdetr-бокс, целиком НАКРЫВАЮЩИЙ одну-две surya-строки, проходил
    как «новое» — текст страницы дублировался, а перемешанные
    колонками широкие прочтения ломали порядок и записи VLM.
    На 13 страницах боевого прогона: 55 таких пар (40 «rfdetr ⊇ surya»
    + 15 зеркальных) из 114 перекрывающихся; у 63 из 70 пар с
    полным вложением текст внутреннего бокса входит в текст внешнего,
    т. е. это два прочтения ОДНОГО места. Критерий добавления теперь:
    rfdetr-бокс не должен ни содержать, ни лежать внутри бокса surya.
    """
    allh = [b[3] - b[1] for b in list(surya) + list(rfdetr)
            if (b[3] - b[1]) > 5]
    med_h = float(statistics.median(allh)) if allh else 30.0
    added: list[list[float]] = []
    for b in rfdetr:
        h = b[3] - b[1]
        if h < RFDETR_MIN_H:
            continue
        if h > GIANT_H_MED * med_h or h > GIANT_H_FRAC * page_h:
            continue
        if any(iou(b, k) >= IOU_DEDUP or cover_frac(b, k) >= CONTAIN
               or cover_frac(k, b) >= CONTAIN for k in surya):
            continue
        if any(iou(b, k) >= IOU_DEDUP or cover_frac(b, k) >= CONTAIN
               or cover_frac(k, b) >= CONTAIN for k in added):
            continue
        added.append(list(b))
    return [list(b) for b in surya] + added, len(added), med_h


def drop_container_boxes(kept: list[dict]) -> tuple[list[dict], int]:
    """v6.2.2 (K-DUP-1): убрать боксы-контейнеры из финального набора.

    Бокс-КОНТЕЙНЕР (внутри которого другой бокс лежит на ≥ CONTAIN
    доли своей площади) — это второе прочтение ТОГО ЖЕ места: широкий
    охватывающий бокс rfdetr поверх чистых surya-строк. Оставляем
    внутренний (узкий, прицельный) бокс, контейнер удаляем.

    Соседние плотные строки таблицы (перекрытие по Y при разных
    текстах) под критерий НЕ попадают — нужен именно полный nesting
    ≥ 0.7, IoU-перекрытия не трогаем (на боевых карточках пары с
    IoU 0.3–0.5 — это РАЗНЫЕ строки таблицы, «Петръ Сергеевъ…» ×
    «Феофанова, оба православнаго…»).

    Взаимное накрытие (боксы почти совпадают) → остаётся РАННИЙ
    (порядок merge: сначала surya — приоритет доктрины «surya как
    есть»). Цепочка A ⊃ B ⊃ C: остаются внутренние.

    Вход/выход: список dict-ов с ключом "bbox" (метаданные source/
    poly/angle сохраняются как есть). → (очищенный список, n_удалено).
    Чистая функция, тесты: tests/kaggle/test_v622_dedup.py (в т.ч.
    на боксах боевых карточек 0004-R/0005-R).
    """
    n = len(kept)
    drop = [False] * n
    for i in range(n):
        if drop[i]:
            continue
        for j in range(n):
            if i == j or drop[j]:
                continue
            # j лежит внутри i на ≥ CONTAIN → i — контейнер-дубль
            if cover_frac(kept[j]["bbox"], kept[i]["bbox"]) >= CONTAIN:
                # взаимное накрытие (почти совпадают): остаётся РАННИЙ —
                # пропускаем дроп только если сам i раньше j (тогда
                # поздний j будет дропнут в своей итерации)
                if (cover_frac(kept[i]["bbox"], kept[j]["bbox"]) >= CONTAIN
                        and j > i):
                    continue
                drop[i] = True
                break
    out = [k for k, d in zip(kept, drop) if not d]
    return out, int(sum(drop))


# ───────────── фильтр карандашных пометок (Б3, прототип E2 — валидирован) ─────────────

SLASH_ROMAN = re.compile(r"\d\s*/\s*[IVXivx]|\d\s*/\s*$|\d\s*/\s*\d")
PURE_NUM = re.compile(r"^\d{1,3}[.]?$")


def classify_pencil(text: str, conf: float | None) -> tuple[bool, dict]:
    """(drop, разметка). Слэш-дата «8/VII»/обрыв «8/»/пара «3/4» ИЛИ
    (conf<0.5 И доля цифр/латы>0.5) И НЕ чистое число («33.», «2.»).

    v6.0.1 (качественный аудит, §9.6): дропать только КОРОТКИЕ (≤16
    симв.) или цифро/латино-доминированные (share ≥ 0.5) строки —
    иначе фильтр ел КОНТЕНТ записей с дробными номерами дворов
    («12 /17 Евстафий. Деревни Нижне Никиткиной Старокрещен-»):
    SLASH_ROMAN матчит дробь в любом месте строки, включая длинные
    контентные строки. На дампах K1 (51 стр): 42→36 дропов,
    восстановлено 6 строк-записей с именами (Анна Устякова, Агафия,
    Евстафий/Нижне Никиткиной, Акилина, Елена); приёмка K1.1 без
    регрессии — канонизация 19=19, латиница 103=103, C45 1896→1902,
    lowconf 105=105 (5,52%), GT strong @90 15/16=15/16.
    Доказательство: scripts/prod6/pencil_filter_impact.py
    (research/prod6/pencil_filter_impact.json)."""
    t = (text or "").strip()
    digits_lat = sum(c.isdigit() or ("a" <= c.lower() <= "z") for c in t)
    share = digits_lat / max(1, len(t))
    hit_a = bool(SLASH_ROMAN.search(t))
    hit_b = conf is not None and conf < 0.5 and share > 0.5
    pure_num = bool(PURE_NUM.match(t))
    # защита контента: длинная строка с кириллицей не дропается,
    # даже если внутри есть дробь номера двора
    short_or_digitish = len(t) <= 16 or share >= 0.5
    drop = (hit_a or hit_b) and not pure_num and short_or_digitish
    return drop, {"slash_date": hit_a, "lowconf_digit": hit_b,
                  "pure_num": pure_num, "digit_share": round(share, 2),
                  "content_guard": not short_or_digitish}


# ───── канонизация повторов (Г-1 С ФИКСОМ K1.1 — проверено офлайн §7.2) ─────

def canonize_page_fix(texts: list[str], confs: list[float | None],
                      thr_partial: int = 70, thr_head: int = 55,
                      min_len: int = 8, min_repeat: int = 2,
                      conf_keep: float = 0.75
                      ) -> tuple[dict[int, str], list[dict]]:
    """Повторяющиеся строки (подписи «Священникъ…», обороты) канонизируются
    к эталону страницы. ФИКС Г-1 (K1.1): эталон = самое длинное
    нормализованное вхождение (тай-брейк: conf, затем меньший индекс);
    замена ТОЛЬКО для строк conf < conf_keep (уверенные не трогаем).
    Боевой баг (эталон = max conf) подменял полные строки фрагментами
    («славнаго вероисповедания.» ← «…Евдокия Николаева, оба православнаго
    веро-»): 385 замен, −2 фразы; фикс: 19 замен, состав фраз сохранён.
    → (canon: {idx: эталон}, refs)."""
    from rapidfuzz.fuzz import partial_ratio
    order = sorted(range(len(texts)),
                   key=lambda i: (-(confs[i] or 0.0),
                                  -len(norm_txt(texts[i]))))
    clusters: list[dict] = []
    for i in order:
        n_txt = norm_txt(texts[i])
        if len(n_txt) < min_len:
            continue
        hit = None
        for cl in clusters:
            pr = partial_ratio(cl["norm"], n_txt)
            if pr < thr_partial:
                continue
            head_score = partial_ratio(cl["head"],
                                       " ".join(n_txt.split()[:3]))
            if head_score >= thr_head:
                hit = cl
                break
        if hit is None:
            clusters.append({"norm": n_txt,
                             "head": " ".join(n_txt.split()[:2]),
                             "members": [i]})
        else:
            hit["members"].append(i)
    canon: dict[int, str] = {}
    refs: list[dict] = []
    for cl in clusters:
        if len(cl["members"]) < min_repeat:
            continue
        ref_i = max(cl["members"],
                    key=lambda i: (len(norm_txt(texts[i])),
                                   confs[i] or 0.0, -i))
        ref_text = texts[ref_i]
        for i in cl["members"]:
            c = confs[i] if i < len(confs) else None
            if texts[i] != ref_text and (c is None or c < conf_keep):
                canon[i] = ref_text
        refs.append({"ref": ref_text, "n": len(cl["members"])})
    return canon, refs


# ───────── латинский фильтр (Г-6 — проверен K1.1: 0,00% латиницы) ─────────

def is_latin_stamp(text: str) -> bool:
    """Есть буквы, кириллицы нет → штамп микрофильма («No», «X», «XI»,
    «Moze»…). Чистые числа (даты, номера записей) НЕ трогаем; строки с
    кириллицей и латинскими вставками не задеты."""
    letters = [c for c in (text or "") if c.isalpha()]
    if not letters:
        return False
    return not any(0x0400 <= ord(c) <= 0x04FF for c in letters)


# ───────────── rfdetr-клиент: subprocess-обвязка (Е2, K1) ─────────────

class RfDetrClient:
    """Живой воркер rfdetr: запрос-ответ JSON-строками, модель грузится
    один раз. Отказ (нет чекпоинта/упал/таймаут) → degraded: читатель
    продолжается на чистом surya (откат реестра Б1), статус — в /health.

    v6-адаптация: env воркера ВЫЧИЩАЕТ PYTHONPATH — сервисы получают
    PYTHONPATH=pylibs от runner.build_env, и без чистки transformers
    4.57.6 из pylibs затенил бы 5.22.2 в rfdetr_env (PYTHONPATH в
    sys.path раньше user-site). В K1 ядро жило без PYTHONPATH — там
    чистка не требовалась."""

    def __init__(self, worker_path: str | Path = RFDETR_WORKER,
                 userbase: str | Path = RFDETR_USERBASE,
                 hf_cache: str | Path = RFDETR_HF_CACHE,
                 ready_timeout_s: float = 900.0,
                 req_timeout_s: float = 300.0,
                 tmp_dir: str | Path | None = None):
        self.degraded = False
        self.degrade_reason: str | None = None
        self.last_stats: dict = {}
        self.req_timeout_s = req_timeout_s
        env = {k: v for k, v in os.environ.items() if k != "PYTHONPATH"}
        env.update({"PYTHONUSERBASE": str(userbase),
                    "HF_HOME": str(hf_cache)})
        # v6.1.2 (K-DISK): чекпоинт из датасета — воркер берёт его без
        # скачивания с HF (env RFDETR_LOCAL_PTH); без датасета воркер
        # качает по цепочке repo_id, как в v6.1.1
        _pth = _local_rfdetr_pth()
        if _pth is not None:
            env["RFDETR_LOCAL_PTH"] = str(_pth)
        if "CUDA_VISIBLE_DEVICES" not in env:
            env["CUDA_VISIBLE_DEVICES"] = "0"
        self.tmp_default = tmp_dir is None
        self.tmp = Path(tmp_dir) if tmp_dir is not None else Path(RFDETR_TMP)
        try:
            self.tmp.mkdir(parents=True, exist_ok=True)
        except OSError as e:
            self.degrade(f"tmp-каталог недоступен: {e}")
            return
        try:
            self.proc = subprocess.Popen(
                [sys.executable, "-u", str(worker_path)],
                stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                stderr=None,  # прогресс воркера — в лог сервиса
                text=True, bufsize=1, env=env)
        except Exception as e:  # noqa: BLE001
            self.degrade(f"воркер не стартовал: {type(e).__name__}: {e}")
            return
        line = self._readline(ready_timeout_s)
        ready = None
        if line:
            try:
                ready = json.loads(line)
            except Exception:  # noqa: BLE001
                pass
        if not ready or not ready.get("ready"):
            err = (ready or {}).get("error", "воркер не ответил (таймаут)")
            self.degrade(f"rfdetr недоступен: {err}")
            self.close()
            return
        self.ready_info = ready
        LOG.info("rfdetr-воркер готов: %s device=%s",
                 ready.get("versions"), ready.get("device"))

    def degrade(self, reason: str) -> None:
        self.degraded = True
        self.degrade_reason = reason
        LOG.warning("ДЕГРАДАЦИЯ до чистого surya: %s", reason)

    def _readline(self, timeout_s: float) -> str | None:
        import queue
        q: "queue.Queue[str | None]" = queue.Queue()

        def _rd():
            try:
                q.put(self.proc.stdout.readline())
            except Exception:  # noqa: BLE001
                q.put(None)
        t = threading.Thread(target=_rd, daemon=True)
        t.start()
        t.join(timeout_s)
        if t.is_alive():
            return None
        try:
            line = q.get_nowait()
        except queue.Empty:
            return None
        return line if line else None

    def detect(self, img: Image.Image, page_id: str,
               max_size: int = RFDETR_MAX_SIZE,
               threshold: float = RFDETR_THRESHOLD) -> dict | None:
        """Детекция строк rfdetr; боксы — в координатах img (входа).
        None = деградация (вызывающий продолжает без rfdetr)."""
        if self.degraded:
            return None
        png = self.tmp / f"{page_id.replace('/', '_')}.png"
        try:
            img.save(png, "PNG")
            req = {"id": page_id, "img": str(png),
                   "max_size": max_size, "threshold": threshold}
            self.proc.stdin.write(json.dumps(req) + "\n")
            self.proc.stdin.flush()
            line = self._readline(self.req_timeout_s)
            if not line:
                raise TimeoutError(f"воркер не ответил за "
                                   f"{self.req_timeout_s:.0f} с")
            resp = json.loads(line)
            if resp.get("vram_gb") is not None:
                self.last_stats = {"vram_gb": resp.get("vram_gb"),
                                   "infer_s": resp.get("infer_s")}
            if not resp.get("ok"):
                LOG.warning("rfdetr %s: %s", page_id,
                            str(resp.get("error", "?"))[:120])
            return resp
        except Exception as e:  # noqa: BLE001
            self.degrade(f"{type(e).__name__}: {e}")
            self.close()
            return None
        finally:
            try:
                png.unlink(missing_ok=True)
            except OSError:
                pass

    def close(self) -> None:
        proc = getattr(self, "proc", None)
        if proc:
            try:
                if proc.poll() is None and proc.stdin:
                    proc.stdin.write(json.dumps({"cmd": "quit"}) + "\n")
                    proc.stdin.flush()
                    proc.wait(timeout=10)
            except Exception:  # noqa: BLE001
                proc.kill()
            finally:
                for s in (proc.stdin, proc.stdout):
                    try:
                        if s:
                            s.close()
                    except Exception:  # noqa: BLE001
                        pass
        if getattr(self, "tmp_default", False):
            shutil.rmtree(self.tmp, ignore_errors=True)


# ───────────────────────── подача изображения (A1/A2) ─────────────────────────

def encode_gateway(img: Image.Image, max_side: int | None,
                   quality: int = 88) -> Image.Image:
    """LANCZOS до max_side (если больше) + JPEG q88 roundtrip — как
    gateway_http.py::encode_image. max_side=None → без ресайза.
    Детекция идёт по ЭТОМУ изображению; кропы строк — из оригинала."""
    img = img.convert("RGB")
    w, h = img.size
    if max_side and max(w, h) > max_side:
        k = max_side / max(w, h)
        img = img.resize((max(1, int(w * k)), max(1, int(h * k))),
                         Image.LANCZOS)
    buf = io.BytesIO()
    img.save(buf, "JPEG", quality=quality)
    buf.seek(0)
    return Image.open(buf).convert("RGB")


def crop_lines(crop_img: Image.Image, boxes: list[list[float]],
               sx: float, sy: float, pad_y: float = 0.10,
               pad_x: float = 0.02) -> list[Image.Image]:
    """Кропы строк из crop_img (у нас — ОРИГИНАЛА, A2/R2): bbox det-масштаба
    масштабируются через sx=orig_W/det_W, sy=orig_H/det_H (урок №17:
    координаты приводятся к изображению, из которого режем). Паддинг
    боевой: py = 0.10*h + 2, px = 0.02*w + 2.

    v6.1: базовый (осевой) кроп — ФОЛБЭК геометрической цепочки P1;
    основной путь — crop_line_quad (P1-3, поворот по полигонам)."""
    crops = []
    for x1, y1, x2, y2 in boxes:
        bx1, by1 = x1 * sx, y1 * sy
        bx2, by2 = x2 * sx, y2 * sy
        py = int((by2 - by1) * pad_y) + 2
        px = int((bx2 - bx1) * pad_x) + 2
        crops.append(crop_img.crop((
            max(0, int(bx1 - px)), max(0, int(by1 - py)),
            min(crop_img.width, int(bx2 + px)),
            min(crop_img.height, int(by2 + py)))))
    return crops


# ────────── P1: адаптивная геометрия страницы (v6.1) ──────────
# Принципы (патчноут v6.1, часть III — п.4 пользователя): формы метрик/
# сказок/исповедок РАЗНЫЕ по годам и писцам — никаких шаблонов таблиц.
# Только per-page геометрия: тримминг рамок микрофильма (P1-1) →
# глобальный deskew (P1-2) → поворот кропов по полигонам с маской (P1-3)
# → Y-полосы с компенсацией угла + колонки по разрывам + склейка
# фрагментов (P1-5, реюз логики v5 _split_by_columns). Каждая ступень
# консервативна, выключается cfg.reader.geo.* и имеет откат к прежнему
# поведению. numpy импортируется ЛЕНИВО (геометрия нужна только в do_read).

def film_band_trim(img: Image.Image, *, dark: float = 70.0,
                    min_frac: float = 0.004, max_frac: float = 0.30,
                    paper_min: float = 100.0
                    ) -> tuple[int, int, int, int] | None:
    """P1-1: чёрные поля микрофильма → box (l, t, r, b) или None (откат).

    Полоса считается рамкой, только если НЕПРЕРЫВНО тёмная от самого
    края (средняя яркость < dark) и не тоньше min_frac стороны;
    суммарный трим по оси ≤ max_frac (30% — вмещает реальный кадр
    аудита B5: полосы ~12%×2 = 24% ширины, +31,6% линейного масштаба
    текста); бумага в центре обязана быть светлой (тёмный снимок —
    не трогаем). Детекция идёт по обрезанному кадру, координаты
    возвращаются в рамку ПОЛНОГО det-изображения (контракт bbox_norm).
    """
    try:
        import numpy as np
    except Exception:                                    # pragma: no cover
        return None
    g = np.asarray(img.convert("L"), dtype=np.float32)
    H, W = g.shape
    mid = g[int(H * 0.3):int(H * 0.7), int(W * 0.3):int(W * 0.7)]
    paper = float(np.median(mid)) if mid.size else float(np.median(g))
    if paper < paper_min:
        return None

    def _band(profile) -> int:
        n = 0
        for v in profile:
            if v >= dark:
                break
            n += 1
        return n

    min_y, min_x = max(8, int(H * min_frac)), max(8, int(W * min_frac))
    rows, cols = g.mean(axis=1), g.mean(axis=0)
    top = _band(rows)
    bot = _band(rows[::-1])
    left = _band(cols)
    right = _band(cols[::-1])
    if top and top < min_y:
        top = 0
    if bot and bot < min_y:
        bot = 0
    if left and left < min_x:
        left = 0
    if right and right < min_x:
        right = 0
    if not (top or bot or left or right):
        return None
    if (top + bot > H * max_frac or left + right > W * max_frac
            or (H - top - bot) < 0.6 * H or (W - left - right) < 0.6 * W):
        return None                       # подозрительно много — откат
    return (left, top, W - right, H - bot)


def estimate_skew(img: Image.Image, *, max_deg: float = 4.0,
                  step_deg: float = 0.25, min_ink_px: int = 200,
                  max_px: int = 250000) -> float:
    """P1-2: перекос страницы по профилю горизонтальных проекций чернил.

    Возвращается угол наклона строк (градусы; плюс = строки уходят
    вниз вправо), так что img.rotate(угол) выпрямляет страницу.
    Порог срабатывания (0,5° — ниже не трогаем) задаёт вызывающий код.
    Метод: бинаризация по медиане яркости, для каждого угла сдвиг
    y' = y − tan(a)·(x − cx) и оценка резкости проекции Σ(профиль²);
    максимум = наклон строк. Работает до детекции, дёшево (~0,1 с).
    """
    try:
        import numpy as np
    except Exception:                                    # pragma: no cover
        return 0.0
    w0, h0 = img.size
    k = min(1.0, 1000.0 / max(w0, h0))
    if k < 1.0:
        img = img.resize((max(1, int(w0 * k)), max(1, int(h0 * k))),
                         Image.LANCZOS)
    g = np.asarray(img.convert("L"), dtype=np.float32)
    H, W = g.shape
    paper = float(np.median(g))
    if paper <= 0:
        return 0.0
    ink = g < 0.55 * paper
    ys, xs = np.nonzero(ink)
    if len(ys) < min_ink_px:
        return 0.0                        # почти пустая страница
    if len(ys) > max_px:
        sel = np.random.default_rng(0).choice(len(ys), max_px,
                                              replace=False)
        ys, xs = ys[sel], xs[sel]
    cx = W / 2.0
    best_a, best_score = 0.0, -1.0
    for deg in np.arange(-max_deg, max_deg + 1e-9, step_deg):
        t = float(np.tan(np.deg2rad(deg)))
        bins = np.clip(np.round(ys - t * (xs - cx)).astype(np.int64),
                       0, H - 1)
        prof = np.bincount(bins, minlength=H).astype(np.float64)
        score = float((prof * prof).sum())
        if score > best_score:
            best_score, best_a = score, float(deg)
    return best_a


def rot_points(pts: list[tuple[float, float]], deg: float,
               cx: float, cy: float) -> list[tuple[float, float]]:
    """Поворот точек на deg градусов ПРОТИВ часовой стрелки — конвенция
    PIL.Image.rotate (ось Y вниз). deg=0 — копия (быстрый путь)."""
    if not deg:
        return [(float(x), float(y)) for x, y in pts]
    a = math.radians(deg)
    ca, sa = math.cos(a), math.sin(a)
    out = []
    for x, y in pts:
        dx, dy = x - cx, y - cy
        out.append((cx + dx * ca + dy * sa, cy - dx * sa + dy * ca))
    return out


def box_corners(box: list[float]) -> list[tuple[float, float]]:
    x1, y1, x2, y2 = box
    return [(x1, y1), (x2, y1), (x2, y2), (x1, y2)]


def corners_box(pts: list[tuple[float, float]]) -> list[float]:
    xs = [p[0] for p in pts]
    ys = [p[1] for p in pts]
    return [min(xs), min(ys), max(xs), max(ys)]


def poly_angle_deg(poly: Any) -> float:
    """Угол верхней кромки полигона (p0→p1), градусы; плюс = вниз вправо."""
    try:
        pts = poly if not all(isinstance(x, (int, float))
                              for x in poly) else [
            (float(poly[i]), float(poly[i + 1]))
            for i in range(0, min(len(poly), 8), 2)]
        (x0, y0), (x1, y1) = pts[0], pts[1]
        return math.degrees(math.atan2(y1 - y0, x1 - x0))
    except Exception:
        return 0.0


def _mask_outside_quads(crop: Image.Image,
                        quads_local: list[list]) -> Image.Image:
    """P1-3: замаскировать белым всё вне (расширенных по вертикали)
    четырёхугольников строки — чужие строки за пределами полигона не
    утекают в кроп (B2 аудита: утечка до ~95 000 px²/строку при 5°)."""
    from PIL import ImageDraw
    W, H = crop.size
    mask = Image.new("L", (W, H), 0)
    d = ImageDraw.Draw(mask)
    for quad in quads_local:
        # N1 (Этап 3): извлечение ys/расширение — ПОД try: нечисловые
        # точки и None в квадах больше не роняют маску, кадр возвращается
        # как есть (раньше TypeError летел ВНЕ try, до d.polygon).
        try:
            ys = [p[1] for p in quad]
            y1, y2 = min(ys), max(ys)
            grow = max(2.0, 0.30 * (y2 - y1))   # запас на выносные элементы
            ymid = (y1 + y2) / 2.0
            poly = [(x, (y - grow if y < ymid else y + grow))
                    for x, y in quad]
            d.polygon(poly, fill=255)
        except Exception:                   # noqa: BLE001 — битый квад
            return crop                     # не маскируем — лучше без маски
    white = Image.new("RGB", (W, H), (255, 255, 255))
    return Image.composite(crop, white, mask)


def _top_edge_angle(quad: list[tuple[float, float]]) -> float:
    """Угол самой горизонтальной кромки квада (верхней/нижней — они
    параллельны), нормализованный в (−90°, 90°]. Плюс = вниз вправо.
    Порядок точек не важен: при наклоне левое ребро может лежать ВЫШЕ
    правого верхнего угла, поэтому «две самые верхние точки» — ошибка;
    перебираем все рёбра и берём самое пологое."""
    # v6.1.1 (HTR-01, аудит 2026-11-14): сентинел best = 0.0 совпадал с
    # углом горизонтального ребра → для ЛЮБОГО строго горизонтального
    # квада (100% боксов rfdetr, ровные строки surya) функция возвращала
    # 90.0° и crop_line_quad поворачивал строку на бок без expand=True,
    # отрезая её края. Сентинел None отделяет «пока не видели ребра» от
    # «ребро строго горизонтально (0.0°)».
    best: float | None = None
    n = len(quad)
    for k in range(n):
        a, b = quad[k], quad[(k + 1) % n]
        if a == b:
            continue
        ang = math.degrees(math.atan2(b[1] - a[1], b[0] - a[0]))
        if ang > 90.0:
            ang -= 180.0
        elif ang <= -90.0:
            ang += 180.0
        if best is None or abs(ang) < abs(best):
            best = ang
    return 0.0 if best is None else best


def crop_line_quad(orig: Image.Image,
                    quads: list[list[tuple[float, float]]],
                    pad_y: float, pad_x: float,
                    min_angle_deg: float = 0.15
                    ) -> Image.Image | None:
    """P1-3: кроп строки (или склейки фрагментов) по квадам в рамке
    ОРИГИНАЛА: bbox объединения + паддинг → кроп → поворот на угол
    верхней кромки (выпрямляем строку) → маска вне квадов.

    Квады — в координатах оригинала (уже прошли det→orig маппинг).
    None → вызывающий код делает осевой кроп (фолбэк crop_lines)."""
    # N2 (Этап 3): не-списочные элементы в quads (None и т.п.) не роняют
    # функцию — отфильтровываются; если валидных квадов не осталось,
    # возвращаем None (осевой кроп фолбэком), а не TypeError из depths.
    quads = [q for q in quads if isinstance(q, (list, tuple))]
    if not quads:
        return None
    all_pts = [p for q in quads for p in q]
    x1, y1, x2, y2 = corners_box(all_pts)
    w, h = x2 - x1, y2 - y1
    if w < 8 or h < 4:
        return None
    ang = _top_edge_angle(quads[0])
    py = int(h * pad_y) + 2
    px = int(w * pad_x) + 2
    bx1 = max(0, int(x1 - px))
    by1 = max(0, int(y1 - py))
    bx2 = min(orig.width, int(x2 + px) + 1)
    by2 = min(orig.height, int(y2 + py) + 1)
    if bx2 - bx1 < 8 or by2 - by1 < 4:
        return None
    crop = orig.crop((bx1, by1, bx2, by2))
    cw, ch = crop.size
    if abs(ang) >= min_angle_deg:
        crop = crop.rotate(ang, resample=Image.BICUBIC,
                           fillcolor=(255, 255, 255))
    # квады → локальные координаты кропа и поворот вместе с кропом
    quads_local = []
    for q in quads:
        loc = [(x - bx1, y - by1) for x, y in q]
        if abs(ang) >= min_angle_deg:
            loc = rot_points(loc, ang, cw / 2.0, ch / 2.0)
        quads_local.append(loc)
    try:
        return _mask_outside_quads(crop, quads_local)
    except Exception:                       # noqa: BLE001
        return crop


def group_lines_smart(boxes: list[list[float]], angles: list[float],
                       W: float, med_h: float, *, band_k: float = 0.55,
                       col_gap_min: float | None = None,
                       merge_gap_k: float | None = 0.9
                       ) -> tuple[list[dict], dict]:
    """P1-5: порядок чтения БЕЗ шаблонов таблиц (адаптивно, per-page).

    1) компенсация остаточного угла: y' = yc − tan(med_angle)·(xc − W/2);
    2) Y-полосы: кластеризация y' с допуском band_k·med_h (vs медианы
       полосы — без цепного дрейфа);
    3) внутри полосы — колонки по большим горизонтальным разрывам
       (реюз v5 _split_by_columns: gap > max(40, 0.045·W, 2·med_h));
    4) внутри колонки — склейка фрагментов одной строки (merge_gap_k=
       None → НЕ склеивать: на дампах K1 склейка меняет состав строк
       и не верифицируется офлайн — гейт (а), поэтому в прод-конфиге
       выключена до пилота K3);
    5) полосы сверху вниз, внутри — слева направо.

    Возвращает (строки-группы [{'parts': [i], 'bbox': union}], отчёт).
    Вырожденные случаи (мало строк) — обычный порядок (y1, x1), что
    совпадает с полосами при одной колонке."""
    n = len(boxes)
    report = {"bands": 0, "columns_max": 1, "merged": 0, "order": "smart"}
    if n == 0:
        return [], report
    if col_gap_min is None:
        col_gap_min = max(40.0, 0.045 * W, 2.0 * med_h)
    if med_h <= 1:
        med_h = 30.0
    med_ang = statistics.median(angles) if angles else 0.0
    tan_a = math.tan(math.radians(med_ang)) if abs(med_ang) < 30 else 0.0
    items = []
    for i, (x1, y1, x2, y2) in enumerate(boxes):
        xc, yc = (x1 + x2) / 2.0, (y1 + y2) / 2.0
        items.append({"i": i, "x1": x1, "y1": y1, "x2": x2, "y2": y2,
                      "yc": yc - tan_a * (xc - W / 2.0)})
    if n < 3:
        items.sort(key=lambda it: (it["y1"], it["x1"]))
        report["order"] = "plain"
        groups = [{"parts": [it["i"]],
                   "bbox": [it["x1"], it["y1"], it["x2"], it["y2"]]}
                  for it in items]
        return groups, report
    items.sort(key=lambda it: it["yc"])
    tol = band_k * med_h
    bands: list[list[dict]] = []
    for it in items:
        if bands:
            cur = bands[-1]
            med = statistics.median(x["yc"] for x in cur)
            if it["yc"] - med <= tol:
                cur.append(it)
                continue
        bands.append([it])
    report["bands"] = len(bands)
    groups: list[dict] = []
    for band in bands:
        band.sort(key=lambda it: it["x1"])
        # колонки по разрывам (реюз порога v5 _split_by_columns)
        cols: list[list[dict]] = []
        for it in band:
            if cols and it["x1"] - cols[-1][-1]["x2"] <= col_gap_min:
                cols[-1].append(it)
            else:
                cols.append([it])
        report["columns_max"] = max(report["columns_max"], len(cols))
        for col in cols:
            # склейка фрагментов одной строки (merge_gap_k=None → выкл)
            merged: list[list[dict]] = []
            for it in col:
                if (merged and merge_gap_k is not None
                        and it["x1"] - merged[-1][-1]["x2"]
                        <= merge_gap_k * med_h):
                    merged[-1].append(it)
                else:
                    merged.append([it])
            for grp in merged:
                if len(grp) > 1:
                    report["merged"] += 1
                groups.append({
                    "parts": [it["i"] for it in grp],
                    "bbox": [min(it["x1"] for it in grp),
                              min(it["y1"] for it in grp),
                              max(it["x2"] for it in grp),
                              max(it["y2"] for it in grp)]})
    return groups, report


def laplacian_blur(det_img: Image.Image) -> tuple[float | None, bool]:
    lap_var = None
    try:
        import cv2
        import numpy as np
        g = cv2.cvtColor(np.asarray(det_img), cv2.COLOR_RGB2GRAY)
        lap_var = float(cv2.Laplacian(g, cv2.CV_64F).var())
    except Exception:  # noqa: BLE001
        pass
    return lap_var, bool(lap_var is not None and lap_var < 60)


# ─────────────────────────────── do_read ───────────────────────────────

def do_read(image_b64: str, params: dict) -> dict:
    """Прод-рецепт K1.1: surya∪rfdetr(2600) → kansa (основной) → фильтры
    → канонизация → селективный TrOCR-кросс → строки v3-формата
    (text = kansa-канон)."""
    if not CFG:
        init_env()
    R = CFG.get("reader", {})
    t_start = time.time()

    # параметры (имена совместимы с v3/v4/v5 — откат не ломает шлюз)
    conf_min = float(params.get("conf_min", R.get("conf_min", 0.60)))
    disag_max = float(params.get("disag_max", R.get("disag_max", 0.30)))
    pad_y = float(params.get("pad_y", R.get("pad_y", 0.10)))
    pad_x = float(params.get("pad_x", R.get("pad_x", 0.02)))
    min_h = int(params.get("min_line_h", R.get("min_line_h", 18)))
    det_side = int(R.get("det_side", 2600))

    k_cfg = R.get("kansa", {}) or {}
    kansa_batch = int(k_cfg.get("batch", 16))
    cross_cfg = R.get("cross", {}) or {}
    cross_enabled = bool(cross_cfg.get("enabled", True))
    cross_sel = float(cross_cfg.get("select_conf", 0.60))
    cross_gate = float(cross_cfg.get("gate_min", 0.85))
    # P2-11: 40 → 10 (медиана lowconf 2/стр, максимум на дампах K1 — 7:
    # потолок 40 никогда не срабатывал, только честный страховочный)
    cross_max = int(cross_cfg.get("max_lines", 10))
    cross_batch = int(cross_cfg.get("batch", 16))
    rf_cfg = R.get("rfdetr", {}) or {}
    rf_enabled = bool(rf_cfg.get("enabled", True))
    rf_size = int(rf_cfg.get("max_size", RFDETR_MAX_SIZE))
    rf_thr = float(rf_cfg.get("threshold", RFDETR_THRESHOLD))
    f_cfg = R.get("filters", {}) or {}
    use_pencil = bool(f_cfg.get("pencil", True))
    use_latin = bool(f_cfg.get("latin_stamps", True))
    use_canon = bool(f_cfg.get("canonize", True))

    if ENGINE is None:
        return {"ok": False,
                "error": "движок reader6 не загружен (см. /health, лог)"}

    orig = Image.open(io.BytesIO(
        base64.b64decode(image_b64))).convert("RGB")
    # A1: детекция на enc(2600); A2: кропы — из ОРИГИНАЛА
    det_img = encode_gateway(orig, det_side)
    W, H = det_img.size              # контрактный кадр bbox_norm (F0)
    sx = orig.width / W
    sy = orig.height / H

    # ── v6.1 P1: геометрическая цепочка (адаптивная, с откатами) ──
    # F0 (det) --тримминг рамок--> F1 --deskew--> F2 (рабочий кадр).
    # Детекторы видят F2; координаты возвращаются в F0 (контракт
    # bbox_norm), кропы строк — из ОРИГИНАЛА по квадам через F0.
    geo_cfg = R.get("geo", {}) or {}
    t_geo0 = time.perf_counter()
    work_img, trim_box, theta = det_img, None, 0.0
    if geo_cfg.get("trim_film_borders", True):
        trim_box = film_band_trim(det_img)
        if trim_box is not None:
            work_img = det_img.crop(trim_box)
    if geo_cfg.get("deskew", True):
        est = estimate_skew(work_img)
        if abs(est) >= float(geo_cfg.get("deskew_min_deg", 0.5)):
            theta = est
            work_img = work_img.rotate(
                theta, resample=Image.BICUBIC, fillcolor=(255, 255, 255))
    t_geo = time.perf_counter() - t_geo0
    ww, wh = work_img.size

    def _to_det_frame(points):
        """Точки из рабочего кадра (F2) → полный det-кадр (F0)."""
        pts = list(points)
        if theta:
            pts = rot_points(pts, -theta, ww / 2.0, wh / 2.0)
        if trim_box is not None:
            pts = [(x + trim_box[0], y + trim_box[1]) for x, y in pts]
        return pts

    # 1) детекция surya — боевой вызов det([img]) с дефолтами
    polys, boxes, t_det = ENGINE.detect(work_img)

    # 2) детекция rfdetr preview@1152 (subprocess) — union (Б1)
    t_rf0 = time.perf_counter()
    rf_lines: list = []
    rf_regions: list = []
    rf_meta: dict = {"model": "rfdetr preview@1152 (subprocess)",
                     "max_size": rf_size, "threshold": rf_thr,
                     "degraded": True, "note": "выключен"}
    if RFDETR is not None and rf_enabled:
        resp = RFDETR.detect(work_img, "page", rf_size, rf_thr)
        if resp is not None and resp.get("ok"):
            rf_lines = [l[:4] for l in resp.get("lines", [])]
            rf_regions = [list(r[:4]) for r in (resp.get("regions")
                                                 or [])][:12]   # P1-6
            rf_meta = {"model": "rfdetr preview@1152 (subprocess)",
                       "max_size": rf_size, "threshold": rf_thr,
                       "degraded": False,
                       "n_raw": len(resp.get("lines", [])),
                       "regions_n": resp.get("regions_n"),
                       "regions": rf_regions,
                       "infer_s": resp.get("infer_s")}
        elif resp is not None:
            rf_meta["note"] = f"запрос упал: {resp.get('error', '?')}"
        if RFDETR.degraded:
            rf_meta["degraded"] = True
            if RFDETR.degrade_reason:
                rf_meta["note"] = RFDETR.degrade_reason
    t_rfdetr = time.perf_counter() - t_rf0

    # 3) union: surya как есть + rfdetr добавляет только новое;
    #    первые n_surya боксов — это surya (у них есть полигоны),
    #    остальные — rfdetr (квады из bbox)
    merged, n_added, med_h = merge_boxes_surya_priority(boxes, rf_lines, wh)
    n_surya = len(boxes)

    # 4) фильтр высоты/ширины (A1: 18px при 2600 ≡ 12.5 при 1800)
    #    + опциональный дроп узких вертикальных боксов (P1-5).
    #    ПО УМОЛЧАНИЮ ВЫКЛЮЧЕН: на дампах K1 такие боксы — боковые
    #    пометы («Иоаннова православнаго исповедания»), т. е. контент
    use_vert = bool(geo_cfg.get("drop_verticals", False))
    kept: list[dict] = []
    n_vertical = 0
    for i, (x1, y1, x2, y2) in enumerate(merged):
        h, w = y2 - y1, x2 - x1
        if not (h >= min_h and w >= 8):
            continue
        if use_vert and h > 3.0 * w and w < 0.5 * med_h:
            n_vertical += 1
            continue
        poly = polys[i] if i < n_surya else None
        kept.append({
            "bbox": [x1, y1, x2, y2],
            "source": ("surya" if i < n_surya else "rfdetr"),
            "poly": poly,
            "angle": (poly_angle_deg(poly) if poly is not None else 0.0),
        })

    # 4b) v6.2.2 (K-DUP-1): пост-фильтр контейнеров — финальная
    #     страховка поверх merge_boxes_surya_priority (ловит и
    #     rfdetr⊇rfdetr, и всё, что прошло до гео-обработки).
    #     Бокс, целиком накрывающий другой, — дубль прочтения: текст
    #     страницы задваивался, порядок строк и записи VLM ломались
    #     (боевые карточки 0001–0007: 70 containment-пар, 63 из них —
    #     подтверждённое дублирование текста).
    kept, n_containers = drop_container_boxes(kept)
    if n_containers:
        rf_meta["containers_dropped"] = n_containers

    # 5) порядок чтения (P1-5): Y-полосы с компенсацией угла → колонки
    #    по разрывам; склейка фрагментов — только при geo.merge_fragments
    #    (по умолчанию выкл. до пилота K3); откат — geo.smart_order=False
    if bool(geo_cfg.get("smart_order", True)):
        merge_k = (float(geo_cfg.get("merge_gap_k", 0.9))
                   if geo_cfg.get("merge_fragments", False) else None)
        groups, geo_rep = group_lines_smart(
            [ln["bbox"] for ln in kept], [ln["angle"] for ln in kept],
            ww, med_h, merge_gap_k=merge_k)
    else:
        order = sorted(range(len(kept)),
                       key=lambda i: (kept[i]["bbox"][1],
                                      kept[i]["bbox"][0]))
        groups = [{"parts": [i], "bbox": list(kept[i]["bbox"])}
                  for i in order]
        geo_rep = {"order": "plain", "bands": 0, "columns_max": 1,
                   "merged": 0}

    # 6) строки-группы: bbox/bbox_norm в кадре F0, квады — в рамке
    #    оригинала (для кропов P1-3)
    line_groups: list[dict] = []
    for g in groups:
        quads_f0 = []
        for pi in g["parts"]:
            ln = kept[pi]
            p = ln["poly"]
            if p:
                if isinstance(p[0], (list, tuple)):
                    pts = [(float(a), float(b)) for a, b in p]
                elif isinstance(p[0], (int, float)) and len(p) % 2 == 0:
                    pts = [(float(p[i]), float(p[i + 1]))
                           for i in range(0, len(p), 2)]
                else:
                    pts = box_corners(ln["bbox"])
            else:
                pts = box_corners(ln["bbox"])
            quads_f0.append(_to_det_frame(pts))
        x1, y1, x2, y2 = corners_box([pt for q in quads_f0 for pt in q])
        quads_orig = [[(x * sx, y * sy) for x, y in q] for q in quads_f0]
        line_groups.append({
            "bbox": [int(x1), int(y1), int(x2), int(y2)],
            "bbox_norm": [
                round(min(max(x1 / W, 0.0), 1.02), 5),
                round(min(max(y1 / H, 0.0), 1.02), 5),
                round(min(max(x2 / W, 0.0), 1.02), 5),
                round(min(max(y2 / H, 0.0), 1.02), 5)],
            "source": kept[g["parts"][0]]["source"],
            "quads_orig": quads_orig,
        })

    # 7) кропы из ОРИГИНАЛА (A2): по квадам с поворотом и маской (P1-3),
    #    фолбэк — осевой кроп (B2-старый); kansa — ВСЕ группы (В1/В3)
    t1 = time.perf_counter()
    use_rot = bool(geo_cfg.get("rotate_crops", True))
    crops: list[Image.Image] = []
    n_axis = 0
    for lg in line_groups:
        crop = None
        if use_rot:
            try:
                crop = crop_line_quad(orig, lg["quads_orig"], pad_y, pad_x)
            except Exception:                        # noqa: BLE001
                crop = None
        if crop is None:
            crop = crop_lines(orig, [lg["bbox"]], sx, sy,
                              pad_y, pad_x)[0]
            n_axis += 1
        crops.append(crop)
    reads_k = (KANSA.read_crops(crops, kansa_batch) if crops else [])
    t_kansa = time.perf_counter() - t1

    # 6) фильтр карандашных пометок (Б3) — по kansa text+conf
    survivors: list[int] = []
    pencil_dropped: list[dict] = []
    for j in range(len(line_groups)):
        tk, ck = reads_k[j] if j < len(reads_k) else ("", None)
        if use_pencil:
            drop, _mark = classify_pencil(tk, ck)
        else:
            drop = False
        if drop:
            pencil_dropped.append({"bbox": line_groups[j]["bbox"],
                                   "source": line_groups[j]["source"],
                                   "text_k": tk})
        else:
            survivors.append(j)

    # 7) латинский фильтр (Г-6): штампы микрофильма без кириллицы
    latin_dropped = 0
    if use_latin:
        keep2: list[int] = []
        for j in survivors:
            tk = reads_k[j][0] if j < len(reads_k) else ""
            if is_latin_stamp(tk):
                latin_dropped += 1
            else:
                keep2.append(j)
        survivors = keep2

    # 8) канонизация повторов (Г-1 с фиксом K1.1)
    texts_k = [reads_k[j][0] if j < len(reads_k) else ""
               for j in survivors]
    confs_k = [reads_k[j][1] if j < len(reads_k) else None
               for j in survivors]
    canon, canon_refs = ({}, [])
    if use_canon and texts_k:
        canon, canon_refs = canonize_page_fix(texts_k, confs_k)

    # 9) селективный TrOCR-кросс (В2): только conf_k < select_conf;
    #    кропы — ТЕ ЖЕ (P1-3, повёрнутые/замаскированные) — перекроп
    #    не нужен, второй читатель видит ту же строку
    texts_b: dict[int, tuple[str, float | None]] = {}
    t_cross = 0.0
    if CROSS is not None and cross_enabled:
        low = [k for k, c in enumerate(confs_k)
               if c is None or c < cross_sel]
        low = low[:max(0, cross_max)]
        if low:
            t2 = time.perf_counter()
            crops_b = [crops[survivors[k]] for k in low
                       if survivors[k] < len(crops)]
            # выравниваем количество (защита от рассинхрона индексов)
            for k, (tb, cb) in zip(low, CROSS.read_crops(crops_b,
                                                          cross_batch)):
                texts_b[k] = (tb, cb)
            t_cross = time.perf_counter() - t2

    # 10) флаги (боевая логика, основной читатель — kansa);
    #     P2-1: расхождение по НОРМАЛИЗОВАННЫМ копиям (дореформенная
    #     орфография «лѣтъ/лет» больше не флагуется; guard len>=4)
    lap_var, blur = laplacian_blur(det_img)
    lines_out: list[dict] = []
    for n, j in enumerate(survivors):
        tk_raw, ck = reads_k[j] if j < len(reads_k) else ("", None)
        tk = canon.get(n, tk_raw)
        tb, cb = texts_b.get(n, ("", None))
        dis = disagreement_norm(tk, tb) if tb else None
        cross_sure = (cb is not None and cb >= cross_gate
                      and not cross_looks_hallucinated(tb))
        reasons: list[str] = []
        if ck is not None and ck < conf_min:
            reasons.append(f"уверенность {ck:.2f} < {conf_min}")
        if dis is not None and dis > disag_max and cross_sure:
            reasons.append(
                f"расхождение читателей {dis:.2f} > {disag_max}")
        if not tk.strip():
            reasons.append("пустое чтение")
        if blur and "смазанный снимок" not in reasons:
            reasons.append("смазанный снимок")
        lines_out.append({
            "n": n + 1, "bbox": line_groups[j]["bbox"],
            "bbox_norm": line_groups[j]["bbox_norm"],
            "source": line_groups[j]["source"],
            "text": tk, "conf": (round(ck, 4) if ck is not None else None),
            "text_k_raw": tk_raw,
            "conf_k": (round(ck, 4) if ck is not None else None),
            "text_b": tb,
            "conf_b": (round(cb, 4) if cb is not None else None),
            "disagreement": (round(dis, 4) if dis is not None else None),
            "canonized": n in canon,
            "seg_source": f"union:{line_groups[j]['source']}",
            "flag": bool(reasons), "flag_reasons": reasons,
        })

    confs_out = [l["conf"] for l in lines_out if l["conf"] is not None]
    diss = [l["disagreement"] for l in lines_out
            if l["disagreement"] is not None]
    total = time.time() - t_start
    return {
        "ok": True,
        "page": {"width": W, "height": H, "quality": {
            "laplacian_var": (round(lap_var, 1)
                              if lap_var is not None else None),
            "blur": blur}},
        "lines": lines_out,
        "meta": {
            "reader_a": READER_MAIN,
            "reader_b": (CROSS.model_id if CROSS is not None else None),
            "seg_source": "surya∪rfdetr", "n_lines": len(lines_out),
            "avg_conf": (round(sum(confs_out) / len(confs_out), 4)
                         if confs_out else None),
            "avg_disagreement": (round(sum(diss) / len(diss), 4)
                                 if diss else None),
            "elapsed_s": round(total, 2),
            "t_detect": round(t_det, 2), "t_rfdetr": round(t_rfdetr, 2),
            "t_kansa": round(t_kansa, 2), "t_cross": round(t_cross, 2),
            "t_geo_s": round(t_geo, 2),
            "cross_mode": "selective(conf_k<%.2f)" % cross_sel,
            "disagreement_mode": "norm(v6.1)",
            "canonize": use_canon, "canon_refs": canon_refs,
            "n_detected": len(merged), "n_kept": len(kept),
            "n_pencil_dropped": len(pencil_dropped),
            "n_latin_dropped": latin_dropped,
            "rfdetr": rf_meta,
            "geo": {"trim": (list(trim_box) if trim_box else None),
                    "deskew_deg": round(theta, 2),
                    "order": geo_rep.get("order"),
                    "bands": geo_rep.get("bands"),
                    "columns_max": geo_rep.get("columns_max"),
                    "merged_groups": geo_rep.get("merged"),
                    "axis_crops": n_axis,
                    "vertical_dropped": n_vertical},
            "merge": {"iou_dedup": IOU_DEDUP, "contain": CONTAIN,
                      "giant_h_med": GIANT_H_MED,
                      "giant_h_frac": GIANT_H_FRAC,
                      "med_h": round(med_h, 1)},
            "img": {"orig": list(orig.size), "det": [W, H]},
        },
    }


# ──────────────────────────────── FastAPI ────────────────────────────────

app = FastAPI(title="reader v6 (kansa prod)")

ENGINE: SuryaDetector | None = None
KANSA: KansaReader | None = None
CROSS: TrOCRCross | None = None
RFDETR: RfDetrClient | None = None

_GPU_LOCK = threading.Lock()


class ReadIn(BaseModel):
    image_b64: str = ""
    params: dict = {}
    # v6.3.0 (K-TEL-002): сквозной page_id от шлюза — только для
    # телеметрии; отсутствие поля не ломает старых клиентов
    page_id: str = ""


@app.get("/health")
def health() -> dict:
    # v6.1 (P0-2): ok = ready AND not error — раньше ok совпадал с ready,
    # и обёртка load_models (ставившая ready=True при исключении) показывала
    # «готов» упавший сервис. /metrics шлюза и expect_ok ячейки запуска
    # теперь видят честное состояние.
    return {"ok": STATE.ready and not STATE.error,
            "ready": STATE.ready,
            "error": STATE.error, "engine": STATE.engine,
            "cross_model": STATE.cross_model,
            "rfdetr": STATE.rfdetr,
            "device": DEV, "vram_gb": _vram(),
            "t_load_s": STATE.t_load_s,
            "models": {"reader_a": STATE.engine,
                       "reader_b": STATE.cross_model or None}}


@app.post("/read")
def read(body: ReadIn) -> dict:
    if not STATE.ready:
        return {"ok": False, "error": "читатель ещё загружается"}
    t0 = time.monotonic()
    try:
        with _GPU_LOCK:
            out = do_read(body.image_b64, body.params or {})
        # v6.3.0 (K-TEL-002): тихая телеметрия чтения — в прогоне
        # 2026-11-16 reader.log не содержал НИ ОДНОЙ строки на страницу
        # (только прогресс-бары RF-DETR); теперь фазы видны без логов
        m = (out.get("meta") or {}) if out.get("ok") else {}
        if m:
            _TEL.log("page", page_id=str(body.page_id or ""),
                     n_lines=m.get("n_lines"), n_kept=m.get("n_kept"),
                     t_detect=m.get("t_detect"), t_rfdetr=m.get("t_rfdetr"),
                     t_kansa=m.get("t_kansa"), t_cross=m.get("t_cross"),
                     t_geo_s=m.get("t_geo_s"),
                     n_pencil_dropped=m.get("n_pencil_dropped"),
                     elapsed_s=m.get("elapsed_s"),
                     wall_s=round(time.monotonic() - t0, 2),
                     vram_gb=_vram())
        return out
    except Exception as e:                              # pragma: no cover
        LOG.exception("read failed")
        _TEL.log("page_error", page_id=str(body.page_id or ""),
                 error=f"{type(e).__name__}: {e}"[:200])
        return {"ok": False, "error": f"{type(e).__name__}: {e}"}


# ───────────────────────────── load_models ─────────────────────────────

def load_models() -> None:
    """Crash-proof загрузка (K-BUG-4): любое исключение — честный
    STATE.error; rfdetr-деградация НЕ роняет читатель (откат Б1).

    v6.1 (P0-2, аудит A2-суб): при исключении STATE.ready остаётся
    False — раньше здесь ставилось True, и упавший ридер показывал
    /health ok:true + «[reader] ✓» на всех уровнях (молчаливый отказ:
    карточки собирались без чтения). Теперь: /read отвечает ошибкой,
    runner.spawn не дожидается ready (таймаут с хвостом лога), ячейка
    запуска с expect_ok рисует ✗."""
    try:
        _load_models_inner()
    except Exception as e:  # noqa: BLE001
        STATE.error = f"{type(e).__name__}: {str(e)[:300]}"
        STATE.ready = False
        LOG.error("загрузка reader6 упала: %s", STATE.error)


def _load_models_inner() -> None:
    global ENGINE, KANSA, CROSS, RFDETR
    t0 = time.time()
    if not CFG:
        init_env()
    r_cfg = CFG.get("reader", {})
    # v6.1 (P0-2, аудит A2): ДВЕ точки — пакет services, envfix в пакете
    # deploy: ..deploy, не .deploy (одна точка роняла загрузку моделей
    # ModuleNotFoundError: No module named 'fsbooks_kaggle.services.deploy')
    from ..deploy.envfix import ensure_triton_exec
    ensure_triton_exec()

    # rfdetr-воркер стартует ПЕРВЫМ (грузится параллельно с kansa/trocr)
    rf_cfg = r_cfg.get("rfdetr", {}) or {}
    if rf_cfg.get("enabled", True):
        try:
            RFDETR = RfDetrClient()
            STATE.rfdetr = ("ok" if not RFDETR.degraded
                            else "degraded: " + str(RFDETR.degrade_reason))
        except Exception as e:  # noqa: BLE001
            RFDETR = None
            STATE.rfdetr = f"degraded: {type(e).__name__}: {e}"
            LOG.warning("rfdetr-клиент не поднялся: %s", e)

    # v6.1.2 (K-DISK): HF-кэш — transient, в RUNTIME-корне
    # (/kaggle/tmp/hf_cache): модели в основном приходят из датасета
    # fsbooks-assets, кэш нужен только фолбэку на HF-hub. Квота
    # /kaggle/working (~20 ГБ) больше не тратится (инцидент ENOSPC).
    os.environ.setdefault("HF_HOME", str(_runtime_dir() / "hf_cache"))
    LOG.info("датасет моделей: %s", _assets_summary())

    k_cfg = r_cfg.get("kansa", {}) or {}
    kansa_id = str(k_cfg.get("model", KANSA_MODEL))
    # K-DISK-1: из датасета fsbooks-assets, иначе repo_id → HF-hub
    KANSA = KansaReader(_resolve_model(kansa_id), DEV)
    STATE.engine = kansa_id

    cross_cfg = r_cfg.get("cross", {}) or {}
    if cross_cfg.get("enabled", True):
        model_id = str(cross_cfg.get("model", TROCR_DEFAULT))
        try:
            # K-DISK-1: локальный каталог, если есть в датасете
            CROSS = TrOCRCross(_resolve_model(model_id), DEV)
            STATE.cross_model = model_id
        except Exception as e:  # noqa: BLE001
            LOG.warning("кросс-читатель %s недоступен (%s) — работаем "
                        "без второго мнения", model_id, e)
            CROSS = None
            STATE.cross_model = ""

    ENGINE = SuryaDetector()   # детекция (recognition выпал — В3)
    STATE.t_load_s = round(time.time() - t0, 1)
    STATE.vram_gb = _vram()
    STATE.ready = True
    LOG.info("reader6 готов за %.1f с, VRAM %.2f ГБ (kansa=%s, cross=%s, "
             "rfdetr=%s)", STATE.t_load_s, STATE.vram_gb, STATE.engine,
             STATE.cross_model or "нет", STATE.rfdetr)


# ─────────────────────────────── smoke ───────────────────────────────────

SMOKE_TEXT_LINES = ("ВЪ ДЕРЕВНѢ КОЗЛОВА", "ИВАНЪ ПЕТРОВЪ 45 ЛѢТЪ",
                    "МАРІЯ СИДОРОВА 38")


def _smoke_font(size: int = 30):
    """Шрифт для smoke-страницы с настоящим текстом (хотфикс 4.0.1)."""
    from PIL import ImageFont
    for p in ("/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
              "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
              "C:/Windows/Fonts/arialbd.ttf", "C:/Windows/Fonts/arial.ttf"):
        try:
            return ImageFont.truetype(p, size), f"ttf:{os.path.basename(p)}"
        except Exception:
            continue
    try:
        import matplotlib.font_manager as fm
        for f in fm.fontManager.ttflist:
            if f.name == "DejaVu Sans":
                return ImageFont.truetype(f.fname, size), "matplotlib:DejaVu"
    except Exception:
        pass
    try:
        return ImageFont.load_default(size), "pillow:default"
    except TypeError:
        return ImageFont.load_default(), "pillow:bitmap"


def smoke() -> None:
    """Загрузка + чтение печатной страницы → smoke_reader.json
    (гейт 4.0.1: нужен хотя бы n_lines >= 1)."""
    from pathlib import Path
    load_models()
    img = Image.new("RGB", (900, 400), (252, 250, 246))
    font, font_src = _smoke_font()
    from PIL import ImageDraw
    d = ImageDraw.Draw(img)
    for i, line in enumerate(SMOKE_TEXT_LINES):
        d.text((40, 50 + i * 110), line, fill=(20, 20, 20), font=font)
    buf = io.BytesIO()
    img.save(buf, "PNG")
    b64 = base64.b64encode(buf.getvalue()).decode()
    t0 = time.time()
    error = ""
    try:
        res = do_read(b64, {})
        n_lines = res["meta"]["n_lines"] if res.get("ok") else 0
        ok = bool(res.get("ok")) and n_lines >= 1
        sample = res["lines"][0] if res.get("lines") else None
        if not ok:
            error = (res.get("error")
                     or "движок жив, но ни одной строки не прочитано "
                        "(n_lines=0) — смотри лог и модель детекции")
    except Exception as e:  # noqa: BLE001
        ok, n_lines, sample = False, 0, {"error": str(e)[:200]}
        error = str(e)[:200]
    out = {
        "component": "reader6 (GPU 1, kansa prod K1.1)",
        "ok": ok,
        **({"error": error} if error else {}),
        "load_s": STATE.t_load_s,
        "read_s": round(time.time() - t0, 2),
        "n_lines": n_lines,
        "engine": STATE.engine,
        "reader_b": STATE.cross_model or None,
        "rfdetr": STATE.rfdetr,
        "font": font_src,
        "vram_gb": _vram(),
        "sample": sample,
    }
    out_dir = Path(os.environ.get("SMOKE_OUT", "/kaggle/working"))
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "smoke_reader.json").write_text(
        json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8")
    print(json.dumps(out, ensure_ascii=False, indent=1))


# ─────────────────────────────── startup ─────────────────────────────────

@app.on_event("startup")
def _startup():
    threading.Thread(target=load_models, daemon=True).start()


if __name__ == "__main__":
    if "--smoke" in sys.argv:
        smoke()
    else:
        import uvicorn
        port = int(os.environ.get("READER_PORT", "9002"))
        uvicorn.run(app, host="127.0.0.1", port=port, log_level="warning")