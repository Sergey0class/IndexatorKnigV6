"""BookDiskWatcher: ручные папки/файлы подхватываются при опросе состояния.

Опрос имитирует /api/state (раз в ~3 с): создаю папку → инициализация;
кладу лист в images/ → регистрация + пересборка БД; задачи идут → тишина.
"""
from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest
from PIL import Image

from app.diskwatch import BookDiskWatcher
from fsbooks.infra.storage.manifest import FileManifestStorage


def _jpeg(path: Path) -> Path:
    Image.new("RGB", (60, 80), (90, 90, 90)).save(path, "JPEG")
    return path


@pytest.fixture()
def watcher(tmp_path, events):
    books = tmp_path / "books"
    books.mkdir()
    w = BookDiskWatcher(
        books, is_busy=lambda: False,
        on_change=lambda: events.append("rebuild"),
        min_interval_s=0.0,
        init_min_age_s=0.0,
    )
    return w


@pytest.fixture()
def events():
    return []


def _manifest(books: Path, folder: str) -> dict:
    return json.loads((books / folder / "manifest.json").read_text("utf-8"))


def test_new_folder_gets_initialized_and_rebuilt(watcher, events):
    (watcher.books_dir / "rybuf").mkdir()
    stats = watcher.poll()
    assert stats["initialized"] == ["rybuf"]
    assert stats["rebuilt"] is True
    assert events == ["rebuild"]
    m = _manifest(watcher.books_dir, "rybuf")
    assert m["manual"] is True
    assert (watcher.books_dir / "rybuf" / "images").is_dir()


def test_manual_sheet_in_images_adopted(watcher, events):
    (watcher.books_dir / "rybuf").mkdir()
    watcher.poll()
    events.clear()
    _jpeg(watcher.books_dir / "rybuf" / "images" / "лист 1.jpg")
    stats = watcher.poll()
    assert stats["adopted"] == 1
    assert events == ["rebuild"]
    m = _manifest(watcher.books_dir, "rybuf")
    rec = m["images"]["1"]
    assert rec["file"] == "images/лист 1.jpg"
    assert rec["status"] == "ok"
    assert len(rec["sha256"]) == 64


def test_no_changes_no_rebuild(watcher, events):
    (watcher.books_dir / "rybuf").mkdir()
    watcher.poll()
    events.clear()
    stats = watcher.poll()
    assert stats["rebuilt"] is False
    assert stats["adopted"] == 0
    assert events == []


def test_pages_and_cards_trigger_rebuild_only(watcher, events):
    """pages/ и index/ и так сканирует sync_from_disk — watcher должен
    заметить изменение и позвать пересборку (регистрация не нужна)."""
    (watcher.books_dir / "rybuf").mkdir()
    watcher.poll()
    events.clear()
    (watcher.books_dir / "rybuf" / "pages" / "0001.jpg").write_bytes(b"")
    stats = watcher.poll()
    assert stats["adopted"] == 0
    assert stats["rebuilt"] is True
    assert events == ["rebuild"]


def test_busy_watcher_stays_silent(tmp_path):
    books = tmp_path / "books"
    books.mkdir()
    (books / "rybuf").mkdir()
    events: list[str] = []
    state = {"busy": True}
    w = BookDiskWatcher(books, is_busy=lambda: state["busy"],
                        on_change=lambda: events.append("rebuild"),
                        min_interval_s=0.0, init_min_age_s=0.0)
    stats = w.poll()
    assert stats.get("skipped") == "busy"
    # во время busy папка НЕ инициализируется
    assert not (books / "rybuf" / "manifest.json").exists()
    assert events == []
    # задача завершилась — следующий проход подхватывает
    state["busy"] = False
    stats = w.poll()
    assert stats["initialized"] == ["rybuf"]


def test_file_dropped_while_busy_adopted_after_job(tmp_path):
    """Файл, положенный в images/ ВО ВРЕМЯ чужой задачи, не теряется:
    busy-проход не обновляет снимок, и первый свободный проход подхватывает."""
    books = tmp_path / "books"
    books.mkdir()
    (books / "b").mkdir()
    events: list[str] = []
    state = {"busy": False}
    w = BookDiskWatcher(books, is_busy=lambda: state["busy"],
                        on_change=lambda: events.append("rebuild"),
                        min_interval_s=0.0, init_min_age_s=0.0)
    w.poll()                      # инициализация
    events.clear()
    state["busy"] = True
    _jpeg(books / "b" / "images" / "0001.jpg")
    w.poll()                      # busy: тихо, снимок НЕ обновляем
    assert events == []
    state["busy"] = False
    stats = w.poll()
    assert stats["adopted"] == 1
    assert stats["rebuilt"] is True
    assert events == ["rebuild"]


def test_throttle_skips_rapid_polls(tmp_path):
    books = tmp_path / "books"
    books.mkdir()
    w = BookDiskWatcher(books, is_busy=lambda: False,
                        on_change=lambda: None, min_interval_s=60.0,
                        init_min_age_s=0.0)
    (books / "a").mkdir()
    assert w.poll()["initialized"] == ["a"]
    (books / "b").mkdir()
    assert w.poll().get("skipped") == "throttled"
    # force игнорирует троттлинг (старт сервера / «Пересобрать базу»)
    assert w.poll(force=True)["initialized"] == ["b"]


def test_removed_folder_triggers_rebuild(watcher, events):
    (watcher.books_dir / "gone").mkdir()
    watcher.poll()
    events.clear()
    shutil.rmtree(watcher.books_dir / "gone")
    stats = watcher.poll()
    assert stats["rebuilt"] is True
    assert events == ["rebuild"]