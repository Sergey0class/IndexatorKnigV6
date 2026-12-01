# -*- coding: utf-8 -*-
"""Чистые функции сегментации строк (без torch/cv2/manuscript).

Перенос из kaggle_htr_v2_1_fix2.ipynb (ячейка 5). Логика 1:1, тесты —
tests/kaggle/test_reader_logic.py.

cv2 — опционален: если import cv2 упал, hpp_lines возвращает []. В проде
cv2 есть (opencv-python-headless ставится в ноутбуке).
"""
from __future__ import annotations

import logging
from typing import Any

log = logging.getLogger("fsbooks_kaggle.reader_logic")

try:
    import cv2
except Exception:                                       # pragma: no cover
    cv2 = None


# ─────────────────────────── _walk_fragments ────────────────────────────

def _walk_fragments(node, out, seen=None, max_depth=64,
                    parent_poly=None):
    """FS-BUG-015/016: обход дерева manuscript-ocr.
    seen + max_depth защищают от циклов; parent_poly переносит polygon
    с Line на TextSpan (text и polygon на разных уровнях)."""
    if seen is None:
        seen = set()
    if max_depth <= 0:
        return
    nid = id(node)
    if nid in seen:
        return
    seen.add(nid)

    if isinstance(node, dict):
        it = list(node.items())
        get = lambda k: node.get(k)
    elif isinstance(node, (list, tuple)):
        it = [(None, v) for v in node]
        get = lambda k: None
    elif hasattr(node, "__dict__"):
        it = list(vars(node).items())
        get = lambda k, n=node: getattr(n, k, None)
    else:
        return

    txt = get("text")
    poly = get("polygon") or get("bbox")
    if isinstance(txt, str) and txt.strip():
        eff = poly if poly is not None else parent_poly
        if eff is not None:
            c = get("recognition_confidence")
            out.append({"text": txt, "poly": eff,
                        "conf": float(c) if c is not None else None})
            return
    next_poly = poly if poly is not None else parent_poly
    for _k, v in it:
        if isinstance(v, str) or v is None or isinstance(v, (int, float, bool)):
            continue
        if isinstance(v, (dict, list, tuple)) or hasattr(v, "__dict__"):
            _walk_fragments(v, out, seen, max_depth - 1, next_poly)
# ─────────────────────────── _poly_to_bbox ──────────────────────────────

def _poly_to_bbox(poly: Any) -> list[float] | None:
    """Полигон ([[x,y], ...]) или bbox ([x1,y1,x2,y2]) → [x1,y1,x2,y2].

    Без numpy: это арифметика над точками, numpy нужен только в hpp_lines
    (где cv2 + reshape). На Kaggle numpy есть, но локально/в dev его нет —
    держим функцию без тяжёлых зависимостей.
    """
    try:
        if not poly:
            return None
        pts = list(poly)
        if not pts:
            return None
        # flat list чисел: [x1, y1, x2, y2, x3, y3, x4, y4]
        if all(isinstance(x, (int, float)) for x in pts):
            if len(pts) < 4 or len(pts) % 2 != 0:
                return None
            xs = [float(pts[i]) for i in range(0, len(pts), 2)]
            ys = [float(pts[i]) for i in range(1, len(pts), 2)]
        else:
            # список точек [[x, y], ...]
            xs = [float(p[0]) for p in pts]
            ys = [float(p[1]) for p in pts]
        return [min(xs), min(ys), max(xs), max(ys)]
    except Exception:
        return None


# ─────────────────────────── _split_by_columns ───────────────────────────

def _split_by_columns(parts: list[dict], page_w: float) -> list[list[dict]]:
    """K-QUALITY-001: y-полоса → отдельные строки по КОЛОНКАМ.

    В таблицах (исповедки/ревизии/метрики) фрагменты одной y-полосы могут
    относиться к разным колонкам; раньше они склеивались. Режем по большому
    горизонтальному разрыву.
    """
    parts = sorted(parts, key=lambda p: p["bbox"][0])
    if len(parts) < 2:
        return [parts]
    heights = sorted(p["bbox"][3] - p["bbox"][1] for p in parts)
    med_h = heights[len(heights) // 2] or 1.0
    gap_min = max(40.0, 0.045 * page_w, 2.0 * med_h)
    cols: list[list[dict]] = []
    cur = [parts[0]]
    for prev, p in zip(parts, parts[1:]):
        if p["bbox"][0] - prev["bbox"][2] > gap_min:
            cols.append(cur)
            cur = [p]
        else:
            cur.append(p)
    cols.append(cur)
    return cols


# ─────────────────────────── _merge_fragments ───────────────────────────

def _merge_fragments(frags: list[dict]) -> list[dict]:
    """Фрагменты (слова/спаны) → строки: y-полосы → колонки → сортировка."""
    items: list[dict] = []
    for f in frags:
        bb = _poly_to_bbox(f["poly"])
        if bb and bb[3] - bb[1] > 2 and bb[2] - bb[0] > 2:
            items.append({"bbox": bb, "text": f["text"], "conf": f["conf"]})
    if not items:
        return []

    items.sort(key=lambda it: (it["bbox"][1] + it["bbox"][3]) / 2)
    lines: list[dict] = []
    cur: dict | None = None
    for it in items:
        cy = (it["bbox"][1] + it["bbox"][3]) / 2
        if cur is not None:
            y1, y2 = cur["bbox"][1], cur["bbox"][3]
            h = max(1.0, min(y2, it["bbox"][3]) - max(y1, it["bbox"][1]))
            small = min(y2 - y1, it["bbox"][3] - it["bbox"][1])
            if y1 <= cy <= y2 or (small > 0 and h / small > 0.5):
                cur["parts"].append(it)
                cur["bbox"] = [min(cur["bbox"][0], it["bbox"][0]),
                               min(y1, it["bbox"][1]),
                               max(cur["bbox"][2], it["bbox"][2]),
                               max(y2, it["bbox"][3])]
                continue
        cur = {"bbox": list(it["bbox"]), "parts": [it]}
        lines.append(cur)

    out: list[dict] = []
    page_w = (max(it["bbox"][2] for it in items)
              - min(it["bbox"][0] for it in items)) if items else 1.0
    for ln in lines:
        for col in _split_by_columns(ln["parts"], max(1.0, page_w)):
            if not col:
                continue
            parts = sorted(col, key=lambda p: p["bbox"][0])
            confs = [p["conf"] for p in parts if p["conf"] is not None]
            out.append({
                "bbox": [min(p["bbox"][0] for p in col),
                         min(p["bbox"][1] for p in col),
                         max(p["bbox"][2] for p in col),
                         max(p["bbox"][3] for p in col)],
                "text": " ".join(p["text"].strip() for p in parts
                                 if p["text"].strip()),
                "conf": (sum(confs) / len(confs)) if confs else None,
            })
    return out


# ──────────────────────────── _y_overlap ────────────────────────────────

def _y_overlap(a: list[float], b: list[float]) -> float:
    """Пересечение по y (0..1)."""
    inter = max(0.0, min(a[3], b[3]) - max(a[1], b[1]))
    small = max(1e-6, min(a[3] - a[1], b[3] - b[1]))
    return inter / small


# ───────────────────────────── hpp_lines ────────────────────────────────

def hpp_lines(pil_img, min_h=25):
    """HPP: adaptive + morphology + split-by-columns для плотных таблиц."""
    if cv2 is None:
        return []
    try:
        import numpy as np
    except Exception:
        return []
    g = cv2.cvtColor(np.asarray(pil_img.convert("RGB")),
                     cv2.COLOR_RGB2GRAY)
    # P1-005: на прямом g + BINARY_INV, иначе фон становится «чернилами»
    bw = cv2.adaptiveThreshold(g, 255, cv2.ADAPTIVE_THRESH_MEAN_C,
                               cv2.THRESH_BINARY_INV, 31, 15)
    ink = (bw > 0).astype(np.uint8)
    k_h = max(15, int(g.shape[1] * 0.015))
    ink = cv2.morphologyEx(
        ink, cv2.MORPH_CLOSE,
        cv2.getStructuringElement(cv2.MORPH_RECT, (k_h, 1)))
    prof = ink.sum(axis=1).astype(float)
    if len(prof) > 5:
        prof = np.convolve(prof, np.ones(5) / 5, mode="same")
    peak = prof.max() if len(prof) else 0
    nz = prof[prof > 0.01 * peak] if peak > 0 else prof
    thr = float(nz.mean()) if len(nz) else (0.1 * peak if peak > 0 else 0)
    on = prof > thr
    lines = []
    i, H = 0, len(on)
    while i < H:
        if on[i]:
            j = i
            while j < H and on[j]:
                j += 1
            if j - i >= min_h:
                band = ink[i:j]
                xs = np.where(band.sum(axis=0) > 0)[0]
                if len(xs) >= 2:
                    x_min, x_max = int(xs[0]), int(xs[-1]) + 1
                    gap = max(60, int((x_max - x_min) * 0.04))
                    start, prev = x_min, int(xs[0])
                    for x in xs[1:]:
                        x = int(x)
                        if x - prev > gap:
                            if prev + 1 - start >= 40:
                                lines.append({"bbox": [start, i, prev + 1, j],
                                              "text": "", "conf": None})
                            start = x
                        prev = x
                    if x_max - start >= 40:
                        lines.append({"bbox": [start, i, x_max, j],
                                      "text": "", "conf": None})
            i = j
        else:
            i += 1
    return lines
# ────────────────────────── _split_oversized ─────────────────────────────

def _split_oversized(lines, pil_img, k=3.2):
    """Pass-through: HPP уже режет правильно."""
    return lines