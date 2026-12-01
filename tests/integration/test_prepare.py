"""Characterization: app/prepare.py (нарезка страниц).

Синтетические картинки — ноль сети. После переезда в
fsbooks.application.prepare_pages тесты копируются 1:1.
"""
from __future__ import annotations

import json
import threading
from pathlib import Path

import pytest
from PIL import Image

from app.prepare import prepare_book


# ─────────────────────────── helpers ──────────────────────────────────

def _make_book(tmp_path: Path, *, images: dict[int, tuple[int, int]],
               no_split: list[int] | None = None,
               no_split_first: int = 2) -> tuple[Path, dict]:
    """Создать book_dir с images/000N.jpg заданного размера + manifest."""
    bd = tmp_path / "Test (1880)"
    (bd / "images").mkdir(parents=True)
    (bd / "pages").mkdir()
    manifest = {"images": {}, "no_split_images": no_split or []}
    for n, (w, h) in images.items():
        p = bd / "images" / f"{n:04d}.jpg"
        Image.new("RGB", (w, h), (128, 128, 128)).save(p, "JPEG")
        manifest["images"][str(n)] = {
            "file": f"images/{n:04d}.jpg",
            "sha256": "0", "size": 1, "status": "ok",
        }
    (bd / "manifest.json").write_text(
        json.dumps(manifest), encoding="utf-8")
    cfg = {"prepare": {
        "aspect_min": 1.6,
        "split_fraction": 0.5,
        "jpeg_quality": 92,
        "crop_bottom_px": 0,
        "no_split_first": no_split_first,
    }}
    return bd, cfg


# ─────────────────────── базовые сценарии ─────────────────────────────

@pytest.mark.char
def test_wide_image_split_LR(tmp_path):
    """aspect>=1.6 -> две половины 0003-L / 0003-R; первая (no_split_first=2)
    не режется (остаётся целой)."""
    bd, cfg = _make_book(tmp_path, images={
        1: (100, 100),        # no_split_first -> целая
        2: (100, 100),        # no_split_first -> целая
        3: (200, 100),        # разворот -> LR
    })
    stats = prepare_book(bd, cfg)
    assert stats["split"] == 1
    assert stats["whole"] == 2
    pages = sorted(p.name for p in (bd / "pages").iterdir())
    assert pages == ["0001.jpg", "0002.jpg", "0003-L.jpg", "0003-R.jpg"]


@pytest.mark.char
def test_narrow_image_whole(tmp_path):
    """aspect<1.6 -> одна целая страница."""
    bd, cfg = _make_book(tmp_path, images={3: (100, 150)})
    stats = prepare_book(bd, cfg)
    assert stats["whole"] == 1
    assert (bd / "pages" / "0003.jpg").exists()


@pytest.mark.char
def test_no_split_images_from_manifest(tmp_path):
    """no_split_images=[3] -> 3 не режется, даже если разворот."""
    bd, cfg = _make_book(tmp_path, images={3: (200, 100)},
                          no_split=[3], no_split_first=0)
    stats = prepare_book(bd, cfg)
    assert stats["whole"] == 1
    assert stats["split"] == 0
    assert (bd / "pages" / "0003.jpg").exists()


@pytest.mark.char
def test_no_split_first_zero(tmp_path):
    """no_split_first=0 -> даже первый разворот режется."""
    bd, cfg = _make_book(tmp_path, images={1: (200, 100)},
                          no_split_first=0)
    stats = prepare_book(bd, cfg)
    assert stats["split"] == 1


# ─────────────────────────── идемпотентность ─────────────────────────

@pytest.mark.char
def test_force_false_skips_ready(tmp_path):
    """force=False: готовые страницы не трогаются -> skipped."""
    bd, cfg = _make_book(tmp_path, images={3: (200, 100)})
    prepare_book(bd, cfg)
    stats = prepare_book(bd, cfg)
    assert stats["skipped"] == 1
    assert stats["processed"] == 0


@pytest.mark.char
def test_force_true_rewrites(tmp_path):
    """force=True: перезаписывает, не считает skipped."""
    bd, cfg = _make_book(tmp_path, images={3: (200, 100)})
    prepare_book(bd, cfg)
    stats = prepare_book(bd, cfg, force=True)
    assert stats["skipped"] == 0
    assert stats["split"] == 1


# ─────────────────── FS-BUG-008: смена формы ─────────────────────────

@pytest.mark.char
def test_force_removes_stale_LR_when_whole(tmp_path):
    """FS-BUG-008: если образ БЫЛ разворотом (0037-L/-R), а теперь целый
    (0037), устаревшие -L/-R удаляются."""
    bd, cfg = _make_book(tmp_path, images={37: (200, 100)}, no_split_first=0)
    prepare_book(bd, cfg)
    assert (bd / "pages" / "0037-L.jpg").exists()
    assert (bd / "pages" / "0037-R.jpg").exists()

    # меняем картинку на узкую (не разворот) и force=True
    Image.new("RGB", (100, 150), (128, 128, 128)).save(
        bd / "images" / "0037.jpg", "JPEG")
    prepare_book(bd, cfg, force=True)
    assert (bd / "pages" / "0037.jpg").exists()
    assert not (bd / "pages" / "0037-L.jpg").exists()
    assert not (bd / "pages" / "0037-R.jpg").exists()


@pytest.mark.char
def test_force_removes_stale_whole_when_LR(tmp_path):
    """FS-BUG-008: обратное — был целый 0037, стал разворот -> 0037 удалён."""
    bd, cfg = _make_book(tmp_path, images={37: (100, 150)}, no_split_first=0)
    prepare_book(bd, cfg)
    assert (bd / "pages" / "0037.jpg").exists()

    Image.new("RGB", (200, 100), (128, 128, 128)).save(
        bd / "images" / "0037.jpg", "JPEG")
    prepare_book(bd, cfg, force=True)
    assert not (bd / "pages" / "0037.jpg").exists()
    assert (bd / "pages" / "0037-L.jpg").exists()


# ─────────────────────── crop_bottom_px ──────────────────────────────

@pytest.mark.char
def test_crop_bottom_px(tmp_path):
    """crop_bottom_px=20 обрезает 20 px снизу (проверка размера)."""
    bd, cfg = _make_book(tmp_path, images={3: (100, 150)})
    cfg["prepare"]["crop_bottom_px"] = 20
    prepare_book(bd, cfg)
    img = Image.open(bd / "pages" / "0003.jpg")
    assert img.size == (100, 130)     # 150 - 20


# ──────────────────────── битые образы ───────────────────────────────

@pytest.mark.char
def test_missing_image_broken(tmp_path):
    """Файл пропал -> broken."""
    bd, cfg = _make_book(tmp_path, images={3: (100, 150)})
    (bd / "images" / "0003.jpg").unlink()
    stats = prepare_book(bd, cfg)
    assert stats["broken"] == 1


@pytest.mark.char
def test_broken_image_broken(tmp_path):
    """Файл не читается как изображение -> broken."""
    bd, cfg = _make_book(tmp_path, images={3: (100, 150)})
    (bd / "images" / "0003.jpg").write_bytes(b"not an image")
    stats = prepare_book(bd, cfg)
    assert stats["broken"] == 1


# ─────────────────────────── stop-event ──────────────────────────────

@pytest.mark.char
def test_stop_event_aborts(tmp_path):
    """stop-event -> stats["stopped"]=True, цикл прерывается."""
    bd, cfg = _make_book(tmp_path, images={
        3: (200, 100), 4: (200, 100), 5: (200, 100),
    }, no_split_first=0)
    stop = threading.Event()
    stop.set()                          # сразу
    stats = prepare_book(bd, cfg, stop=stop)
    assert stats.get("stopped") is True
    assert stats["processed"] == 0