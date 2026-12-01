"""Ручные книги: init_manual_books + adopt_disk_images (Problem 2 / v5.0).

Сценарий пользователя: вручную создаю папку в data/books — бекенд заполняет
дефолтной структурой; кладу лист в images/ — бекенд регистрирует его как
свежескачанный (file/sha256/size/status=ok, как DownloadJob._fetch_one).
"""
from __future__ import annotations

import json
import time
from pathlib import Path

import pytest
from PIL import Image

from fsbooks.application.disk_sync import (
    adopt_disk_images,
    init_manual_books,
)
from fsbooks.infra.storage.manifest import FileManifestStorage


def _jpeg(path: Path, size: tuple = (60, 80), color=(120, 120, 120)) -> Path:
    Image.new("RGB", size, color).save(path, "JPEG")
    return path


@pytest.fixture()
def storage() -> FileManifestStorage:
    return FileManifestStorage()


# ─────────────────────────── init_manual_books ───────────────────────────

@pytest.mark.char
def test_init_creates_default_structure(tmp_path, storage):
    (tmp_path / "rybuf").mkdir()
    created = init_manual_books(tmp_path, storage, min_age_s=0)
    assert created == ["rybuf"]
    for sub in ("images", "pages", "index"):
        assert (tmp_path / "rybuf" / sub).is_dir()
    m = json.loads((tmp_path / "rybuf" / "manifest.json").read_text("utf-8"))
    assert m["name"] == "rybuf"
    assert m["doc_type"] == "исповедка"
    assert m["manual"] is True
    assert m["images"] == {}
    assert m["arks"] == []


@pytest.mark.char
def test_init_parses_year_from_folder_name(tmp_path, storage):
    (tmp_path / "Рыбная слобода (1880)").mkdir()
    init_manual_books(tmp_path, storage, min_age_s=0)
    m = json.loads((tmp_path / "Рыбная слобода (1880)" / "manifest.json")
                   .read_text("utf-8"))
    assert m["name"] == "Рыбная слобода"
    assert m["year"] == "1880"


@pytest.mark.char
def test_init_idempotent_and_skips_books_with_manifest(tmp_path, storage):
    (tmp_path / "manual").mkdir()
    (tmp_path / "real").mkdir()
    (tmp_path / "real" / "manifest.json").write_text(
        json.dumps({"name": "real", "images": {"1": {"file": "images/0001.jpg",
                                                     "sha256": "x",
                                                     "size": 9,
                                                     "status": "ok"}}}),
        encoding="utf-8")
    assert init_manual_books(tmp_path, storage, min_age_s=0) == ["manual"]
    # второй проход — ничего нового
    assert init_manual_books(tmp_path, storage, min_age_s=0) == []
    m = json.loads((tmp_path / "real" / "manifest.json").read_text("utf-8"))
    assert m["name"] == "real"   # не перезаписан


@pytest.mark.char
def test_init_skips_hidden_and_files(tmp_path, storage):
    (tmp_path / ".trash").mkdir()
    (tmp_path / "note.txt").write_text("x", encoding="utf-8")
    assert init_manual_books(tmp_path, storage, min_age_s=0) == []


@pytest.mark.char
def test_init_debounces_young_folders(tmp_path, storage):
    """Папку создали только что (гонка с api_books_add / копирование) —
    проход со стандартным min_age_s=5 её пропускает, следующий берёт."""
    (tmp_path / "fresh").mkdir()
    assert init_manual_books(tmp_path, storage) == []
    assert not (tmp_path / "fresh" / "manifest.json").exists()
    # имитируем «папке больше 5 секунд»: время рождения в прошлое
    import os
    old = time.time() - 60
    os.utime(tmp_path / "fresh", (old, old))
    assert init_manual_books(tmp_path, storage) == ["fresh"]


# ─────────────────────────── adopt_disk_images ───────────────────────────

def _make_book(tmp_path: Path, storage: FileManifestStorage,
               name: str = "rybuf") -> Path:
    bd = tmp_path / name
    (bd / "images").mkdir(parents=True)
    (bd / "pages").mkdir()
    (bd / "index").mkdir()
    storage.save(bd, {"name": name, "doc_type": "исповедка", "images": {}})
    return bd


@pytest.mark.char
def test_adopt_registers_manual_sheet_as_fresh_download(tmp_path, storage):
    bd = _make_book(tmp_path, storage)
    _jpeg(bd / "images" / "list.jpg")
    taken = adopt_disk_images(bd, storage)
    assert len(taken) == 1
    n = taken[0]["n"]
    rec = storage.load(bd)["images"][str(n)]
    # ровно как свежескачанный образ (DownloadJob._fetch_one)
    assert rec["file"] == "images/list.jpg"
    assert rec["status"] == "ok"
    assert len(rec["sha256"]) == 64
    assert rec["size"] == (bd / "images" / "list.jpg").stat().st_size
    # первый свободный номер = 1
    assert n == 1


@pytest.mark.char
def test_adopt_idempotent(tmp_path, storage):
    bd = _make_book(tmp_path, storage)
    _jpeg(bd / "images" / "a.jpg")
    assert adopt_disk_images(bd, storage)
    assert adopt_disk_images(bd, storage) == []


@pytest.mark.char
def test_adopt_numeric_name_takes_its_number(tmp_path, storage):
    bd = _make_book(tmp_path, storage)
    _jpeg(bd / "images" / "0005.jpg")
    taken = adopt_disk_images(bd, storage)
    assert taken[0]["n"] == 5
    assert storage.load(bd)["images"]["5"]["file"] == "images/0005.jpg"


@pytest.mark.char
def test_adopt_taken_number_goes_next_free(tmp_path, storage):
    bd = _make_book(tmp_path, storage)
    storage.save(bd, {"images": {"1": {"file": "images/0001.jpg",
                                       "sha256": "x", "size": 1,
                                       "status": "ok"}}})
    _jpeg(bd / "images" / "1.jpg")       # номер 1 занят
    _jpeg(bd / "images" / "лист.jpg")
    taken = adopt_disk_images(bd, storage)
    assert sorted(t["n"] for t in taken) == [2, 3]


@pytest.mark.char
def test_adopt_skips_broken_and_partial(tmp_path, storage):
    bd = _make_book(tmp_path, storage)
    (bd / "images" / "broken.jpg").write_bytes(b"not a jpeg at all")
    (bd / "images" / "copying.jpg.tmp").write_bytes(b"...")
    (bd / "images" / "notes.txt").write_text("x", encoding="utf-8")
    _jpeg(bd / "images" / "good.png").unlink(missing_ok=True)
    Image.new("RGB", (30, 30)).save(bd / "images" / "good.png", "PNG")
    taken = adopt_disk_images(bd, storage)
    assert [t["file"] for t in taken] == ["images/good.png"]


@pytest.mark.char
def test_adopt_skips_unstable_file(tmp_path, storage, monkeypatch):
    """Размер меняется между замерами (файл ещё копируется) — не берём."""
    from PIL import Image as PILImage
    bd = _make_book(tmp_path, storage)
    p = _jpeg(bd / "images" / "growing.jpg")
    real_open = PILImage.open

    def growing_open(fp, *a, **kw):
        # «копирование ещё идёт»: файл растёт прямо в момент открытия
        try:
            if Path(fp).name == p.name:
                with open(fp, "ab") as fh:
                    fh.write(b"\x00" * 512)
        except Exception:
            pass
        return real_open(fp, *a, **kw)

    monkeypatch.setattr(PILImage, "open", growing_open)
    assert adopt_disk_images(bd, storage) == []
    monkeypatch.undo()
    # файл «докопировался» — следующий проход берёт
    assert len(adopt_disk_images(bd, storage)) == 1


@pytest.mark.char
def test_adopt_appends_after_downloaded(tmp_path, storage):
    """Книга с 3 скачанными образами: ручной лист становится 4-м."""
    bd = _make_book(tmp_path, storage)
    images = {str(i): {"file": f"images/{i:04d}.jpg", "sha256": "x",
                       "size": 100, "status": "ok"} for i in (1, 2, 3)}
    for i in (1, 2, 3):
        _jpeg(bd / "images" / f"{i:04d}.jpg")
    storage.save(bd, {"images": images})
    _jpeg(bd / "images" / "scan_from_reader.jpg")
    taken = adopt_disk_images(bd, storage)
    assert taken[0]["n"] == 4
    assert storage.load(bd)["images"]["4"]["file"] == \
        "images/scan_from_reader.jpg"


@pytest.mark.char
def test_adopt_no_images_dir_is_noop(tmp_path, storage):
    bd = tmp_path / "empty"
    bd.mkdir()
    assert adopt_disk_images(bd, storage) == []


@pytest.mark.char
def test_adopt_without_manifest_is_noop(tmp_path, storage):
    """Smoke v5.0: папка без манифеста (init пропустил молодую) — подхват
    не должен писать манифест-калеку без name/manual/структуры."""
    bd = tmp_path / "manual"
    (bd / "images").mkdir(parents=True)
    _jpeg(bd / "images" / "0001.jpg")
    assert adopt_disk_images(bd, storage) == []
    assert not (bd / "manifest.json").exists(), \
        "подхват создал манифест для неинициализированной папки!"