"""Characterization: app/downloader.py::DownloadJob.

На фейковом FSClient (list_arks/download_image) — ноль сети.

После переезда в fsbooks.application.download_book + ports/fs.py
тесты копируются 1:1 (только FakeFSClient подменяется на удовлетворяющий
новому Protocol — сигнатура та же).
"""
from __future__ import annotations

import hashlib
import json
import threading
from io import BytesIO
from pathlib import Path

import pytest
from PIL import Image

from app.downloader import DownloadJob
from app.fs import CookieExpired, FSError, SeriesBan, TokenExpired


# ────────────────────────── fixtures ───────────────────────────────────

@pytest.fixture(autouse=True)
def _no_sleep(monkeypatch):
    """time.sleep → no-op (иначе тесты с SeriesBan/retry ждут секунды)."""
    monkeypatch.setattr("time.sleep", lambda *a, **kw: None)


def _jpeg_bytes(w: int = 50, h: int = 50) -> bytes:
    buf = BytesIO()
    Image.new("RGB", (w, h), (128, 128, 128)).save(buf, "JPEG")
    return buf.getvalue()


class FakeFSClient:
    """Минимальный FSClient новой модели (2026-11-11):
    list_book_images + download_image_by_apid (+ list_arks для совместимости).

    behavior[ark] = callable(attempt_no: int) -> bytes | raises.
    apid-и синтетические: APID1..APIDn ↔ ark1..arkN.
    """

    def __init__(self, arks, behavior, list_arks_exc=None,
                 book_info=None):
        self.arks = list(arks)
        self.apids = [f"APID{i + 1}" for i in range(len(self.arks))]
        self.behavior = dict(behavior)
        self.attempts: dict[str, int] = {}
        self.list_arks_calls = 0
        self.enumerate_calls = 0
        self.download_calls: list[str] = []
        self._list_arks_exc = list_arks_exc
        self._book_info = book_info

    def list_arks(self, wc, cc, pause=0, stop=None):
        self.list_arks_calls += 1
        if self._list_arks_exc:
            raise self._list_arks_exc
        return list(self.arks)

    def list_book_images(self, wc, cc, ark="", arks=None, stop=None,
                         pause=0, group_id="", cat=""):
        self.enumerate_calls += 1
        if self._list_arks_exc:
            raise self._list_arks_exc
        if self._book_info is not None:
            return self._book_info
        n = len(self.arks)
        return {"mode": "waypoint", "total": n,
                "film": {"dgs": "007438182", "lo": 1, "hi": n,
                         "images": n},
                "entries": [{"n": i + 1, "apid": self.apids[i]}
                            for i in range(n)]}

    def download_image_by_apid(self, apid):
        i = int(apid[4:]) - 1                     # APID3 → индекс 2
        ark = self.arks[i]
        n = self.attempts.get(ark, 0) + 1
        self.attempts[ark] = n
        self.download_calls.append(ark)
        fn = self.behavior.get(ark)
        if fn is None:
            raise RuntimeError(f"no behavior for {ark}")
        return fn(n)

    def download_image(self, ark, cc):
        n = self.attempts.get(ark, 0) + 1
        self.attempts[ark] = n
        self.download_calls.append(ark)
        fn = self.behavior.get(ark)
        if fn is None:
            raise RuntimeError(f"no behavior for {ark}")
        return fn(n)


def _make_book(tmp_path: Path, *, arks_count: int = 3,
               images: dict | None = None,
               no_arks: bool = False) -> Path:
    bd = tmp_path / "Test (1880)"
    (bd / "images").mkdir(parents=True)
    (bd / "pages").mkdir()
    (bd / "index").mkdir()
    manifest = {
        "name": "Test", "year": "1880", "doc_type": "исповедка",
        "link": "", "wc": "WC1", "cc": "C1",
        "arks": [] if no_arks else [f"ark{i+1}" for i in range(arks_count)],
        "image_count": 0 if no_arks else arks_count,
        "images": dict(images or {}),
    }
    (bd / "manifest.json").write_text(
        json.dumps(manifest), encoding="utf-8")
    return bd


def _cfg(*, verify_sha=False, retries=1, min_bytes=100, ban_min=0) -> dict:
    return {
        "fs": {
            "pause_page": 0.0,
            "pause_every": 1000,
            "pause_group": 0.0,
            "ban_pause_min": ban_min,
        },
        "downloader": {
            "retries": retries,
            "min_image_bytes": min_bytes,
            "verify_sha_on_resume": verify_sha,
        },
    }


def _run_job(book_dir, client, cfg, stop=None):
    stop = stop or threading.Event()
    job = DownloadJob(book_dir, client, cfg, stop)
    job.start()
    job.join(timeout=15)
    assert not job.is_alive(), "job завис (проверь патч time.sleep)"
    return job


# ─────────────────────── базовые сценарии ─────────────────────────────

@pytest.mark.char
def test_fresh_book_all_ok(tmp_path):
    """Свежая книга, все 3 образа скачаны -> done, файлы на диске.

    CHAR-FIND-6 / FS-BUG-014: message содержит "0/3" вместо "3/3" —
    это ТЕКУЩЕЕ поведение. Причина: в run() переменная `images` — снапшот
    манифеста ДО _fetch_one, а _fetch_one пишет в СВЕЖИЙ load_manifest.
    Финальный подсчёт ok_all/broken идёт по устаревшему images.
    Файлы и манифест при этом ПРАВИЛЬНЫЕ (проверяем отдельно).
    Фикс — в 3b (переезд в fsbooks.application.download_book).
    """
    bd = _make_book(tmp_path, arks_count=3)
    client = FakeFSClient(
        ["ark1", "ark2", "ark3"],
        {"ark1": lambda n: _jpeg_bytes(),
         "ark2": lambda n: _jpeg_bytes(),
         "ark3": lambda n: _jpeg_bytes()},
    )
    job = _run_job(bd, client, _cfg())
    assert job.status["state"] == "done"
    # POLICY-CHANGE-5 / FS-BUG-014 FIXED: теперь message "3/3" (было "0/3")
    assert "3/3" in job.status["message"]
    # arks уже в манифесте (arks_count=3) -> list_arks НЕ зовётся (resume);
    # полный список собирается через list_book_images (2026-11-11)
    assert client.list_arks_calls == 0
    assert client.enumerate_calls == 1
    assert client.download_calls == ["ark1", "ark2", "ark3"]
    # файлы физически есть — это ПРАВИЛЬНО (сохраняет _fetch_one)
    assert (bd / "images" / "0001.jpg").exists()
    assert (bd / "images" / "0003.jpg").exists()
    # манифест обновлён — ПРАВИЛЬНО
    m = json.loads((bd / "manifest.json").read_text(encoding="utf-8"))
    assert m["images"]["1"]["status"] == "ok"
    assert m["images"]["3"]["status"] == "ok"


@pytest.mark.char
def test_fs_bug_014_fixed(tmp_path):
    """FS-BUG-014 FIXED (Phase 3b): манифест 3/3 ok И message 3/3.

    Было: message "0/3" (snapshot images в run() устаревал после _fetch_one).
    Стало: message "3/3" (единый m, _fetch_one обновляет m["images"]).
    POLICY-CHANGE-5.
    """
    bd = _make_book(tmp_path, arks_count=3)
    client = FakeFSClient(
        ["ark1", "ark2", "ark3"],
        {"ark1": lambda n: _jpeg_bytes(),
         "ark2": lambda n: _jpeg_bytes(),
         "ark3": lambda n: _jpeg_bytes()},
    )
    job = _run_job(bd, client, _cfg())
    m = json.loads((bd / "manifest.json").read_text(encoding="utf-8"))
    n_ok = sum(1 for r in m["images"].values() if r.get("status") == "ok")
    assert n_ok == 3
    assert "3/3" in job.status["message"]


@pytest.mark.char
def test_all_already_downloaded_verify_sha(tmp_path):
    """verify_sha=True + sha совпал -> без скачивания, 'всё уже скачано'."""
    jpg = _jpeg_bytes()
    sha = hashlib.sha256(jpg).hexdigest()
    images = {str(i): {"file": f"images/{i:04d}.jpg", "sha256": sha,
                       "size": len(jpg), "status": "ok"} for i in range(1, 4)}
    bd = _make_book(tmp_path, arks_count=3, images=images)
    for i in range(1, 4):
        (bd / "images" / f"{i:04d}.jpg").write_bytes(jpg)
    client = FakeFSClient(["ark1", "ark2", "ark3"], {})
    job = _run_job(bd, client, _cfg(verify_sha=True))
    assert job.status["state"] == "done"
    assert "всё уже скачано" in job.status["message"]
    assert client.download_calls == []


@pytest.mark.char
def test_all_already_downloaded_no_verify(tmp_path):
    """verify_sha=False + файлы >= min_bytes -> без скачивания."""
    jpg = _jpeg_bytes()
    images = {str(i): {"file": f"images/{i:04d}.jpg", "sha256": "",
                       "size": len(jpg), "status": "ok"}
              for i in range(1, 4)}
    bd = _make_book(tmp_path, arks_count=3, images=images)
    for i in range(1, 4):
        (bd / "images" / f"{i:04d}.jpg").write_bytes(jpg)
    client = FakeFSClient(["ark1", "ark2", "ark3"], {})
    job = _run_job(bd, client, _cfg(verify_sha=False))
    assert job.status["state"] == "done"
    assert client.download_calls == []


@pytest.mark.char
def test_partial_resume_verify_sha(tmp_path):
    """n=1 уже с правильным sha, n=2,3 докачиваются."""
    jpg = _jpeg_bytes()
    sha = hashlib.sha256(jpg).hexdigest()
    bd = _make_book(tmp_path, arks_count=3, images={
        "1": {"file": "images/0001.jpg", "sha256": sha,
              "size": len(jpg), "status": "ok"},
    })
    (bd / "images" / "0001.jpg").write_bytes(jpg)
    client = FakeFSClient(
        ["ark1", "ark2", "ark3"],
        {"ark2": lambda n: _jpeg_bytes(),
         "ark3": lambda n: _jpeg_bytes()},
    )
    job = _run_job(bd, client, _cfg(verify_sha=True))
    assert job.status["state"] == "done"
    assert client.download_calls == ["ark2", "ark3"]


# ─────────────────────── битые образы ─────────────────────────────────

@pytest.mark.char
def test_broken_after_retries(tmp_path):
    """Все попытки падают -> images['1'].status='broken', broken=1, state=done."""
    bd = _make_book(tmp_path, arks_count=1)
    client = FakeFSClient(
        ["ark1"],
        {"ark1": lambda n: (_ for _ in ()).throw(RuntimeError("network"))},
    )
    job = _run_job(bd, client, _cfg(retries=1))
    assert job.status["state"] == "done"
    assert job.status["broken"] == 1
    m = json.loads((bd / "manifest.json").read_text(encoding="utf-8"))
    assert m["images"]["1"]["status"] == "broken"


@pytest.mark.char
def test_too_small_image_is_broken(tmp_path):
    """len(data) < min_bytes -> ValueError -> broken (после retries)."""
    bd = _make_book(tmp_path, arks_count=1)
    small = b"\xff\xd8\xff\xe0" + b"x" * 50          # 54 байта < 100
    client = FakeFSClient(["ark1"], {"ark1": lambda n: small})
    job = _run_job(bd, client, _cfg(retries=1, min_bytes=100))
    assert job.status["broken"] == 1


@pytest.mark.char
def test_not_jpeg_bytes_is_broken(tmp_path):
    """Файл >= min_bytes, но Image.open падает -> broken."""
    bd = _make_book(tmp_path, arks_count=1)
    not_jpeg = b"\x00" * 200                          # не JPEG
    client = FakeFSClient(["ark1"], {"ark1": lambda n: not_jpeg})
    job = _run_job(bd, client, _cfg(retries=1, min_bytes=100))
    assert job.status["broken"] == 1


# ────────────────────────── auth ──────────────────────────────────────

@pytest.mark.char
def test_cookie_expired_in_fetch(tmp_path):
    """CookieExpired в _fetch_one -> needs_cookie, второй образ не качается."""
    bd = _make_book(tmp_path, arks_count=2)
    client = FakeFSClient(
        ["ark1", "ark2"],
        {"ark1": lambda n: (_ for _ in ()).throw(CookieExpired("expired"))},
    )
    job = _run_job(bd, client, _cfg())
    assert job.status["state"] == "needs_cookie"
    assert client.download_calls == ["ark1"]


@pytest.mark.char
def test_token_expired_in_fetch(tmp_path):
    bd = _make_book(tmp_path, arks_count=1)
    client = FakeFSClient(
        ["ark1"],
        {"ark1": lambda n: (_ for _ in ()).throw(TokenExpired("expired"))},
    )
    job = _run_job(bd, client, _cfg())
    assert job.status["state"] == "needs_token"


@pytest.mark.char
def test_cookie_expired_in_list_arks(tmp_path):
    """CookieExpired из list_arks -> top-level catch -> needs_cookie."""
    bd = _make_book(tmp_path, arks_count=0, no_arks=True)
    client = FakeFSClient(
        ["ark1"], {}, list_arks_exc=CookieExpired("expired"))
    job = _run_job(bd, client, _cfg())
    assert job.status["state"] == "needs_cookie"


# ─────────────────────────── бан ──────────────────────────────────────

@pytest.mark.char
def test_series_ban_once_then_ok(tmp_path):
    """SeriesBan в первый раз -> пауза -> повтор -> ok."""
    bd = _make_book(tmp_path, arks_count=1)

    def behavior(n: int):
        if n == 1:
            raise SeriesBan("banned")
        return _jpeg_bytes()

    client = FakeFSClient(["ark1"], {"ark1": behavior})
    job = _run_job(bd, client, _cfg(ban_min=0))
    assert job.status["state"] == "done"
    assert client.attempts["ark1"] == 2


@pytest.mark.char
def test_series_ban_always_error(tmp_path):
    """SeriesBan оба раза -> 'ban' -> state=error."""
    bd = _make_book(tmp_path, arks_count=1)
    client = FakeFSClient(
        ["ark1"],
        {"ark1": lambda n: (_ for _ in ()).throw(SeriesBan("banned"))},
    )
    job = _run_job(bd, client, _cfg(ban_min=0))
    assert job.status["state"] == "error"
    assert "бан серии" in job.status["message"]


# ────────────────────────── stop ──────────────────────────────────────

@pytest.mark.char
def test_stop_at_start(tmp_path):
    """stop-event установлен до запуска -> stopped, downloads == []."""
    bd = _make_book(tmp_path, arks_count=3)
    client = FakeFSClient(
        ["ark1", "ark2", "ark3"],
        {"ark1": lambda n: _jpeg_bytes(),
         "ark2": lambda n: _jpeg_bytes(),
         "ark3": lambda n: _jpeg_bytes()},
    )
    stop = threading.Event()
    stop.set()
    job = _run_job(bd, client, _cfg(), stop=stop)
    assert job.status["state"] == "stopped"
    assert client.download_calls == []


# ─────────────────────────── FS-BUG-013 ───────────────────────────────

@pytest.mark.char
def test_fs_bug_013_fresh_book_no_keyerror(tmp_path):
    """FS-BUG-013: свежая книга, images={} в манифесте.

    Старый код падал на `rec = images[str(n)]` (snapshot images в run()) —
    первый НОВЫЙ образ -> KeyError -> state=error, хотя образ скачан.
    После fix2: done, done == count.
    """
    bd = _make_book(tmp_path, arks_count=2, images={})
    client = FakeFSClient(
        ["ark1", "ark2"],
        {"ark1": lambda n: _jpeg_bytes(),
         "ark2": lambda n: _jpeg_bytes()},
    )
    job = _run_job(bd, client, _cfg())
    assert job.status["state"] == "done"
    assert job.status["done"] == 2
    assert client.download_calls == ["ark1", "ark2"]


@pytest.mark.char
def test_fs_bug_007_stop_does_not_increment_broken(tmp_path):
    """FS-BUG-007: stopped НЕ увеличивает broken. Манифест чист."""
    bd = _make_book(tmp_path, arks_count=3)
    client = FakeFSClient(
        ["ark1", "ark2", "ark3"],
        {"ark1": lambda n: _jpeg_bytes(),
         "ark2": lambda n: _jpeg_bytes(),
         "ark3": lambda n: _jpeg_bytes()},
    )
    stop = threading.Event()
    # включим stop после первого (по таймингу не получится — поставим сразу)
    stop.set()
    job = _run_job(bd, client, _cfg(), stop=stop)
    assert job.status["state"] == "stopped"
    assert job.status.get("broken", 0) == 0


# ───────────────────── FSError / битый manifest ───────────────────────

@pytest.mark.char
def test_list_arks_fails(tmp_path):
    """FSError из list_arks -> top-level except -> state=error."""
    bd = _make_book(tmp_path, arks_count=0, no_arks=True)
    client = FakeFSClient(["ark1"], {}, list_arks_exc=FSError("no images"))
    job = _run_job(bd, client, _cfg())
    assert job.status["state"] == "error"


@pytest.mark.char
def test_broken_manifest(tmp_path):
    """manifest.json не JSON -> error на старте."""
    bd = tmp_path / "Bad"
    (bd / "images").mkdir(parents=True)
    (bd / "pages").mkdir()
    (bd / "manifest.json").write_text("not json", encoding="utf-8")
    client = FakeFSClient([], {})
    job = _run_job(bd, client, _cfg())
    assert job.status["state"] == "error"
    assert "manifest" in job.status["message"].lower()


@pytest.mark.char
def test_fresh_book_assembles_full_list(tmp_path):
    """Свежая книга БЕЗ arks в манифесте → полный список образов (все
    партии вейпоинта) собирается ОДИН раз, image_count/images_list
    сохраняются в манифест. Арки больше не нужны для скачивания —
    образы адресуются apid'ами (2026-11-11).
    """
    bd = _make_book(tmp_path, arks_count=0, no_arks=True)
    client = FakeFSClient(
        ["ark1", "ark2", "ark3"],
        {"ark1": lambda n: _jpeg_bytes(),
         "ark2": lambda n: _jpeg_bytes(),
         "ark3": lambda n: _jpeg_bytes()},
    )
    job = _run_job(bd, client, _cfg())
    assert job.status["state"] == "done"
    assert client.list_arks_calls == 0
    assert client.enumerate_calls == 1
    assert client.download_calls == ["ark1", "ark2", "ark3"]
    m = json.loads((bd / "manifest.json").read_text(encoding="utf-8"))
    assert m["image_count"] == 3
    assert [e["apid"] for e in m["images_list"]] == \
        ["APID1", "APID2", "APID3"]
    assert m["fs_film"]["dgs"] == "007438182"


# ───────── новый формат ссылок FS (ноябрь 2026): ark без wc ────────────

@pytest.mark.char
def test_new_link_resolves_ark_before_download(tmp_path):
    """Манифест с ark и пустым wc (книга из новой ссылки): «Докачать»
    сначала резолвит wc/cc через client.resolve_ark, потом качает как
    обычно; wc/cc/название книги сохраняются в манифест.
    """
    bd = _make_book(tmp_path, arks_count=0, no_arks=True)
    m = json.loads((bd / "manifest.json").read_text(encoding="utf-8"))
    m.update({"wc": "", "cc": "", "ark": "3:1:3QS7-99Z9-FSYT",
              "link": "https://www.familysearch.org/ark:/61903/3:1:3QS7-99Z9-FSYT?groupId=M99K-6SW"})
    (bd / "manifest.json").write_text(json.dumps(m), encoding="utf-8")

    client = FakeFSClient(
        ["ark1", "ark2"],
        {"ark1": lambda n: _jpeg_bytes(), "ark2": lambda n: _jpeg_bytes()})
    client.resolve_calls: list = []

    def _resolve(ark, cc_hint="", cat="", group_id=""):
        client.resolve_calls.append((ark, cc_hint))
        return {"ok": True, "wc": "QPG2-9ZH:1047421501,1047529201",
                "cc": "1931806", "offset": 24, "results": 60,
                "book_title": "1908 г. Рождения (Ф. 4, о. 176, д. 1384)"}
    client.resolve_ark = _resolve

    job = _run_job(bd, client, _cfg())
    assert job.status["state"] == "done"
    assert client.resolve_calls == [("3:1:3QS7-99Z9-FSYT", "")]
    assert client.enumerate_calls == 1
    m2 = json.loads((bd / "manifest.json").read_text(encoding="utf-8"))
    assert m2["wc"] == "QPG2-9ZH:1047421501,1047529201"
    assert m2["cc"] == "1931806"
    assert m2["fs_book_title"] == "1908 г. Рождения (Ф. 4, о. 176, д. 1384)"
    assert m2["image_count"] == 2
    assert len(m2["images_list"]) == 2


@pytest.mark.char
def test_new_link_resolve_failure_is_clean_error(tmp_path):
    """Резолв не удался (каталог/koha) -> state=error с внятным сообщением,
    list_arks не зовётся."""
    bd = _make_book(tmp_path, arks_count=0, no_arks=True)
    m = json.loads((bd / "manifest.json").read_text(encoding="utf-8"))
    m.update({"wc": "", "cc": "", "ark": "3:1:3QSQ-G99H-C725"})
    (bd / "manifest.json").write_text(json.dumps(m), encoding="utf-8")

    client = FakeFSClient([], {})
    client.resolve_ark = lambda ark, cc_hint="", cat="", group_id="": {
        "ok": False, "error": "образ без контекста книги (каталог koha)"}
    job = _run_job(bd, client, _cfg())
    assert job.status["state"] == "error"
    assert "каталог" in job.status["message"]
    assert client.list_arks_calls == 0