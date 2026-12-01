"""Phase 3a: fsbooks.application.prepare_pages.

Копия characterization tests/integration/test_prepare.py (12 сценариев),
но с явной передачей FileManifestStorage() (новая сигнатура).
+ smoke-тест фасада app/prepare.py.

После копирования 1:1 characterization + эти тесты вместе образуют
safety net: characterization бьёт через facade (app/prepare), эти — напрямую
в use-case (fsbooks.application.prepare_pages).
"""
from __future__ import annotations

import json
import threading
from pathlib import Path

import pytest
from PIL import Image

from fsbooks.application.prepare_pages import prepare_book
from fsbooks.infra.storage.manifest import FileManifestStorage


def _make_book(tmp_path: Path, *, images: dict[int, tuple[int, int]],
               no_split: list[int] | None = None,
               no_split_first: int = 2) -> tuple[Path, dict]:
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


def _run(bd: Path, cfg: dict, **kw) -> dict:
    return prepare_book(bd, FileManifestStorage(), cfg, **kw)


# ───────────────── 1:1 с tests/integration/test_prepare.py ──────────

@pytest.mark.char
def test_wide_image_split_LR(tmp_path):
    bd, cfg = _make_book(tmp_path, images={
        1: (100, 100), 2: (100, 100), 3: (200, 100)})
    stats = _run(bd, cfg)
    assert stats["split"] == 1
    assert stats["whole"] == 2
    pages = sorted(p.name for p in (bd / "pages").iterdir())
    assert pages == ["0001.jpg", "0002.jpg", "0003-L.jpg", "0003-R.jpg"]


@pytest.mark.char
def test_narrow_image_whole(tmp_path):
    bd, cfg = _make_book(tmp_path, images={3: (100, 150)})
    stats = _run(bd, cfg)
    assert stats["whole"] == 1
    assert (bd / "pages" / "0003.jpg").exists()


@pytest.mark.char
def test_no_split_images_from_manifest(tmp_path):
    bd, cfg = _make_book(tmp_path, images={3: (200, 100)},
                          no_split=[3], no_split_first=0)
    stats = _run(bd, cfg)
    assert stats["whole"] == 1
    assert stats["split"] == 0


@pytest.mark.char
def test_no_split_first_zero(tmp_path):
    bd, cfg = _make_book(tmp_path, images={1: (200, 100)},
                          no_split_first=0)
    assert _run(bd, cfg)["split"] == 1


@pytest.mark.char
def test_force_false_skips_ready(tmp_path):
    bd, cfg = _make_book(tmp_path, images={3: (200, 100)})
    _run(bd, cfg)
    stats = _run(bd, cfg)
    assert stats["skipped"] == 1
    assert stats["processed"] == 0


@pytest.mark.char
def test_force_true_rewrites(tmp_path):
    bd, cfg = _make_book(tmp_path, images={3: (200, 100)})
    _run(bd, cfg)
    stats = _run(bd, cfg, force=True)
    assert stats["skipped"] == 0
    assert stats["split"] == 1


@pytest.mark.char
def test_force_removes_stale_LR_when_whole(tmp_path):
    bd, cfg = _make_book(tmp_path, images={37: (200, 100)}, no_split_first=0)
    _run(bd, cfg)
    assert (bd / "pages" / "0037-L.jpg").exists()
    assert (bd / "pages" / "0037-R.jpg").exists()
    Image.new("RGB", (100, 150), (128, 128, 128)).save(
        bd / "images" / "0037.jpg", "JPEG")
    _run(bd, cfg, force=True)
    assert (bd / "pages" / "0037.jpg").exists()
    assert not (bd / "pages" / "0037-L.jpg").exists()
    assert not (bd / "pages" / "0037-R.jpg").exists()


@pytest.mark.char
def test_force_removes_stale_whole_when_LR(tmp_path):
    bd, cfg = _make_book(tmp_path, images={37: (100, 150)}, no_split_first=0)
    _run(bd, cfg)
    assert (bd / "pages" / "0037.jpg").exists()
    Image.new("RGB", (200, 100), (128, 128, 128)).save(
        bd / "images" / "0037.jpg", "JPEG")
    _run(bd, cfg, force=True)
    assert not (bd / "pages" / "0037.jpg").exists()
    assert (bd / "pages" / "0037-L.jpg").exists()


@pytest.mark.char
def test_crop_bottom_px(tmp_path):
    bd, cfg = _make_book(tmp_path, images={3: (100, 150)})
    cfg["prepare"]["crop_bottom_px"] = 20
    _run(bd, cfg)
    img = Image.open(bd / "pages" / "0003.jpg")
    assert img.size == (100, 130)


@pytest.mark.char
def test_missing_image_broken(tmp_path):
    bd, cfg = _make_book(tmp_path, images={3: (100, 150)})
    (bd / "images" / "0003.jpg").unlink()
    assert _run(bd, cfg)["broken"] == 1


@pytest.mark.char
def test_broken_image_broken(tmp_path):
    bd, cfg = _make_book(tmp_path, images={3: (100, 150)})
    (bd / "images" / "0003.jpg").write_bytes(b"not an image")
    assert _run(bd, cfg)["broken"] == 1


@pytest.mark.char
def test_stop_event_aborts(tmp_path):
    bd, cfg = _make_book(tmp_path, images={
        3: (200, 100), 4: (200, 100), 5: (200, 100)}, no_split_first=0)
    stop = threading.Event()
    stop.set()
    stats = _run(bd, cfg, stop=stop)
    assert stats.get("stopped") is True
    assert stats["processed"] == 0


# ───────────────────── фасад app/prepare.py ──────────────────────────

@pytest.mark.char
def test_facade_still_works(tmp_path):
    """app/prepare.prepare_book после swap — facade над новым модулем.
    Характеризация tests/integration/test_prepare.py бьёт сюда.
    """
    from app.prepare import prepare_book as facade
    bd, cfg = _make_book(tmp_path, images={3: (200, 100)}, no_split_first=0)
    stats = facade(bd, cfg)
    assert stats["split"] == 1
    assert (bd / "pages" / "0003-L.jpg").exists()