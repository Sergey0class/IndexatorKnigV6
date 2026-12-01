# -*- coding: utf-8 -*-
"""v6.2.0 (аудит 2026-11-15): автонарезка страниц (п.6 ТЗ).

BUG/UX-SLICE-1: нарезка требовала отдельной кнопки «✂ Нарезать». Требование
ТЗ: страницы нарезаются СРАЗУ при скачивании книги и при добавлении
файлов в папку (подхват диска) — пользователю не нужно жать кнопку.

Сценарии (каждый — E2E через реальный API):
  1) /api/books/{id}/download → скачивание → страницы в pages/ без кнопок;
  2) файлы, положенные в images/ вручную (watcher) → страницы появляются;
  3) переносарезка «заново» по-прежнему доступна (аварийный путь).
"""
from __future__ import annotations

import json
import time
from pathlib import Path

import pytest
from PIL import Image


@pytest.fixture()
def app_client(tmp_path, monkeypatch):
    import app.config as cfgmod

    monkeypatch.setattr(cfgmod, "CONFIG_PATH", tmp_path / "config.yaml")
    monkeypatch.setattr(cfgmod, "SECRETS_PATH", tmp_path / "secrets.yaml")
    monkeypatch.setenv("FS_BOOKS_DATA", str(tmp_path / "data"))
    import app.main as main_mod
    monkeypatch.setattr(main_mod, "DB", None)
    # изоляция v620: у прошлого теста могут остаться живые daemon-потоки
    # (автонарезка), зарегистрированные в глобальном JOBS — реестр задач
    # обнуляем, чтобы занятость чужой книги не блокировала новый тест
    monkeypatch.setattr(main_mod, "JOBS", main_mod.Jobs())
    from fastapi.testclient import TestClient
    with TestClient(main_mod.app) as tc:
        yield tc, main_mod


def _add_book(main_mod, folder="Download (1880)", link="https://x/1:1:AAA"):
    books = main_mod.DB.books_dir
    bd = books / folder
    bd.mkdir(parents=True, exist_ok=True)
    (bd / "manifest.json").write_text(json.dumps({
        "name": "Download", "year": "1880", "doc_type": "исповедка",
        "link": link, "wc": "1:1:AAA", "cc": "2156334",
        "arks": [link], "images_list": [
            {"apid": f"APID{n}"} for n in (1, 2)],
        "image_count": 2, "images": {},
    }, ensure_ascii=False), encoding="utf-8")
    main_mod.DB.sync_from_disk()
    return main_mod.DB.query(
        "SELECT id FROM books WHERE folder=?", (folder,))[0]["id"]


def _jpeg_bytes(w=1200, h=900) -> bytes:
    """Шумовой JPEG (не однотонный): пустая заливка 1200×900 жмётся до
    ~17 КБ — меньше downloader.min_image_bytes=20000, и DownloadJob
    честно пометил бы такой образ «битым». Шум даёт ~800 КБ, как реальный
    скан. Для watcher-тестов (без DownloadJob) размер не важен, но
    используем один генератор везде."""
    from io import BytesIO

    buf = BytesIO()
    Image.effect_noise((w, h), 128).convert("RGB").save(
        buf, "JPEG", quality=85)
    return buf.getvalue()


class _FakeFSClient:
    """Клиент FamilySearch: отдаёт «развёрнутый» образ (aspect 4:3 → резать)."""

    def __init__(self):
        self.fetched: list[str] = []
        self.token = "test-token"      # префлайт роута проверяет их наличие
        self.cookie = "test-cookie"

    def download_image_by_apid(self, apid: str) -> bytes:
        self.fetched.append(apid)
        return _jpeg_bytes(1200, 900)          # aspect 1.33 ≥ 1.15 → -L/-R

    def check_token(self):
        return {"ok": True, "msg": ""}

    def check_cookie(self, ark, cc):
        return {"ok": True, "msg": ""}


def _wait_job(tc, bid: int, timeout: float = 30.0) -> dict:
    """Дождаться окончания задач книги (download+prepare); вернуть её поле."""
    t0 = time.time()
    last = None
    while time.time() - t0 < timeout:
        st = tc.get("/api/state").json()
        b = next((x for x in st["books"] if x["id"] == bid), None)
        last = b
        if b and not b.get("job"):
            return b
        time.sleep(0.1)
    return last


def test_download_auto_slices_pages(app_client):
    """Скачивание → страницы нарезаны автоматически (кнопка не нужна)."""
    tc, main_mod = app_client
    bid = _add_book(main_mod)

    fake = _FakeFSClient()
    mp = pytest.MonkeyPatch()
    mp.setattr(main_mod, "make_client",
               lambda cfg: fake)
    try:
        r = tc.post(f"/api/books/{bid}/download")
        assert r.status_code == 200, r.text

        b = _wait_job(tc, bid)
        bd = main_mod.DB.books_dir / "Download (1880)"
        pages = sorted(p.name for p in (bd / "pages").glob("*.jpg"))
        # разворот 1200×900 → 0001-L/-R и 0002-L/-R появились САМИ
        assert pages == ["0001-L.jpg", "0001-R.jpg",
                         "0002-L.jpg", "0002-R.jpg"], (
            f"страницы не нарезаны автоматически: {pages}")
        # БД знает страницы (пересборка после нарезки — тоже автоматом)
        assert b["pages"] == 4, f"pages в /api/state: {b and b.get('pages')}"
        # задачи завершены успешно
        assert b and b.get("job") is None
    finally:
        mp.undo()


def test_manual_images_auto_slice_via_watcher(app_client):
    """Файлы, положенные в images/ руками, нарезаются watcher'ом без
    кнопки «Нарезать» (п.6 ТЗ: «добавлении книги в папку»)."""
    tc, main_mod = app_client
    bid = _add_book(main_mod, folder="Manual (1880)", link="")
    bd = main_mod.DB.books_dir / "Manual (1880)"
    (bd / "images").mkdir(exist_ok=True)

    # положить два «скачанных вручную» образа-разворота
    (bd / "images" / "0001.jpg").write_bytes(_jpeg_bytes(1200, 900))
    (bd / "images" / "0002.jpg").write_bytes(_jpeg_bytes(1200, 900))

    # watcher опрашивается из /api/state (фронт ходит туда раз в 3 с) —
    # несколько опросов с паузой: подхват → автонарезка
    for _ in range(60):
        tc.get("/api/state")
        pages = sorted(p.name for p in (bd / "pages").glob("*.jpg"))
        if len(pages) >= 4:
            break
        time.sleep(0.25)
    pages = sorted(p.name for p in (bd / "pages").glob("*.jpg"))
    assert pages == ["0001-L.jpg", "0001-R.jpg",
                     "0002-L.jpg", "0002-R.jpg"], (
        f"подхваченные с диска образы не нарезаны автоматически: {pages}")
    # БД увидела страницы
    _wait_job(tc, bid)
    rows = main_mod.DB.query(
        "SELECT page_id FROM pages WHERE book_id=? ORDER BY page_id",
        (bid,))
    assert [r["page_id"] for r in rows] == ["1-L", "1-R", "2-L", "2-R"]


def test_force_reslice_still_available(app_client):
    """Аварийная перенарезка «заново» (POST /prepare force) работает —
    автонарезка не удалила путь восстановления."""
    tc, main_mod = app_client
    bid = _add_book(main_mod, folder="Manual (1880)", link="")
    bd = main_mod.DB.books_dir / "Manual (1880)"
    (bd / "images").mkdir(exist_ok=True)
    (bd / "images" / "0001.jpg").write_bytes(_jpeg_bytes(1200, 900))
    for _ in range(60):
        tc.get("/api/state")
        if list((bd / "pages").glob("*.jpg")):
            break
        time.sleep(0.25)
    assert list((bd / "pages").glob("*.jpg")), "автонарезка не сработала"

    r = tc.post(f"/api/books/{bid}/prepare", json={"force": True})
    assert r.status_code == 200, r.text
    b = _wait_job(tc, bid)
    assert b is not None
    assert sorted(p.name for p in (bd / "pages").glob("*.jpg")) == \
        ["0001-L.jpg", "0001-R.jpg"]
