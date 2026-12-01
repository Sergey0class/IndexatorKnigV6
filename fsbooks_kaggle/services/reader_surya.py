# -*- coding: utf-8 -*-
"""Reader v4 (GPU 1): Surya 0.13.1 (det+rec, langs=ru) + TrOCR-cyr кросс-чтение.

БОЕВОЙ читатель по итогам HTR-исследования (14 прогонов, фазы 1–2,
HTR_Stand_Kaggle_v3_10): комбинация протестированных стеков
  • «Быстрый черновик»  — Surya 0.13.1 целиком: детекция + recognition
    (langs=ru): CER 72,7%, кириллица 99,8%, ~6,8 с/разворот, 3,2 ГБ VRAM;
  • «Готовые кропы»     — TrOCR cyrillic-trocr/trocr-handwritten-cyrillic:
    лучший построчный (CER 12,3% на кропах) — второе чтение строк,
    расхождение читателей → флаги → очередь ручной проверки.

Грабли из исследования, учтённые здесь (не наступать повторно):
  1) surya == 0.13.1 строго: 0.14+ убрали langs → латиница на скорописи
     (прогон (14): CER 103,6%). Патчи совместимости с transformers 4.57.6 —
     двумя классовыми атрибутами (см. surya_compat_patches);
  2) RecognitionPredictor под 0.13.x строится БЕЗ аргументов; полигоны
     ГОТОВОЙ детекции передаются в recognition (без пересегментации);
  3) transformers == 4.57.6 (5.x выкинул API surya);
  4) Pillow в свежем образе Kaggle бывает битый — самолечение в ноутбуке;
  5) TrOCR на листе медленнее, чем на датасетных кропах (~1,2 с/строка при
     bs=1) — кросс-чтение батчится (bs=16..24).

Контракт /read и /health — 1:1 с v3 (services/reader.py): шлюз и fs_books
не меняются. Тяжёлые зависимости (torch, surya, transformers, cv2) —
ЛЕНИВО, модуль импортируется в тестах без GPU.

Запуск:
    CUDA_VISIBLE_DEVICES=1 READER_PORT=9002 \
        python -m fsbooks_kaggle.services.reader_surya
"""
from __future__ import annotations

import base64
import io
import json
import logging
import os
import re
import sys
import threading
import time
from typing import Any

from fastapi import FastAPI
from PIL import Image
from pydantic import BaseModel

from .reader_logic import _y_overlap, hpp_lines

LOG = logging.getLogger("reader4")
logging.basicConfig(level=logging.INFO,
                    format="%(asctime)s %(levelname)s reader4: %(message)s")

SURYA_VERSION = "0.13.1"
TROCR_DEFAULT = "cyrillic-trocr/trocr-handwritten-cyrillic"


# ───────────────────────── state + lazy config ───────────────────────────

class _State:
    ready: bool = False
    error: str = ""
    engine: str = "surya-ocr 0.13.1 (langs=ru)"
    cross_model: str = ""
    t_load_s: float = 0.0
    vram_gb: float = 0.0
    det_s: float = 0.0
    rec_s: float = 0.0


STATE = _State()
DEV: str = "cpu"
CFG: dict = {}


def init_env() -> dict:
    """CFG/DEV из env (READER_CFG — cfg.json целиком, как в v3)."""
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


# ─────────────────── surya 0.13.1 × transformers 4.57.6 ──────────────────

def surya_compat_patches(notes: list[str] | None = None) -> bool:
    """Патчи совместимости surya 0.13.1 × transformers 4.57.6 (стенд v3.10).

    1) to_diff_dict() строит дефолтный SuryaOCRConfig() — требует kwargs
       → KeyError: 'encoder'; лечится has_no_defaults_at_init;
    2)+(3) get_text_config на составном конфиге кидает ValueError/TypeError
       → всегда отдаём decoder (текстовую часть).
    На веса и результат не влияют. Линейки 0.14+ — патчи пропускают.
    """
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


def surya_call_rec(rec, imgs, det_pred, det_predictor=None):
    """RecognitionPredictor под фактическую сигнатуру версии.

    0.13.x — единственная поддерживаемая линейка (langs): полигоны ГОТОВОЙ
    детекции передаются в recognition, повторной сегментации нет.
    """
    import inspect
    params = inspect.signature(rec.__call__).parameters
    if "langs" in params:
        langs = [["ru"]] * len(imgs)
        if "polygons" in params and det_pred is not None:
            polys = [[p.polygon for p in page.bboxes] for page in det_pred]
            kw: dict = {}
            if "sort_lines" in params:
                kw["sort_lines"] = False   # порядок строк задаём сами (sort)
            if "recognition_batch_size" in params:
                kw["recognition_batch_size"] = 128
            return rec(imgs, langs, polygons=polys, **kw)
        if "det_predictor" in params and det_predictor is not None:
            return rec(imgs, langs, det_predictor=det_predictor)
        return rec(imgs, langs)
    # 0.14+ (langs исчез) — всё равно пробуем полигоны: детекция уже сделана
    if "polygons" in params and det_pred is not None:
        polys = [[p.polygon for p in page.bboxes] for page in det_pred]
        if "recognition_batch_size" in params:
            return rec(imgs, polygons=polys, recognition_batch_size=128)
        return rec(imgs, polygons=polys)
    if "det_predictor" in params and det_predictor is not None:
        return rec(imgs, det_predictor=det_predictor)
    return rec(imgs)


def _strip_html(s: str) -> str:
    import html as _html
    txt = re.sub(r"<[^>]+>", " ", s or "")
    return " ".join(_html.unescape(txt).split())


def surya_rec_lines(rec_pred) -> list[tuple[str, Any]]:
    """[(text, polygon)] из результата RecognitionPredictor.

    0.13/0.14–0.17: text_lines с TextLine(text, polygon|bbox);
    0.23+: blocks с html (страховка, тег = перевод строки, не текст).
    """
    page = rec_pred[0] if isinstance(rec_pred, list) and rec_pred else rec_pred
    if page is None:
        return []
    out: list[tuple[str, Any]] = []
    for ln in (getattr(page, "text_lines", None)
               or getattr(page, "lines", None) or []):
        text = getattr(ln, "text", "") or ""
        if "<" in text:
            text = re.sub(r"<[^>]+>", "\n", text)
        poly = getattr(ln, "polygon", None) or getattr(ln, "bbox", None)
        if text.strip():
            out.append((text, poly))
    if out:
        return out
    for b in getattr(page, "blocks", None) or []:
        if getattr(b, "skipped", False) or getattr(b, "error", False):
            continue
        text = _strip_html(getattr(b, "html", "") or "")
        if text:
            out.append((text, getattr(b, "polygon", None)))
    return out


def _poly_to_bbox(poly: Any) -> list[float] | None:
    """Полигон/flat-список/bbox → [x1, y1, x2, y2] (int-округление)."""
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


def _line_conf(ln) -> float | None:
    """Уверенность строки surya — если линейка её отдаёт (иначе None)."""
    for attr in ("confidence", "conf", "score"):
        v = getattr(ln, attr, None)
        if isinstance(v, (int, float)) and 0.0 <= float(v) <= 1.0:
            return round(float(v), 4)
    return None


# ───────────────────────────── SuryaEngine ───────────────────────────────

class SuryaEngine:
    """Детекция строк + recognition (langs=ru) одним движком.

    Импорты surya — в __init__ (лениво). Патчи совместимости применяются
    ДО создания предикторов: конструктор грузит модель, без патчей —
    KeyError 'encoder' на transformers 4.57.6.
    """

    def __init__(self, device: str):
        notes: list[str] = []
        patched = surya_compat_patches(notes)
        for n in notes:
            LOG.info("surya: %s", n)

        from surya.detection import DetectionPredictor
        from surya.recognition import RecognitionPredictor
        self.det = DetectionPredictor()
        # 0.13.x строится без аргументов; 0.17+ требует foundation_predictor
        import inspect
        init_params = list(inspect.signature(
            RecognitionPredictor.__init__).parameters)
        if "foundation_predictor" in init_params:
            from surya.foundation import FoundationPredictor
            self.rec = RecognitionPredictor(FoundationPredictor())
        else:
            self.rec = RecognitionPredictor()
        self.device = device
        self.patched = patched
        try:
            import surya  # noqa: F401
            from importlib.metadata import version as _ver
            self.version = _ver("surya-ocr")
        except Exception:
            self.version = "?"

    def read_page(self, img: Image.Image) -> list[dict]:
        """Страница → [{text, bbox, conf}] в порядке чтения (y, x)."""
        t0 = time.perf_counter()
        det_pred = self.det([img])
        t_det = time.perf_counter() - t0
        t1 = time.perf_counter()
        rec_pred = surya_call_rec(self.rec, [img], det_pred,
                                  det_predictor=self.det)
        t_rec = time.perf_counter() - t1
        STATE.det_s, STATE.rec_s = round(t_det, 2), round(t_rec, 2)

        raw = surya_rec_lines(rec_pred)
        # conf из объекта строк, если линейка отдаёт (0.13.1 обычно нет)
        page = (rec_pred[0] if isinstance(rec_pred, list) and rec_pred
                else rec_pred)
        lns = (getattr(page, "text_lines", None)
               or getattr(page, "lines", None) or [])
        confs = [_line_conf(ln) for ln in lns]

        out: list[dict] = []
        for i, (text, poly) in enumerate(raw):
            bbox = _poly_to_bbox(poly)
            if bbox is None:
                continue
            out.append({"text": text.strip(),
                        "bbox": bbox,
                        "conf": confs[i] if i < len(confs) else None})
        out.sort(key=lambda l: (l["bbox"][1], l["bbox"][0]))
        return out


# ──────────────────────────── TrOCRCross ─────────────────────────────────

# 5.2.0 (Problem 3, живой прогон 2026-11-10): комбинирующие диакритики и
# архаичные церковнославянские буквы — маркеры галлюцинаций TrOCR-cyr.
# Модель обучена на церковных книгах; на непонятном кропе (микрофильм,
# машинопись, бланк) она уверенно «читает» литургический текст
# («И҆ речѐ гдⷭ҇ь къ мѡѷсе́ю…» вместо «МИКРОФИЛЬМИРОВАНО…»), и это
# расхождение флагало 90% строк. ѣ/і/ъ — легитимная дореформенная
# орфография, их НЕ трогаем; ловим только церковнославянщину.
_CS_MARKS = re.compile("[\u0483-\u0489\u0300-\u036F]")  # титло, псили, ударения
_CS_ARCHAIC = re.compile("[ѡѵѧѫѩѿꙋⷬ-ⷿ]")  # изжи­тая азбука (без ѣіъ!)


def _cross_looks_hallucinated(text_b: str) -> bool:
    """Похоже ли второе чтение TrOCR на церковнославянскую галлюцинацию.

    Гейт для флага по расхождению: галлюцинированное мнение — не повод
    отправлять строку на ручную проверку (текст всё равно сохраняется
    в карточке — рецензент увидит его в поле text_b).
    """
    if not text_b:
        return False
    marks = len(_CS_MARKS.findall(text_b)) \
        + len(_CS_ARCHAIC.findall(text_b))
    if marks >= 2:
        return True
    n = max(1, len(text_b))
    # одиночный маркер на длинном тексте (ТrOCR иногда пишет ѳ→ѧ в
    # нормальном слове) — не галлюцинация; ловим только ПЛОТНЫЙ мусор
    return marks / n > 0.08


def _clamp01_exp(x: float) -> float:
    return round(min(1.0, max(0.0, 2.718 ** x)), 4)


def mean_token_conf(tok_row: list, lp_row: list,
                    eos, pad) -> float | None:
    """Уверенность одной последовательности по логверам её токенов.

    Чистая (без torch) функция — тестируется напрямую. eos/pad могут быть
    int, списком или None; спец-токены из среднего не считаем (модель
    «уверенно» повторяет pad до max_length — это не читаемость).
    """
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


class TrOCRCross:
    """Кросс-читатель строк: TrOCR-cyr (батчами, fp16 на GPU).

    Задача — не транскрипция, а второе мнение: расхождение с Surya
    (норм. Левенштейн) — главный сигнал очереди проверки (research:
    cross-CER согласие trocr-cyr 0,694 — лидер). Уверенность — средний
    logprob сгенерированных токенов (5.2.0: sequences_scores при
    greedy-декодировании transformers не заполняет — на живом прогоне
    2026-11-10 все 105 строк получили conf_b=None, и галлюцинации
    читателя ничем не фильтровались).
    """

    def __init__(self, model_id: str, device: str):
        import torch
        from transformers import TrOCRProcessor, VisionEncoderDecoderModel
        self.torch = torch
        self.processor = TrOCRProcessor.from_pretrained(model_id)
        model = VisionEncoderDecoderModel.from_pretrained(model_id)
        self.model = model.to(device).eval()
        if device.startswith("cuda"):
            self.model = self.model.half()
        self.device = device
        self.model_id = model_id

    def _seq_confidences(self, gen) -> list[float | None]:
        """Уверенность по каждой последовательности батча.

        Порядок попыток:
        1) gen.sequences_scores — если модель их отдала (beam search);
        2) расчёт из gen.scores: log_softmax логитов и выбор реального
           токена на каждом шаге → средний logprob → exp(). Это работает
           и при greedy (num_beams=1), и при beam.
        None — только если scores вообще нет (старый transformers).
        """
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
        # логверы ВЫБРАННЫХ токенов: (B, T) — весь расчёт на устройстве,
        # наружу — два .tolist() (512 значений, не 16×50k логитов)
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
                    gen = self.model.generate(
                        pv, max_length=256, num_beams=1,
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


# ─────────────────────────────── do_read ─────────────────────────────────

def _disagreement(a: str, b: str) -> float:
    try:
        from rapidfuzz.distance import Levenshtein as _Lev
        return float(_Lev.normalized_distance(a or "", b or ""))
    except Exception:
        import difflib
        if not a and not b:
            return 0.0
        return 1.0 - difflib.SequenceMatcher(
            None, a or "", b or "").ratio()


def _pick_cross_targets(lines: list[dict], mode: str, conf_min: float,
                        max_lines: int) -> list[int]:
    """Какие строки кросс-читать. all → всё (с потолком max_lines);
    low_conf → только неуверенные (conf None или < conf_min); off → ничего.

    Приоритет при переполнении: наименьшая уверенность; conf None (surya
    0.13.1 его не отдаёт) → как худший вариант → порядок страницы.
    """
    if mode == "off" or not lines:
        return []
    idx = range(len(lines))
    if mode == "low_conf":
        cand = [i for i in idx
                if lines[i].get("conf") is None
                or float(lines[i]["conf"]) < conf_min]
    else:  # all
        cand = list(idx)

    def _key(i: int):
        c = lines[i].get("conf")
        return (1.0 if c is None else float(c), i)
    cand = sorted(cand, key=_key)
    return sorted(cand[:max(1, max_lines)])


def do_read(image_b64: str, params: dict) -> dict:
    """Surya → (TrOCR кросс-чтение) → строки v3-формата."""
    if not CFG:
        init_env()
    R = CFG.get("reader", {})
    t0 = time.time()
    conf_min = float(params.get("conf_min", R.get("conf_min", 0.6)))
    disag_max = float(params.get("disag_max", R.get("disag_max", 0.30)))
    pad_y = float(params.get("pad_y", R.get("pad_y", 0.10)))
    pad_x = float(params.get("pad_x", R.get("pad_x", 0.02)))
    min_h = int(params.get("min_line_h", R.get("min_line_h", 25)))
    cross = R.get("cross", {}) or {}
    cross_mode = str(cross.get("mode", params.get("cross_mode", "all")))
    cross_conf_min = float(cross.get("conf_min", 0.85))
    cross_max = int(cross.get("max_lines", 80))
    cross_batch = int(cross.get("batch", 16))

    img = Image.open(io.BytesIO(base64.b64decode(image_b64))).convert("RGB")
    W, H = img.size

    engine: SuryaEngine | None = ENGINE
    if engine is None:
        return {"ok": False,
                "error": "движок Surya не загружен (см. /health, лог reader)"}
    b_lines = engine.read_page(img)

    # фильтр мусорных полос (v3-пороги) + порядок чтения (y, x) — как в v3:
    # детерминизм не зависит от порядка, в котором движок отдаёт строки
    kept = [ln for ln in b_lines
            if (ln["bbox"][3] - ln["bbox"][1]) >= min_h
            and (ln["bbox"][2] - ln["bbox"][0]) >= 8]
    kept.sort(key=lambda l: (l["bbox"][1], l["bbox"][0]))

    # ── кросс-чтение TrOCR-cyr ──
    cross: TrOCRCross | None = CROSS
    targets: list[int] = []
    if cross is not None and cross_mode != "off":
        targets = _pick_cross_targets(kept, cross_mode, cross_conf_min,
                                      cross_max)
    texts_b: dict[int, tuple[str, float | None]] = {}
    if targets:
        t1 = time.perf_counter()
        crops = []
        for i in targets:
            x1, y1, x2, y2 = kept[i]["bbox"]
            py = int((y2 - y1) * pad_y) + 2
            px = int((x2 - x1) * pad_x) + 2
            crops.append(img.crop((max(0, x1 - px), max(0, y1 - py),
                                   min(W, x2 + px), min(H, y2 + py))))
        for i, (tb, cb) in zip(targets, cross.read_crops(crops, cross_batch)):
            texts_b[i] = (tb, cb)
        LOG.info("кросс-чтение: %d строк за %.1f с",
                 len(targets), time.perf_counter() - t1)

    # ── сборка строк v3-формата ──
    # 5.2.0 (Problem 3): расхождение читателей флагает строку ТОЛЬКО при
    # надёжном втором мнении — TrOCR сам уверен (conf_b ≥ cross.conf_min)
    # И его текст не похож на церковнославянскую галлюцинацию. Живой прогон
    # 2026-11-10: без гейта 91/94 флага порождал мусорный TrOCR («И҆ речѐ
    # гдⷭ҇ь…» на заголовке «МИКРОФИЛЬМИРОВАНО…») — очередь проверки
    # превратилась в 90% страницы. conf_b=None (scores недоступны) —
    # мнение считаем ненадёжным: не флагаем, но text_b/disagreement в
    # карточке сохраняем для рецензента.
    lines_out: list[dict] = []
    for n, ln in enumerate(kept, 1):
        x1, y1, x2, y2 = ln["bbox"]
        text = ln["text"]
        conf = ln.get("conf")
        tb, cb = texts_b.get(n - 1, ("", None))
        dis = _disagreement(text, tb) if tb else None
        cross_sure = (cb is not None and cb >= cross_conf_min
                      and not _cross_looks_hallucinated(tb))
        reasons: list[str] = []
        if conf is not None and conf < conf_min:
            reasons.append(f"уверенность {conf:.2f} < {conf_min}")
        if dis is not None and dis > disag_max and cross_sure:
            reasons.append(f"расхождение читателей {dis:.2f} > {disag_max}")
        if not text.strip():
            reasons.append("пустое чтение")
        lines_out.append({
            "n": n, "bbox": [int(x1), int(y1), int(x2), int(y2)],
            "bbox_norm": [round(x1 / W, 5), round(y1 / H, 5),
                          round(x2 / W, 5), round(y2 / H, 5)],
            "text": text, "conf": conf,
            "text_b": tb,
            "conf_b": (round(cb, 4) if cb is not None else None),
            "disagreement": (round(dis, 4) if dis is not None else None),
            "seg_source": "surya-det",
            "flag": bool(reasons), "flag_reasons": reasons,
        })

    # качество снимка — как в v3 (laplacian, опционально)
    quality: dict = {}
    try:
        import cv2
        import numpy as np
        g = cv2.cvtColor(np.asarray(img), cv2.COLOR_RGB2GRAY)
        lap = float(cv2.Laplacian(g, cv2.CV_64F).var())
        quality = {"laplacian_var": round(lap, 1), "blur": bool(lap < 60)}
    except Exception:                                   # pragma: no cover
        pass
    if quality.get("blur"):
        for ln in lines_out:
            if not ln["flag"]:
                ln["flag"] = True
            if "смазанный снимок" not in ln["flag_reasons"]:
                ln["flag_reasons"].append("смазанный снимок")

    confs = [l["conf"] for l in lines_out if l["conf"] is not None]
    diss = [l["disagreement"] for l in lines_out
            if l["disagreement"] is not None]
    return {
        "ok": True,
        "page": {"width": W, "height": H, "quality": quality},
        "lines": lines_out,
        "meta": {
            "reader_a": f"surya-ocr {engine.version} (langs=ru)",
            "reader_b": (cross.model_id if cross is not None else None),
            "seg_source": "surya-det", "n_lines": len(lines_out),
            "avg_conf": (round(sum(confs) / len(confs), 4) if confs else None),
            "avg_disagreement": (round(sum(diss) / len(diss), 4)
                                 if diss else None),
            "elapsed_s": round(time.time() - t0, 2),
            "t_detect": STATE.det_s, "t_recognize": STATE.rec_s,
            "cross_mode": (cross_mode if cross is not None else "off"),
        },
    }


# ──────────────────────────────── FastAPI ────────────────────────────────

app = FastAPI(title="reader v4")

ENGINE: SuryaEngine | None = None
CROSS: TrOCRCross | None = None

_GPU_LOCK = threading.Lock()


class ReadIn(BaseModel):
    image_b64: str = ""
    params: dict = {}


@app.get("/health")
def health() -> dict:
    return {"ok": STATE.ready, "ready": STATE.ready,
            "error": STATE.error, "engine": STATE.engine,
            "cross_model": STATE.cross_model,
            "device": DEV, "vram_gb": _vram(),
            "t_load_s": STATE.t_load_s,
            "models": {"reader_a": STATE.engine,
                        "reader_b": STATE.cross_model or None}}


@app.post("/read")
def read(body: ReadIn) -> dict:
    if not STATE.ready:
        return {"ok": False, "error": "читатель ещё загружается"}
    try:
        with _GPU_LOCK:
            return do_read(body.image_b64, body.params or {})
    except Exception as e:                              # pragma: no cover
        LOG.exception("read failed")
        return {"ok": False, "error": f"{type(e).__name__}: {e}"}


# ───────────────────────────── load_models ───────────────────────────────

def load_models() -> None:
    """Crash-proof загрузка (K-BUG-4): любое исключение — честный STATE.error."""
    try:
        _load_models_inner()
    except Exception as e:
        STATE.error = f"{type(e).__name__}: {str(e)[:300]}"
        STATE.ready = True
        LOG.error("загрузка reader4 упала: %s", STATE.error)


def _load_models_inner() -> None:
    global ENGINE, CROSS
    t0 = time.time()
    if not CFG:
        init_env()
    r_cfg = CFG.get("reader", {})
    # Хотфикс 4.0.2 (инцидент 2026-11-09): после восстановления сессии
    # Kaggle из persistence у triton-бинарников (ptxas) пропадает exec-бит —
    # recognition падает «[Errno 13] Permission denied» на первой странице,
    # хотя детекция уже прошла. Чиним до создания движков.
    from ..deploy.envfix import ensure_triton_exec
    ensure_triton_exec()
    ENGINE = SuryaEngine(DEV)
    STATE.engine = f"surya-ocr {ENGINE.version} (langs=ru)"

    cross_cfg = r_cfg.get("cross", {}) or {}
    if cross_cfg.get("enabled", True):
        model_id = str(cross_cfg.get("model", TROCR_DEFAULT))
        try:
            CROSS = TrOCRCross(model_id, DEV)
            STATE.cross_model = model_id
        except Exception as e:  # noqa: BLE001
            LOG.warning("кросс-читатель %s недоступен (%s) — "
                        "работаем без второго мнения", model_id, e)
            CROSS = None
            STATE.cross_model = ""
    STATE.t_load_s = round(time.time() - t0, 1)
    STATE.vram_gb = _vram()
    STATE.ready = True
    LOG.info("reader4 готов за %.1f с, VRAM %.2f ГБ (surya=%s, cross=%s)",
             STATE.t_load_s, STATE.vram_gb, STATE.engine,
             STATE.cross_model or "нет")


# ─────────────────────────────── smoke ───────────────────────────────────

SMOKE_TEXT_LINES = ("ВЪ ДЕРЕВНѢ КОЗЛОВА", "ИВАНЪ ПЕТРОВЪ 45 ЛѢТЪ",
                    "МАРІЯ СИДОРОВА 38")


def _smoke_font(size: int = 30):
    """Шрифт для smoke-страницы с НАСТОЯЩИМ текстом.

    Горячий фикс 4.0.1 (инцидент 2026-11-09): раньше smoke рисовал полосы
    из прямоугольников — surya их не читал, smoke_reader.json выходил
    ok=true при n_lines=0 (слепой гейт). Цепочка: системный TTF (DejaVu на
    Kaggle/Ubuntu, Arial на Windows/macOS) → matplotlib (есть на Kaggle) →
    встроенный шрифт Pillow. Возвращает (font, source); font не None.

    Тяжёлых зависимостей нет — только PIL, уже импортирован модулем.
    """
    from PIL import ImageFont
    for p in ("/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
              "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
              "C:/Windows/Fonts/arialbd.ttf", "C:/Windows/Fonts/arial.ttf",
              "/System/Library/Fonts/Supplemental/Arial Bold.ttf",
              "/System/Library/Fonts/Supplemental/Arial.ttf"):
        try:
            return ImageFont.truetype(p, size), f"ttf:{os.path.basename(p)}"
        except Exception:
            continue
    try:                                   # Kaggle: matplotlib из коробки
        import matplotlib.font_manager as fm
        for f in fm.fontManager.ttflist:
            if f.name == "DejaVu Sans":
                return ImageFont.truetype(f.fname, size), "matplotlib:DejaVu"
    except Exception:
        pass
    try:
        return ImageFont.load_default(size), "pillow:default"
    except TypeError:                      # Pillow <10.1 — без size
        return ImageFont.load_default(), "pillow:bitmap"


def smoke() -> None:
    """Этап 0: загрузка + чтение печатной страницы → smoke_reader.json.

    4.0.1: рисуем настоящий текст (не полосы) и требуем n_lines ≥ 1:
    ок=true только если хоть одна строка реально прочитана.
    """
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
        "component": "reader4 (GPU 1)",
        "ok": ok,
        **({"error": error} if error else {}),
        "load_s": STATE.t_load_s,
        "read_s": round(time.time() - t0, 2),
        "n_lines": n_lines,
        "seg_source": "surya-det",
        "engine": STATE.engine,
        "reader_b": STATE.cross_model or None,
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