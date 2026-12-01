"""Reader (GPU 1): CRNN-CTC A + manuscript-ocr B. FastAPI /read /health.

Перенос из kaggle_htr_v2_1_fix2.ipynb (ячейка 5). Логика 1:1; тяжёлые
зависимости (torch, manuscript, cv2) — ЛЕНИВО (внутри классов/функций).

Запуск (см. deploy/runner.py):
    CUDA_VISIBLE_DEVICES=1 READER_PORT=9002 python -m fsbooks_kaggle.services.reader

/read принимает {"image_b64": …, "params": {…}} и возвращает:
    {"ok": True, "page": {...}, "lines": [...], "meta": {...}}
"""
from __future__ import annotations

import base64
import io
import json
import logging
import os
import sys
import tempfile
import threading
import time
from pathlib import Path
from typing import Any

from fastapi import FastAPI
from PIL import Image
from pydantic import BaseModel

from .reader_logic import (
    _merge_fragments,
    _split_oversized,
    _walk_fragments,
    _y_overlap,
    hpp_lines,
)

LOG = logging.getLogger("reader")
logging.basicConfig(level=logging.INFO,
                    format="%(asctime)s %(levelname)s reader: %(message)s")


# ─────────────────── state + lazy config (не на импорте) ──────────────────

class _State:
    ready: bool = False
    error: str = ""
    reader_b: bool = False
    t_load_s: float = 0.0
    vram_gb: float = 0.0


STATE = _State()

READER_A: Any = None
READER_B: Any = None
DEV: str = "cpu"
CFG: dict = {}


def init_env():
    """Прочитать CFG/DEV из env. Вызывается в startup/import guard."""
    global CFG, DEV
    CFG = json.loads(os.environ.get("READER_CFG", "{}"))
    device_pref = CFG.get("reader", {}).get("device", "cuda")
    try:
        import torch  # lazy, только при инициализации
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


# ───────────────────────────── CRNN (lazy torch) ──────────────────────────

class ReaderA:
    """CRNN-CTC «russian»: грузим best_model.pt + symbols.txt напрямую.

    Тяжёлые импорты (torch, torchvision) — в __init__. На импорте модуля нет.
    """

    def __init__(self, model_dir: str, device: str):
        from pathlib import Path

        import torch
        import torchvision.transforms as T

        mdir = Path(model_dir)
        # symbols.txt: KALDI ("sym idx") или одна строка = один символ.
        # Пробел — легитимный символ, split() его съест -> rsplit(" ", 1).
        lines = [ln.rstrip("\r")
                 for ln in (mdir / "symbols.txt").read_text(
                     encoding="utf-8").split("\n")]
        kaldi = False
        for ln in lines:
            if not ln.strip():
                continue
            t = ln.rsplit(" ", 1)
            if len(t) == 2 and t[1].isdigit() and t[0]:
                kaldi = True
            break
        syms: list[str] = []
        if kaldi:
            for ln in lines:
                t = ln.rsplit(" ", 1)
                if len(t) == 2 and t[1].isdigit():
                    syms.append(t[0])
        else:
            syms = [ln for ln in lines if ln]
        if syms and syms[0] in ("<ctc>", ""):
            syms = syms[1:]
        self.idx2char: dict[int, str] = {i + 1: c for i, c in enumerate(syms)}
        self.idx2char[0] = ""
        for i, c in list(self.idx2char.items()):
            if c in ("<space>", "<s>", "␣"):
                self.idx2char[i] = " "

        ckpt_path = mdir / "best_model.pt"
        try:
            ckpt = torch.load(ckpt_path, map_location="cpu", weights_only=False)
        except TypeError:                               # pragma: no cover
            ckpt = torch.load(ckpt_path, map_location="cpu")
        if isinstance(ckpt, dict) and "idx2char" in ckpt:
            self.idx2char = {int(k): v for k, v in ckpt["idx2char"].items()}
            for i, c in list(self.idx2char.items()):
                if c in ("<space>", "<s>", "␣"):
                    self.idx2char[i] = " "

        sd = (ckpt.get("model_state_dict") if isinstance(ckpt, dict) else None)
        if sd is None and isinstance(ckpt, dict):
            sd = ckpt.get("state_dict")
        if sd is None:
            sd = ckpt if isinstance(ckpt, dict) else None
        num_classes = int(sd["fc.weight"].shape[0])

        self.model = _CRNN(num_classes=num_classes).to(device)
        self.model.load_state_dict(sd, strict=True)
        self.model.eval()
        self.device = device
        self.tf = T.Compose([T.ToTensor(), T.Normalize([0.5], [0.5])])
        LOG.info("ReaderA: %d классов, %d символов, устройство %s",
                 num_classes, len(self.idx2char), device)

    def transcribe(self, pil_line: Image.Image) -> tuple[str, float]:
        import torch
        g = pil_line.convert("L")
        w = max(8, int(round(128 * g.width / max(1, g.height))))
        g = g.resize((w, 128), Image.LANCZOS)
        x = self.tf(g).unsqueeze(0).to(self.device)
        with torch.no_grad():
            lp = self.model(x)
        probs = lp.exp()
        idx = probs.argmax(2).squeeze(1).cpu().numpy()
        chars: list[str] = []
        confs: list[float] = []
        prev = -1
        for t, k in enumerate(idx):
            if k != 0 and k != prev:
                ch = self.idx2char.get(int(k), "")
                if ch:
                    chars.append(ch)
                    confs.append(float(probs[t, 0, k]))
            prev = k
        text = "".join(chars)
        return text, (sum(confs) / len(confs) if confs else 0.0)


def _CRNN(num_classes: int = 247):
    """Архитектура из model_config.json (lazy torch.nn)."""
    import torch.nn as nn
    img_height = 128
    num_channels = 1
    cnn_filters = (12, 24, 48, 48)
    cnn_poolsize = (2, 2, 0, 2)
    rnn_hidden = 256
    rnn_layers = 3
    dropout = 0.5

    layers: list = []
    in_ch = num_channels
    for i, out_ch in enumerate(cnn_filters):
        layers += [nn.Conv2d(in_ch, out_ch, 3, padding=1),
                   nn.BatchNorm2d(out_ch), nn.LeakyReLU(0.2, inplace=True)]
        if cnn_poolsize[i] > 0:
            layers.append(nn.MaxPool2d(2, 2))
        in_ch = out_ch
    num_pools = sum(1 for p in cnn_poolsize if p > 0)

    class CRNN(nn.Module):
        def __init__(self):
            super().__init__()
            self.cnn = nn.Sequential(*layers)
            self.rnn = nn.LSTM(
                input_size=cnn_filters[-1] * (img_height // 2 ** num_pools),
                hidden_size=rnn_hidden, num_layers=rnn_layers,
                dropout=dropout if rnn_layers > 1 else 0,
                bidirectional=True, batch_first=False)
            self.lin_dropout = nn.Dropout(dropout)
            self.fc = nn.Linear(rnn_hidden * 2, num_classes)

        def forward(self, x):
            import torch
            conv = self.cnn(x)
            b, c, h, w = conv.size()
            conv = conv.permute(3, 0, 1, 2).reshape(w, b, c * h)
            out, _ = self.rnn(conv)
            out = self.lin_dropout(out)
            return torch.nn.functional.log_softmax(self.fc(out), dim=2)

    return CRNN()


# ───────────────────────────── ReaderB (lazy) ─────────────────────────────

class ReaderB:
    """manuscript-ocr (EAST + TRBA). Импорт — внутри __init__."""

    def __init__(self, device: str):
        from manuscript import Pipeline
        from manuscript.detectors import EAST
        from manuscript.recognizers import TRBA
        try:
            self.pipe = Pipeline(detector=EAST(device=device),
                                  recognizer=TRBA(device=device))
            self.device = device
        except Exception as e:                          # pragma: no cover
            if device != "cpu":
                LOG.warning("ReaderB не встал на %s (%s) — пробую cpu",
                            device, e)
                self.pipe = Pipeline(detector=EAST(device="cpu"),
                                      recognizer=TRBA(device="cpu"))
                self.device = "cpu"
            else:
                raise

    def read_page(self, pil: Image.Image) -> list[dict]:
        with tempfile.NamedTemporaryFile(suffix=".png", delete=False) as tf:
            pil.save(tf, "PNG")
            path = tf.name
        try:
            res = self.pipe.predict(path)
            page = res.get("page") if isinstance(res, dict) else res
            frags: list[dict] = []
            _walk_fragments(page if page is not None else res, frags)
            lines = _merge_fragments(frags)
            if lines:
                LOG.info("ReaderB: %d фрагментов → %d строк (%s)",
                         len(frags), len(lines), self.device)
            return lines
        except Exception as e:                          # pragma: no cover
            LOG.warning("ReaderB.predict упал: %s", e)
            return []
        finally:
            try:
                os.unlink(path)
            except Exception:
                pass


# ─────────────────────────────── do_read ─────────────────────────────────

def _disagreement(a: str, b: str) -> float:             # pragma: no cover
    try:
        from rapidfuzz.distance import Levenshtein as _Lev
        return float(_Lev.normalized_distance(a or "", b or ""))
    except Exception:
        import difflib
        if not a and not b:
            return 0.0
        return 1.0 - difflib.SequenceMatcher(None, a or "", b or "").ratio()


def do_read(image_b64: str, params: dict) -> dict:
    """Читатель A + B: сегментация (EAST→HPP) + два чтения."""
    if not CFG:
        init_env()
    R = CFG.get("reader", {})
    t0 = time.time()
    conf_min = float(params.get("conf_min", R.get("conf_min", 0.6)))
    disag_max = float(params.get("disag_max", R.get("disag_max", 0.30)))
    pad_y = float(params.get("pad_y", R.get("pad_y", 0.10)))
    pad_x = float(params.get("pad_x", R.get("pad_x", 0.02)))
    min_h = int(params.get("min_line_h", R.get("min_line_h", 25)))
    min_east = int(params.get("min_lines_east", R.get("min_lines_east", 3)))

    img = Image.open(io.BytesIO(base64.b64decode(image_b64))).convert("RGB")
    W, H = img.size

    b_lines: list[dict] = []
    seg_source = "hpp"
    if READER_B is not None:
        b_lines = READER_B.read_page(img)
        seg_source = "east" if b_lines else "hpp"
    if len(b_lines) < min_east:
        added = 0
        for ln in hpp_lines(img, min_h=min_h):
            if not any(_y_overlap(ln["bbox"], b["bbox"]) > 0.5
                       for b in b_lines):
                b_lines.append(ln)
                added += 1
        if added and seg_source == "east":
            seg_source = "east+hpp"
    b_lines = _split_oversized(b_lines, img)
    b_lines.sort(key=lambda l: (l["bbox"][1], l["bbox"][0]))

    kept = [ln for ln in b_lines
            if (ln["bbox"][3] - ln["bbox"][1]) >= min_h
            and (ln["bbox"][2] - ln["bbox"][0]) >= 8]
    lines_out: list[dict] = []
    for n, ln in enumerate(kept, 1):
        x1, y1, x2, y2 = ln["bbox"]
        py = int((y2 - y1) * pad_y) + 2
        px = int((x2 - x1) * pad_x) + 2
        crop = img.crop((max(0, x1 - px), max(0, y1 - py),
                          min(W, x2 + px), min(H, y2 + py)))
        text, conf = READER_A.transcribe(crop)
        text_b = (ln.get("text") or "").strip()
        conf_b = ln.get("conf")
        # FS-BUG-017: TRBA лучше на FamilySearch-сканах (числа, месяцы,
        # имена: Iюль, Ѳеофиль, Гоаннъ). Основной чтец - TRBA.
        if R.get("prefer_reader_b", True) and text_b:
            text, text_b = text_b, text
            conf, conf_b = (conf_b if conf_b is not None
                             else (conf or 0.0)), conf
        dis = _disagreement(text, text_b) if text_b else None
        reasons: list[str] = []
        if conf < conf_min:
            reasons.append(f"уверенность {conf:.2f} < {conf_min}")
        if dis is not None and dis > disag_max:
            reasons.append(f"расхождение читателей {dis:.2f} > {disag_max}")
        if not text.strip():
            reasons.append("пустое чтение")
        lines_out.append({
            "n": n, "bbox": [int(x1), int(y1), int(x2), int(y2)],
            "bbox_norm": [round(x1 / W, 5), round(y1 / H, 5),
                          round(x2 / W, 5), round(y2 / H, 5)],
            "text": text, "conf": round(conf, 4),
            "text_b": text_b,
            "conf_b": (round(conf_b, 4) if conf_b is not None else None),
            "disagreement": (round(dis, 4) if dis is not None else None),
            "seg_source": seg_source,
            "flag": bool(reasons), "flag_reasons": reasons,
        })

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

    confs = [l["conf"] for l in lines_out]
    diss = [l["disagreement"] for l in lines_out
            if l["disagreement"] is not None]
    return {
        "ok": True,
        "page": {"width": W, "height": H, "quality": quality},
        "lines": lines_out,
        "meta": {
            "reader_a": "achimrabus/crnn-ctc-russian",
            "reader_b": ("manuscript-ocr (EAST+TRBA)"
                          if READER_B is not None else None),
            "seg_source": seg_source, "n_lines": len(lines_out),
            "avg_conf": (round(sum(confs) / len(confs), 4) if confs else None),
            "avg_disagreement": (round(sum(diss) / len(diss), 4)
                                  if diss else None),
            "elapsed_s": round(time.time() - t0, 2),
        },
    }


# ──────────────────────────────── FastAPI ─────────────────────────────────

app = FastAPI(title="reader v3")


class ReadIn(BaseModel):
    image_b64: str = ""
    params: dict = {}


_GPU_LOCK = threading.Lock()


@app.get("/health")
def health() -> dict:
    return {"ok": STATE.ready, "ready": STATE.ready,
            "error": STATE.error, "reader_b": STATE.reader_b,
            "device": DEV, "vram_gb": _vram(),
            "models": {"reader_a": "achimrabus/crnn-ctc-russian",
                        "reader_b": STATE.reader_b}}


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


# ───────────────────────────── load_models ────────────────────────────────

def load_models() -> None:
    global READER_A, READER_B
    t0 = time.time()
    # K-BUG-4 (аудит 2026-11-07): раньше исключение (сеть при скачивании
    # весов, битный файл, ImportError) убивало фоновый поток молча —
    # STATE.ready оставался False навсегда, /read отвечал «загружается»,
    # runner крутил health-wait все 1800 с. Теперь — честный STATE.error.
    try:
        _load_models_inner()
    except Exception as e:
        STATE.error = f"{type(e).__name__}: {str(e)[:300]}"
        STATE.ready = True
        LOG.error("загрузка reader упала: %s", STATE.error)


def _load_models_inner() -> None:
    from pathlib import Path
    global READER_A, READER_B
    t0 = time.time()
    if not CFG:
        init_env()
    r_cfg = CFG.get("reader", {})
    model_dir = (r_cfg.get("model_dir")
                  or str(_default_model_dir()))
    _ensure_crnn_weights(Path(model_dir), r_cfg.get("hf_repo",
                        "achimrabus/crnn-ctc-russian"))
    READER_A = ReaderA(model_dir, DEV)
    if r_cfg.get("reader_b", True):
        try:
            READER_B = ReaderB(DEV)
            STATE.reader_b = True
        except Exception as e:                          # pragma: no cover
            LOG.warning("ReaderB недоступен (%s) — работаем с HPP", e)
            STATE.reader_b = False
    STATE.t_load_s = round(time.time() - t0, 1)
    STATE.vram_gb = _vram()
    STATE.ready = True
    LOG.info("готов за %.1f с, VRAM %.2f ГБ",
             STATE.t_load_s, STATE.vram_gb)


def _ensure_crnn_weights(mdir: Path, hf_repo: str) -> None:
    """Скачать best_model.pt/symbols.txt/model_config.json,
    если их нет. Идемпотентно. Пишет в /kaggle/working/models/."""
    mdir.mkdir(parents=True, exist_ok=True)
    needed = ["best_model.pt", "symbols.txt", "model_config.json"]
    missing = [f for f in needed if not (mdir / f).exists()]
    if not missing:
        return
    try:
        from huggingface_hub import hf_hub_download
    except Exception as e:                     # pragma: no cover
        LOG.warning("huggingface_hub нет (%s) — веса CRNN не скачаны", e)
        return
    LOG.info("скачиваю CRNN веса %s -> %s", hf_repo, mdir)
    for f in missing:
        p = hf_hub_download(repo_id=hf_repo, filename=f,
                             local_dir=str(mdir))
        LOG.info("  + %s", p)


def _default_model_dir():
    from pathlib import Path
    return Path(os.environ.get("FSBOOKS_KAGGLE_WORK", "/kaggle/working")) \
        / "models" / "crnn-ctc-russian"


# ─────────────────────────────── smoke ────────────────────────────────────

def smoke() -> None:
    """Этап 0: загрузка + чтение синтетической полосы → smoke_reader.json."""
    from pathlib import Path
    load_models()
    img = Image.new("RGB", (640, 300), (252, 250, 246))
    from PIL import ImageDraw
    d = ImageDraw.Draw(img)
    for y0 in (40, 140, 240):
        for x in range(30, 610, 14):
            d.rectangle([x, y0, x + 8, y0 + 26], fill=(20, 20, 20))
    buf = io.BytesIO()
    img.save(buf, "PNG")
    b64 = base64.b64encode(buf.getvalue()).decode()
    t0 = time.time()
    res = do_read(b64, {})
    out = {
        "component": "reader (GPU 1)",
        "ok": bool(res.get("ok")),
        "load_s": STATE.t_load_s,
        "read_s": round(time.time() - t0, 2),
        "n_lines": res["meta"]["n_lines"],
        "seg_source": res["meta"]["seg_source"],
        "reader_b": STATE.reader_b,
        "vram_gb": _vram(),
        "sample": res["lines"][0] if res["lines"] else None,
    }
    out_dir = Path(os.environ.get("SMOKE_OUT", "/kaggle/working"))
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "smoke_reader.json").write_text(
        json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8")
    print(json.dumps(out, ensure_ascii=False, indent=1))




# ─────────────────────────────── startup ──────────────────────────────────
# В проде (python -m fsbooks_kaggle.services.reader) uvicorn поднимает сервис,
# а этот startup-поток в фоне грузит модели. Без него /read вечно вернёт
# «читатель ещё загружается».
# В тестах TestClient(app) БЕЗ `with` не запускает startup — characterization
# работает без torch/manuscript.

@app.on_event("startup")
def _startup():
    import threading
    threading.Thread(target=load_models, daemon=True).start()

if __name__ == "__main__":
    if "--smoke" in sys.argv:
        smoke()
    else:
        import uvicorn
        port = int(os.environ.get("READER_PORT", "9002"))
        uvicorn.run(app, host="127.0.0.1", port=port, log_level="warning")