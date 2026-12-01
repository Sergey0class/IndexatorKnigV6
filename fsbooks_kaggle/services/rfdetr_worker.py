# -*- coding: utf-8 -*-
"""Воркер RF-DETR для reader v6: ИЗОЛИРОВАННЫЙ процесс со своей средой
(Е2 реестра; боевой код прогона K1, 51 страница — без изменений логики).

Почему отдельный процесс: rfdetr 1.9.4 требует transformers >= 5.1
(BackboneConfigMixin — в 4.57.6 его нет, проверено в песочнице, генерация 11),
а главное ядро K1 (surya 0.13.1 + kansa + TrOCR) живёт на transformers 4.57.6.
Воркер запускается с PYTHONUSERBASE=<rfdetr_env> (transformers 5.x + rfdetr
--no-deps + timm/pytorch-lightning/supervision), torch/torchvision — системные
образа Kaggle (они спарены). Паттерн загрузки — из демо Rahvusarhiiv/
ArchXAI_HTR_Demo (pipeline.py), проверен в песочнице: rfdetr_sandbox_test.py
(генерация 11) и итерация 2 (E1).

Repo_id (Е1, итерация 2): старый `Kansallisarkisto/rfdetr-textline-
textregion-detection` ПЕРЕИМЕНОВАН и отдаёт 404; действующий
`Kansallisarkisto/rfdetr_textline_textregion_detection_model`, файл
`rfdetr_text_seg_model_202510.pth` (129 МБ). Качаем по новому repo_id, старый
оставлен как fallback (вдруг переименуют обратно). Чекпоинт живёт в HF-кэше
/kaggle/working/hf_cache_rfdetr — переживает рестарт сессии (Persistence);
порча (0 байт / битый torch.load) лечится wipe + перекачкой.

Протокол (stdout = ТОЛЬКО JSON-ответы, по одному в строке; прогресс — в stderr):
  воркер →  {"ready": true, "versions": {...}, "device": ...}   после загрузки
  клиент →  {"id": ..., "img": "<png-путь>", "max_size": 1152, "threshold": 0.25}
  воркер →  {"id": ..., "ok": true, "lines": [[x1,y1,x2,y2,conf], ...],
             "regions": [[x1,y1,x2,y2,conf], ...],   # v6.1 P1-6: cid==1
             "regions_n": N, "infer_s": t, "vram_gb": v}
  клиент →  {"cmd": "quit"}  — завершение
Боксы возвращаются в координатах ВХОДА (img-файла): внутри воркер режет до
max_size (демо-тюнинг 1152), предсказывает, делит координаты на scale.
class_id смещены на +1 (0 = фон): 1 = text_region, >= 2 = text_line —
воркер отдаёт строки (cid >= 2) и, начиная с v6.1 (P1-6), БОКСЫ РЕГИОНОВ
(cid == 1): раньше они выбрасывались и сохранялось только количество,
хотя text_region — готовая подсказка «на странице есть колонки»
(читатель использует её как ПРИЗНАК, не как схему раскладки).
"""
from __future__ import annotations

import json
import os
import shutil
import sys
import time
from pathlib import Path

# кандидаты (repo_id, filename): новый действует (E1, итерация 2), старый 404
REPO_CHAIN = [
    ("Kansallisarkisto/rfdetr_textline_textregion_detection_model",
     "rfdetr_text_seg_model_202510.pth"),
    ("Kansallisarkisto/rfdetr-textline-textregion-detection",
     "rfdetr_text_seg_model_202510.pth"),
]
MAX_SIZE = 1152      # демо-тюнинг Kansallisarkisto; лучший баланс (ген. 11)
THRESHOLD = 0.25     # как в демо ArchXAI_HTR_Demo


def log(*a) -> None:
    print(*a, file=sys.stderr, flush=True)


def _hf_cache_dir(repo: str) -> Path:
    base = os.environ.get("HF_HUB_CACHE") or os.path.join(
        os.environ.get("HF_HOME", os.path.expanduser("~/.cache/huggingface")),
        "hub")
    return Path(base) / ("models--" + repo.replace("/", "--"))


def _wipe(repo: str) -> None:
    shutil.rmtree(_hf_cache_dir(repo), ignore_errors=True)
    log(f"  кэш {repo} вычищен")


def download_weights() -> tuple[Path, str]:
    """Чекпоинт с ретраем: датасет → цепочка repo_id + лечение кэша.

    v6.1.2 (K-DISK): сначала env RFDETR_LOCAL_PTH — путь к .pth из
    приватного датасета fsbooks-assets (reader_kansa прокидывает его
    воркеру). Нет env / файла — качаем с HF, как в v6.1.1.
    """
    from huggingface_hub import hf_hub_download
    local = os.environ.get("RFDETR_LOCAL_PTH", "")
    if local:
        p = Path(local)
        if p.is_file() and p.stat().st_size > 0:
            log(f"чекпоинт из датасета (без скачивания): {p}")
            return p, "dataset"
        log(f"! RFDETR_LOCAL_PTH={local} недоступен — качаю с HF")
    last_err: Exception | None = None
    for repo, fn in REPO_CHAIN:
        for attempt in (1, 2):  # 1 — как есть/скачать, 2 — после wipe
            try:
                p = Path(hf_hub_download(repo_id=repo, filename=fn))
                if p.stat().st_size == 0:
                    raise ValueError(f"пустой файл (0 байт): {p}")
                return p, repo
            except Exception as e:  # noqa: BLE001
                last_err = e
                log(f"  ! {repo}/{fn} (попытка {attempt}): "
                    f"{type(e).__name__}: {e}")
                _wipe(repo)  # порча/404 → чистим и пробуем дальше
    raise RuntimeError(f"чекпоинт rfdetr недоступен: {last_err!r}. "
                       "Проверь Internet=ON; читатель продолжит без rfdetr "
                       "(деградация до чистого surya).")


def load_model():
    """Загрузка RFDETRSegPreview (.pth) — паттерн демо ArchXAI_HTR_Demo."""
    import torch  # noqa: F401  (системный torch образа, спарен с torchvision)
    from rfdetr import RFDETRSegPreview
    pth, repo = download_weights()
    log(f"чекпоинт: {pth} ({pth.stat().st_size / 2**20:.0f} МБ, {repo})")
    device = "cuda" if torch.cuda.is_available() else "cpu"
    t0 = time.time()
    model = RFDETRSegPreview(pretrain_weights=str(pth), device=device)
    try:
        model.optimize_for_inference(compile=False)
    except Exception as e:  # noqa: BLE001
        log(f"  optimize_for_inference пропущен: {type(e).__name__}")
    try:
        log(f"  model.resolution = {getattr(model, 'resolution', '?')}")
    except Exception:  # noqa: BLE001
        pass
    log(f"модель на {device} за {time.time() - t0:.0f} с")
    return model, device


def resize_like_demo(img_np, max_size: int):
    """Как в демо: cv2.INTER_LINEAR до max(h,w)<=max_size; возвращает
    (resized, scale) — координаты предсказаний делятся на scale."""
    import cv2
    h, w = img_np.shape[:2]
    scale = min(1.0, max_size / max(h, w))
    if scale < 1.0:
        resized = cv2.resize(img_np, (max(1, round(w * scale)),
                                      max(1, round(h * scale))),
                             interpolation=cv2.INTER_LINEAR)
    else:
        resized, scale = img_np, 1.0
    return resized, scale


def handle(req: dict, model) -> dict:
    import numpy as np
    import torch
    from PIL import Image
    t0 = time.time()
    img_path = req["img"]
    max_size = int(req.get("max_size", MAX_SIZE))
    thr = float(req.get("threshold", THRESHOLD))
    img = Image.open(img_path).convert("RGB")   # RGB — не cv2.imread (BGR!)
    img_np = np.asarray(img)
    resized, scale = resize_like_demo(img_np, max_size)
    tens = torch.from_numpy(resized).permute(2, 0, 1).float().div(255.0)
    # CPU-тензор передаётся как есть: rfdetr.predict сам переносит его на
    # устройство модели (докстринг 1.9.4: «A CPU tensor image is pinned
    # before its transfer to a CUDA-device model») — паттерн ген. 11
    with torch.no_grad():
        dets = model.predict(tens, threshold=thr)
    cid = np.asarray(getattr(dets, "class_id", None)
                     if getattr(dets, "class_id", None) is not None else [],
                     dtype=int)
    conf = np.asarray(getattr(dets, "confidence", None)
                      if getattr(dets, "confidence", None) is not None else [],
                     dtype=float)
    xyxy = np.asarray(getattr(dets, "xyxy", None)
                      if getattr(dets, "xyxy", None) is not None else [],
                      dtype=float).reshape(-1, 4)
    lines = [[float(xyxy[i][0] / scale), float(xyxy[i][1] / scale),
              float(xyxy[i][2] / scale), float(xyxy[i][3] / scale),
              round(float(conf[i]), 4)]
             for i in range(len(cid)) if cid[i] >= 2]
    # v6.1 (P1-6): регионы (cid==1) — не только счётчиком, но и боксами
    regions = [[float(xyxy[i][0] / scale), float(xyxy[i][1] / scale),
                float(xyxy[i][2] / scale), float(xyxy[i][3] / scale),
                round(float(conf[i]), 4)]
               for i in range(len(cid)) if cid[i] == 1]
    regions_n = len(regions)
    vram = None
    try:
        if torch.cuda.is_available():
            vram = round(torch.cuda.max_memory_allocated() / 2**30, 2)
    except Exception:  # noqa: BLE001
        pass
    return {"id": req.get("id"), "ok": True, "lines": lines,
            "regions": regions, "regions_n": regions_n,
            "infer_s": round(time.time() - t0, 2), "vram_gb": vram}


def main() -> None:
    versions = {}
    try:
        import torch
        import transformers
        versions = {"torch": torch.__version__,
                    "transformers": transformers.__version__,
                    "cuda": torch.cuda.is_available()}
    except Exception as e:  # noqa: BLE001
        print(json.dumps({"ready": False,
                          "error": f"импорт стека: {type(e).__name__}: {e}"}),
              flush=True)
        sys.exit(1)
    try:
        model, device = load_model()
    except Exception as e:  # noqa: BLE001
        print(json.dumps({"ready": False, "error": f"{type(e).__name__}: {e}"}),
              flush=True)
        sys.exit(1)
    print(json.dumps({"ready": True, "versions": versions,
                      "device": device}), flush=True)
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            req = json.loads(line)
        except Exception as e:  # noqa: BLE001
            print(json.dumps({"ok": False, "error": f"bad json: {e}"}),
                  flush=True)
            continue
        if req.get("cmd") == "quit":
            break
        try:
            resp = handle(req, model)
        except Exception as e:  # noqa: BLE001
            log(f"  ! запрос {req.get('id')} упал: {type(e).__name__}: {e}")
            resp = {"id": req.get("id"), "ok": False,
                    "error": f"{type(e).__name__}: {e}"}
        print(json.dumps(resp), flush=True)


if __name__ == "__main__":
    main()