# -*- coding: utf-8 -*-
"""Нарезка скачанных образов на страницы. 1:1 с app/prepare.py.

Правила:
  • разворот (aspect >= prepare.aspect_min) режется на 37-L и 37-R;
  • одиночный лист остаётся целым — страница «37»;
  • первые prepare.no_split_first образов (титулы/обложки) не режем;
  • отдельные исключения — список no_split_images в manifest.json книги;
  • force=False — готовые страницы не трогаются (идемпотентно);
  • force=True — перезапись; устаревшие формы удаляются (FS-BUG-008).

v6.1 (P1-4, аудит B1): УМНАЯ резка разворота — корешок ищется в окне
0.42–0.58 ширины по вертикальной МЕДИАНЕ яркости с проверкой глубины
тени (рабочий вариант внешнего аудита после её самокоррекции: просто
наименьшая яркость цепляла текст у сгиба, а пустые поля уводили
контраст). Перекрытие 2.5% (split_overlap) страхует строки у сгиба —
каждая половина чуть заходит за корешок; дубли у шва гасятся при
индексации (index_book). Откат: тень не глубока → режем по
split_fraction (0.5), как раньше.

Слои (PLAN.md §2.1):
  • storage (ManifestStorage) — load/save manifest.json;
  • PIL — нарезка (numpy не входит в зависимости бекенда — медианы
    считаются на уменьшенной копии, чистый PIL);
  • никаких импортов из app.* и fsbooks.infra.* — только ports.
"""
from __future__ import annotations

import logging
import statistics
import threading
from pathlib import Path

from PIL import Image

from fsbooks.ports.storage import ManifestStorage

log = logging.getLogger("fsbooks.application.prepare_pages")


def _page_name(n: int, half: str | None) -> str:
    return f"{n:04d}" + (f"-{half}" if half else "") + ".jpg"


def _find_spine(img: Image.Image, fraction: float, window: float,
                min_depth: float) -> float:
    """P1-4: положение корешка (доля ширины 0..1) или fraction (откат).

    В окне [0.5−window, 0.5+window] ищем столбец с минимальной
    вертикальной МЕДИАНОЙ яркости (медиана, а не среднее: строки текста
    у сгиба не тянут столбец вниз). Кандидат принимается только при
    глубокой тени: paper_med − col_med >= min_depth (15 пунктов —
    калибровка аудита B1). Иначе корешок не найден — откат к fraction.
    """
    try:
        w, h = img.size
        small = img.convert("L").resize(
            (min(w, 1600), min(h, 256)), Image.LANCZOS)
        sw, sh = small.size
        px = small.load()
        cols: list[list[int]] = [[] for _ in range(sw)]
        for y in range(sh):
            row = [px[x, y] for x in range(sw)]
            for x, v in enumerate(row):
                cols[x].append(v)
        col_med = [statistics.median(c) for c in cols]
        paper = statistics.median(col_med)
        lo = max(1, int((0.5 - window) * sw))
        hi = min(sw - 1, int((0.5 + window) * sw))
        best_x, best_v = lo, col_med[lo]
        for x in range(lo, hi):
            if col_med[x] < best_v:
                best_x, best_v = x, col_med[x]
        if best_v <= paper - min_depth:
            # центр непрерывной ТЕНИ (а не левый край: резать надо по
            # корешку). Порог — «достаточно темно» (paper − min_depth),
            # а не «около минимума»: LANCZOS даёт-ringing — первая тёмная
            # колонка темнее середины полосы, и привязка к минимуму
            # оставляла бы кромку вместо центра
            shadow = paper - min_depth
            lft = best_x
            while lft > lo and col_med[lft - 1] <= shadow:
                lft -= 1
            rgt = best_x
            while rgt < hi - 1 and col_med[rgt + 1] <= shadow:
                rgt += 1
            return (lft + rgt) / 2 / sw
        return fraction
    except Exception:                                  # pragma: no cover
        return fraction


def prepare_book(book_dir: Path, storage: ManifestStorage, cfg: dict,
                 force: bool = False,
                 stop: threading.Event | None = None) -> dict:
    """Нарезка одной книги. Возвращает stats (см. app/prepare.py)."""
    pcfg = cfg.get("prepare", {})
    aspect_min = float(pcfg.get("aspect_min", 1.6))
    fraction = float(pcfg.get("split_fraction", 0.5))
    quality = int(pcfg.get("jpeg_quality", 92))
    crop_bottom = int(pcfg.get("crop_bottom_px", 0))
    no_split_first = int(pcfg.get("no_split_first", 2))
    smart_split = bool(pcfg.get("smart_split", True))
    window = float(pcfg.get("split_window", 0.08))
    min_depth = float(pcfg.get("spine_min_depth", 15.0))
    overlap_frac = float(pcfg.get("split_overlap", 0.025))

    m = storage.load(book_dir)
    no_split = set(range(1, no_split_first + 1))
    no_split |= {int(x) for x in m.get("no_split_images", [])
                 if str(x).strip().isdigit()}

    images_dir = book_dir / "images"
    pages_dir = book_dir / "pages"
    pages_dir.mkdir(exist_ok=True)

    stats = {"processed": 0, "split": 0, "whole": 0, "skipped": 0,
             "broken": 0, "smart_cut": 0, "fallback_cut": 0}
    items = sorted(((int(k), rec) for k, rec in (m.get("images") or {}).items()
                    if rec.get("status") == "ok"))
    for n, rec in items:
        if stop and stop.is_set():
            stats["stopped"] = True
            break
        src = book_dir / rec.get("file", "")
        if not src.exists():
            src = images_dir / f"{n:04d}.jpg"
        if not src.exists():
            stats["broken"] += 1
            continue
        out_l = pages_dir / _page_name(n, "L")
        out_r = pages_dir / _page_name(n, "R")
        out_w = pages_dir / _page_name(n, None)
        if not force and (out_w.exists() or (out_l.exists() and out_r.exists())):
            stats["skipped"] += 1
            continue
        try:
            img = Image.open(src)
            img.load()
            img = img.convert("RGB")
            if crop_bottom > 0 and img.height > crop_bottom:
                img = img.crop((0, 0, img.width, img.height - crop_bottom))
            if n not in no_split and img.width / img.height >= aspect_min:
                # P1-4: где резать — корешок (умный поиск) или 0.5 (откат)
                if smart_split:
                    cut_frac = _find_spine(img, fraction, window, min_depth)
                    stats["smart_cut" if cut_frac != fraction
                          else "fallback_cut"] += 1
                else:
                    cut_frac = fraction
                cut = int(img.width * cut_frac)
                ov = int(img.width * overlap_frac) if overlap_frac > 0 else 0
                left = img.crop((0, 0, min(img.width, cut + ov), img.height))
                right = img.crop((max(0, cut - ov), 0, img.width, img.height))
                left.save(out_l, "JPEG", quality=quality)
                right.save(out_r, "JPEG", quality=quality)
                # FS-BUG-008: была целая форма -> удаляем устаревшую
                out_w.unlink(missing_ok=True)
                stats["split"] += 1
            else:
                img.save(out_w, "JPEG", quality=quality)
                # FS-BUG-008: была LR -> удаляем устаревшие половинки
                out_l.unlink(missing_ok=True)
                out_r.unlink(missing_ok=True)
                stats["whole"] += 1
            stats["processed"] += 1
        except Exception as e:
            log.warning("[%s] образ %d не нарезан: %s", book_dir.name, n, e)
            stats["broken"] += 1
    log.info("[%s] prepare: %s", book_dir.name, stats)
    return stats