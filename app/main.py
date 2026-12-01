"""app/main.py — FastAPI: веб-интерфейс и REST API всего конвейера.

Запуск: python run.py  →  http://127.0.0.1:8000
"""
from __future__ import annotations

import json
import logging
import logging.handlers
import re
import shutil
import threading
import urllib.parse
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException, UploadFile
from fastapi import File, Form
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from . import config as cfgmod
from . import prepare as prepare_mod
from .diskwatch import BookDiskWatcher
from .db import Database
from .downloader import (
    DownloadJob,
    card_filename,
    create_book,
    legacy_card_filename,
    load_manifest,
    parse_image_range,
    safe_folder_name,
)
from .fs import FSClient, exchange_code, gen_pkce, parse_link
from .indexer import GatewayClient, IndexJob
from .search import SearchIndex, do_search
from fsbooks.application.disk_sync import adopt_disk_images
from fsbooks.infra import telemetry as telemetry_mod
from fsbooks.infra.storage.manifest import FileManifestStorage

log = logging.getLogger("fsbooks")

# v6.3.1 (K-TEL-005..009): версия локального бэкенда — видна в /api/state
# и в телеметрии (event app_start), чтобы по присланным логам точно
# знать, каким билдом они сняты.
BACKEND_VERSION = "6.3.3"


# --------------------------------------------------------------------------
class Jobs:
    """Фоновые задачи: одна на книгу + одна глобальная индексация."""

    def __init__(self) -> None:
        self.book_jobs: dict[int, dict] = {}     # book_id -> {'download': Thread, 'prepare': …}
        self.book_stops: dict[int, dict] = {}    # book_id -> {'download': Event, …}
        self.index_job: IndexJob | None = None
        self.index_stop: threading.Event | None = None
        self._lock = threading.Lock()

    def busy(self, book_id: int, kind: str) -> bool:
        with self._lock:
            j = self.book_jobs.get(book_id, {}).get(kind)
            return bool(j and j.is_alive())

    def start_if_free(self, book_id: int, kinds: tuple[str, ...],
                       kind: str, thread: threading.Thread,
                       stop: threading.Event) -> bool:
        """FIX-10 (аудит 2026-11-07): атомарные «проверить занятость +
        зарегистрировать». Раньше busy() и start_book_job() были двумя
        вызовами — двойной клик «Докачать» успевал запустить ДВЕ джобы на
        одну книгу (параллельная запись одних images/NNNN.jpg и
        manifest.json с потерей sha-записей).
        """
        with self._lock:
            for k in kinds:
                j = self.book_jobs.get(book_id, {}).get(k)
                if j and j.is_alive():
                    return False
            self.book_jobs.setdefault(book_id, {})[kind] = thread
            self.book_stops.setdefault(book_id, {})[kind] = stop
            return True

    def start_book_job(self, book_id: int, kind: str, thread: threading.Thread,
                       stop: threading.Event) -> None:
        with self._lock:
            self.book_jobs.setdefault(book_id, {})[kind] = thread
            self.book_stops.setdefault(book_id, {})[kind] = stop

    def stop_all_book(self, book_id: int) -> None:
        with self._lock:
            for ev in self.book_stops.get(book_id, {}).values():
                ev.set()


JOBS = Jobs()
DB: Database | None = None
SEARCH: SearchIndex | None = None
WATCHER: BookDiskWatcher | None = None


def _disk_busy() -> bool:
    """Идут ли сейчас задачи, пишущие в books/ (тогда watcher молчит)."""
    if JOBS.index_job is not None and JOBS.index_job.is_alive():
        return True
    # v6.1.1 (BUG-04, аудит 2026-11-14): фоновый BookDiskWatcher звал
    # _disk_busy() без блокировки, пока Jobs.start_if_free/start_book_job
    # мутировали JOBS.book_jobs под JOBS._lock → RuntimeError "dictionary
    # changed size during iteration" в потоке ватчера. Снимаем снапшот
    # ссылок под тем же локом.
    with JOBS._lock:
        active = [j for kinds in JOBS.book_jobs.values()
                  for j in kinds.values()]
    for j in active:
        if j.is_alive():
            return True
    return False


def _sync_after_disk_change() -> None:
    """Пересборка БД + пометка поиска после изменения на диске."""
    try:
        DB.sync_from_disk()
    except Exception:
        log.exception("sync_from_disk (после диска/нарезки)")
    if SEARCH is not None:
        SEARCH.mark_dirty()


class _AutoSliceDownloadJob(DownloadJob):
    """v6.2.0 (UI-SLICE-1, п.6 ТЗ): скачивание → СРАЗУ автонарезка страниц
    (кнопка «Нарезать» удалена из UI).

    Оба этапа идут в ОДНОМ потоке (слот JOBS «download» держит оба вида),
    поэтому между «скачалось» и «режется» нет щели, где /api/state
    показал бы книгу «без задач» (гонки с UI исключены). По завершении
    нарезки БД пересобирается и поиск помечается — как у кнопки «заново».

    «Стоп» прерывает оба этапа: остановленное скачивание НЕ нарезается
    (явная воля пользователя прервать всё; докачанные ранее образы будут
    нарезаны при следующем скачивании/подхвате или кнопкой «заново»).
    """

    def __init__(self, book_id: int, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._book_id = book_id

    def run(self) -> None:
        super().run()          # фаза 1: скачивание (status как раньше)
        state = self.status.get("state")
        if state == "stopped" or str(state).startswith("needs_"):
            return              # стоп/нет доступа — нарезать нечего нового
        # фаза 2: автонарезка всего скачанного
        self._set(kind="prepare", state="running",
                  message="нарезаю страницы…", n=0, count=0)
        try:
            stats = prepare_mod.prepare_book(
                self.book_dir, self.cfg, force=False, stop=self.stop)
            self._set(kind="prepare", state="done",
                      message=(f"страниц: {stats['processed'] + stats['skipped']}"
                               f" (развёрнутых: {stats['split']},"
                               f" целых: {stats['whole']},"
                               f" пропущено: {stats['skipped']},"
                               f" битых: {stats['broken']})"))
        except Exception as e:
            log.exception("[%s] автонарезка после скачивания упала",
                          self.book_dir.name)
            self._set(kind="prepare", state="error",
                      message=str(e)[:200])
        _sync_after_disk_change()


def _make_prepare_job(book: dict, force: bool, stop: threading.Event):
    """Фоновая нарезка книги. v6.2.0: общий путь для автонарезки
    (после скачивания / подхвата файлов / загрузки через сайт) и
    аварийной кнопки «заново»."""
    cfg = cfgmod.load()

    class PrepareJob(threading.Thread):
        def __init__(self):
            super().__init__(daemon=True)
            self.status = {"state": "running", "message": ""}

        def run(self):
            try:
                self.status = {"state": "running",
                               "message": "нарезаю страницы…"}
                stats = prepare_mod.prepare_book(
                    DB.books_dir / book["folder"], cfg, force=force,
                    stop=stop)   # FIX-9: «Стоп» реально останавливает нарезку
                self.status = {"state": "done",
                               "message": f"страниц: {stats['processed'] + stats['skipped']}"
                                          f" (развёрнутых: {stats['split']}, целых: {stats['whole']},"
                                          f" пропущено: {stats['skipped']}, битых: {stats['broken']})"}
            except Exception as e:
                log.exception("prepare failed")
                self.status = {"state": "error", "message": str(e)[:200]}
            _sync_after_disk_change()

    return PrepareJob()


def _start_prepare(book_id: int, force: bool = False) -> bool:
    """Запустить нарезку книги в фоне (если книга свободна).
    Возвращает True, если задача реально запущена."""
    book = DB.book_by_id(book_id)
    if not book:
        return False
    stop = threading.Event()
    job = _make_prepare_job(book, force, stop)
    if not JOBS.start_if_free(book_id, ("download", "prepare"),
                              "prepare", job, stop):
        return False
    job.start()
    return True


def _maybe_autoprepare_adopted(folders: list[str]) -> None:
    """v6.2.0 (UI-SLICE-1, п.6 ТЗ): watcher подхватил образы в images/
    (файлы положили руками / загружены с сайта) — нарезать страницы
    СРАЗУ, без кнопки «Нарезать». Busy-книги пропускаем: их нарежет
    собственная задача."""
    for folder in folders or []:
        book_id = DB.book_id_by_folder(folder)
        if book_id is None:
            continue
        if _start_prepare(book_id):
            log.info("[auto-prepare] подхваченные образы книги «%s» режутся "
                     "автоматически", folder)


def setup_logging(logs_dir: Path) -> None:
    logs_dir.mkdir(parents=True, exist_ok=True)
    fmt = logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s")
    root = logging.getLogger("fsbooks")
    root.setLevel(logging.INFO)
    if root.handlers:
        return
    fh = logging.handlers.RotatingFileHandler(
        logs_dir / "app.log", maxBytes=2_000_000, backupCount=5, encoding="utf-8")
    fh.setFormatter(fmt)
    root.addHandler(fh)
    sh = logging.StreamHandler()
    sh.setFormatter(fmt)
    root.addHandler(sh)


def make_client(cfg: dict) -> FSClient:
    sec = cfgmod.load_secrets()
    return FSClient(sec["fs"].get("cookie", ""), sec["fs"].get("token", ""),
                    timeout=int(cfg.get("fs", {}).get("timeout_sec", 60)))


# ==========================================================================
# API
# ==========================================================================

app = FastAPI(title="FS Books")


# ------------------------------------------------------------------- модели
class SecretsIn(BaseModel):
    fs_cookie: str = ""
    fs_token: str = ""
    gateway_api_key: str = ""


class ConfigIn(BaseModel):
    text: str


class PatchIn(BaseModel):
    updates: dict[str, Any]


class AuthCodeIn(BaseModel):
    callback: str


class BookIn(BaseModel):
    link: str
    name: str
    year: str = ""
    doc_type: str = "исповедка"


class PrepareIn(BaseModel):
    force: bool = False


class IndexStartIn(BaseModel):
    book_ids: list[int]
    mode: str = "new"          # new | range | force
    ranges: str = ""
    base_url: str = ""         # можно поменять URL шлюза прямо тут
    ai_mode: str = ""          # "" = из конфига; иначе htr | htr+vlm (конвейер v2.1)


class GatewayUrlIn(BaseModel):
    """v6.3.2 (S-3): живая смена URL туннеля — ядро Kaggle перезапущено,
    trycloudflare выдал новое имя, а индексация стоит на паузе (S-2).
    Обновляем конфиг и РАБОЧИЙ клиент без перезапуска бэкенда."""
    url: str


class SearchIn(BaseModel):
    q: str = ""                 # Problem 2 (п.6): единое поле «что искать» —
                                # токены ищутся везде (персоны/места/годы/текст)
    f: str = ""
    i: str = ""
    o: str = ""
    place: str = ""
    uezd: str = ""
    gubernia: str = ""
    year: str = ""
    text: str = ""             # полнотекстовый поиск по строкам HTR (v2.1)
    book_ids: list[int] | None = None
    fuzzy: int = -1     # -1 = брать из config.yaml; 0 = только точные совпадения


class DownloadIn(BaseModel):
    range: str = ""            # "" (всё) | "20-100" | "5"


# ------------------------------------------------------------------ состояние
@app.get("/api/state")
def api_state() -> dict:
    # ручные папки/файлы в data/books подхватываются на каждом опросе
    # состояния (фронт ходит сюда раз в 3 с): watcher троттлится внутри
    # и не трогает диск, пока идут задачи
    if WATCHER is not None:
        try:
            poll = WATCHER.poll()
            # v6.2.0 (п.6 ТЗ): файлы, положенные в images/ руками,
            # нарезаются автоматически (кнопка «Нарезать» удалена)
            adopted = (poll or {}).get("adopted_folders")
            if adopted and not _disk_busy():
                _maybe_autoprepare_adopted(adopted)
        except Exception:
            log.exception("disk watcher poll")
    cfg = cfgmod.load()
    sec = cfgmod.load_secrets()
    books = []
    for bid, st in DB.book_stats().items():
        b = st["book"]
        job = None
        for kind in ("download", "prepare"):
            j = JOBS.book_jobs.get(bid, {}).get(kind)
            if j and j.is_alive():
                job = {"kind": kind, **(j.status if hasattr(j, "status") else {})}
                break
        if job is None:
            # v6.2.0: «хвостовой» статус последнего скачивания показываем
            # ТОЛЬКО для ошибок доступа (needs_cookie/needs_token/error) —
            # пользователь должен видеть причину остановки. Успешное
            # скачивание теперь сразу переходит в автонарезку, а «done»
            # после завершения всех задач не должен вечно висеть бейджем.
            j = JOBS.book_jobs.get(bid, {}).get("download")
            if j and hasattr(j, "status") and str(
                    j.status.get("state", "")).startswith(("needs_", "error")):
                job = {"kind": "download", **j.status}
        # v6.3.3 (FIX-D2): живой прогресс скачивания — БД молчит, пока
        # по книге идёт задача (diskwatcher не пишет при живых jobs),
        # и «скачано N/M» стояло до конца задачи (журнал багов
        # 2026-11-20, п. 2). Подмешиваем счётчики самой задачи: они
        # обновляются после каждого образа.
        images, images_ok = st["images"], st["images_ok"]
        if job and job.get("kind") == "download" \
                and job.get("state") == "running":
            try:
                images = max(images, int(job.get("count") or 0))
                images_ok = max(images_ok, int(job.get("n") or 0))
            except (TypeError, ValueError):
                pass
        books.append({
            "id": bid, "folder": b["folder"], "name": b["name"],
            "year": b["year"], "doc_type": b["doc_type"],
            "link": b["link"], "wc": b["wc"], "cc": b["cc"],
            "image_count": b["image_count"] or images,
            "images": images, "images_ok": images_ok,
            "images_broken": st["images_broken"],
            "pages": st["pages"], "cards": st["cards"], "cards_ok": st["cards_ok"],
            "records": st.get("records", 0),
            "flagged_lines": st.get("flagged_lines", 0),
            "job": job,
        })
    idx = None
    if JOBS.index_job is not None:
        idx = dict(JOBS.index_job.status)
    return {
        "backend_version": BACKEND_VERSION,
        "books": books,
        "index_job": idx,
        "gateway_base_url": cfg.get("ai", {}).get("base_url", ""),
        "gateway_model": cfg.get("ai", {}).get("model", "a"),
        "gateway_pipeline": cfg.get("ai", {}).get("pipeline", "v1"),
        "gateway_mode": cfg.get("ai", {}).get("mode", "htr+vlm"),
        "auth": {
            "cookie_set": bool(sec["fs"].get("cookie")),
            "token_set": bool(sec["fs"].get("token")),
            "api_key_set": bool(sec["gateway"].get("api_key")),
        },
        "fuzzy_default": int(cfg.get("search", {}).get("fuzzy_threshold", 80)),
        "max_results": int(cfg.get("search", {}).get("max_results", 500)),
    }


# ------------------------------------------------------------------ конфиг/секреты
@app.get("/api/config")
def api_config_get() -> dict:
    return {"text": cfgmod.config_text()}


@app.post("/api/config")
def api_config_post(body: ConfigIn) -> dict:
    old_norm = cfgmod.load().get("normalization", {})
    try:
        cfgmod.save_text(body.text)
    except Exception as e:
        raise HTTPException(400, f"config.yaml не сохранён: {e}")
    # FS-BUG-009: варианты нормализации применяются СРАЗУ (раньше — только
    # после «Пересобрать базу», т.к. set_variants звался лишь из sync_from_disk)
    # v6.1.1 (BUG-02, аудит 2026-11-14): обновляем fsbooks.domain.normalization
    # — именно его используют app/db.py, репозитории, search/lexicon/ingest.
    # Раньше обновлялся только фасад app.normalize → split-brain: правила
    # действовали лишь после рестарта или «Пересобрать базу» вопреки ответу API.
    from .normalize import set_variants as _old_set_variants
    from fsbooks.domain.normalization import set_variants
    new_norm = cfgmod.load().get("normalization", {})
    try:
        set_variants(new_norm)
        _old_set_variants(new_norm)
    except Exception:
        log.exception("normalization не применена")
    # FIX-1 (аудит 2026-11-07): было SEARCH.dirty = True — property без
    # сеттера => AttributeError ПОСЛЕ успешного сохранения (500).
    SEARCH.mark_dirty()
    hint = ""
    if old_norm != new_norm:
        hint = ("normalization изменён: новые правила уже действуют для запросов; "
                "чтобы перенормировать ПРИНЯТЫЕ карточки, нажми «Пересобрать базу»")
    return {"ok": True, "hint": hint}


@app.post("/api/config/patch")
def api_config_patch(body: PatchIn) -> dict:
    try:
        cfgmod.patch(body.updates)
    except Exception as e:
        raise HTTPException(400, f"правка не сохранена: {e}")
    # FS-BUG-009: и точечная правка обновляет нормализацию и поисковый индекс
    # v6.1.1 (BUG-02): синхронизируем и domain, и фасад (см. api_config_post)
    from .normalize import set_variants as _old_set_variants
    from fsbooks.domain.normalization import set_variants
    try:
        _norm_cfg = cfgmod.load().get("normalization", {})
        set_variants(_norm_cfg)
        _old_set_variants(_norm_cfg)
    except Exception:
        log.exception("normalization не применена")
    SEARCH.mark_dirty()
    return {"ok": True}


@app.get("/api/secrets")
def api_secrets_get() -> dict:
    sec = cfgmod.load_secrets()
    return {
        "fs": {"cookie_set": bool(sec["fs"].get("cookie")),
               "token_set": bool(sec["fs"].get("token"))},
        "gateway": {"api_key_set": bool(sec["gateway"].get("api_key"))},
    }


@app.post("/api/secrets")
def api_secrets_post(body: SecretsIn) -> dict:
    sec = cfgmod.load_secrets()
    if body.fs_cookie.strip():
        sec["fs"]["cookie"] = body.fs_cookie.strip()
    if body.fs_token.strip():
        sec["fs"]["token"] = body.fs_token.strip()
    if body.gateway_api_key.strip():
        sec["gateway"]["api_key"] = body.gateway_api_key.strip()
    cfgmod.save_secrets(sec)
    log.info("секреты обновлены (кука=%s, токен=%s, ключ=%s)",
             bool(sec["fs"]["cookie"]), bool(sec["fs"]["token"]),
             bool(sec["gateway"]["api_key"]))
    return {"ok": True}


# ------------------------------------------------------------------ FamilySearch auth
@app.post("/api/fs/auth_url")
def api_fs_auth_url() -> dict:
    pkce = gen_pkce()
    sec = cfgmod.load_secrets()
    sec["fs"]["pkce"] = {"verifier": pkce["verifier"], "state": pkce["state"]}
    cfgmod.save_secrets(sec)
    return {"url": pkce["url"],
            "hint": "открой ссылку, войди в FamilySearch, разреши доступ; браузер "
                    "уйдёт на 127.0.0.1:53682/callback?code=... — страница НЕ "
                    "откроется, это норма. Скопируй ВЕСЬ адрес из строки браузера "
                    "и вставь в поле ниже."}


@app.post("/api/fs/auth_code")
def api_fs_auth_code(body: AuthCodeIn) -> dict:
    sec = cfgmod.load_secrets()
    pkce = sec["fs"].get("pkce") or {}
    verifier = pkce.get("verifier", "")
    if not verifier:
        raise HTTPException(400, "сначала сгенерируй ссылку авторизации")
    res = exchange_code(body.callback, verifier)
    if not res.get("ok"):
        raise HTTPException(400, res.get("error", "обмен не удался"))
    sec["fs"]["token"] = res["token"]
    sec["fs"]["pkce"] = {}
    cfgmod.save_secrets(sec)
    client = make_client(cfgmod.load())
    chk = client.check_token()
    return {"ok": True, "token_check": chk}


@app.post("/api/fs/check")
def api_fs_check() -> dict:
    cfg = cfgmod.load()
    client = make_client(cfg)
    token = client.check_token()
    # проверка куки — по первому ark первой книги, если есть
    ark = None
    cc = str(cfg.get("fs", {}).get("default_cc", "2156334"))
    for folder in sorted(DB.books_dir.iterdir()):
        # FIX-12 (аудит 2026-11-07): один битый manifest.json любой книги
        # раньше ронял весь /api/fs/check в 500.
        try:
            m = load_manifest(folder)
        except Exception:
            log.warning("fs/check: manifest не читается: %s", folder.name)
            continue
        if m.get("arks"):
            ark, cc = m["arks"][0], str(m.get("cc", cc))
            break
    cookie = client.check_cookie(ark, cc)
    return {"token": token, "cookie": cookie}


# ------------------------------------------------------------------ книги
@app.post("/api/books/add")
def api_books_add(body: BookIn) -> dict:
    if not body.name.strip():
        raise HTTPException(400, "укажи название книги")
    cfg = cfgmod.load()
    parsed = parse_link(body.link, str(cfg.get("fs", {}).get("default_cc", "2156334")))
    if not parsed.get("ok"):
        raise HTTPException(400, parsed.get("error", "ссылка не разобрана"))
    extra: dict = {}
    # Новый формат ссылок (ноябрь 2026): ark + groupId, без wc.
    # Контекст (wc/cc) добываем через бета-API images/{ark} — анонимно.
    if parsed.get("needs_resolve"):
        resolver = make_client(cfg)
        # v6.3.3 (FIX-C): groupId из ссылки передаётся в резолвер —
        # книга = та группа, которая открыта в просмотрщике FS
        r = resolver.resolve_ark(parsed["ark"], parsed.get("cc", ""),
                                 cat=parsed.get("cat", ""),
                                 group_id=parsed.get("group_id", ""))
        if not r.get("ok"):
            raise HTTPException(400, r.get("error", "ссылка не разрешалась"))
        parsed["wc"] = r.get("wc") or ""
        parsed["cc"] = str(r.get("cc") or parsed.get("cc") or "")
        extra = {"ark": parsed["ark"],
                 "fs_group_id": parsed.get("group_id", ""),
                 "fs_cat": parsed.get("cat", ""),
                 "fs_image_index": r.get("offset"),
                 "fs_book_title": r.get("book_title", "")}
        # KOHA-книги (cat=koha:…): вейпоинт-контекста нет, koha-просмотрщик
        # считает ВЕСЬ фильм (живая проверка: 749 = размер фильма) — режим
        # film, RMS-группы для koha не включаются.
        # GRID/OLIB-группы: границы даст RMS-оркестрация на этапе скачивания.
        if r.get("mode") == "film":
            extra["fs_mode"] = "film"
            extra["fs_film_dgs"] = r.get("film_dgs", "")
            extra["fs_apid"] = r.get("apid", "")
        elif r.get("mode") == "group":
            extra["fs_mode"] = "group"
            extra["fs_group_rms_id"] = r.get("group_id", "")
            extra["fs_group_total"] = r.get("group_total", 0)
            extra["fs_apid"] = r.get("apid", "")
        # v6.3.3 (FIX-C): в логе — ЧТО именно станет книгой (группа из
        # ссылки vs раздел арка), чтобы неожиданные «68 страниц вместо
        # 688» были видны сразу при добавлении книги
        if r.get("mode") == "group":
            what = (f"группа {r.get('group_id')}"
                    + (f" (запрошена {r.get('requested_group_id')})"
                       if r.get("requested_group_id")
                       and r.get("requested_group_id") != r.get("group_id")
                       else "")
                    + f": {r.get('group_total', 0)} образов")
        elif r.get("mode") == "film":
            what = f"весь фильм {r.get('film_dgs', '?')}"
        else:
            what = (f"раздел арка wc={parsed['wc'] or '?'}"
                    + (f" (группа {parsed.get('group_id')} из ссылки "
                       "не нашлась — см. лог)" if parsed.get("group_id")
                       else ""))
        log.info("новая ссылка разрешена: ark=%s -> wc=%s cc=%s «%s», "
                 "образ №%s в фильме, книга = %s",
                 parsed["ark"], parsed["wc"], parsed["cc"],
                 r.get("book_title"), r.get("offset"), what)
    if not parsed.get("cc"):
        parsed["cc"] = str(cfg.get("fs", {}).get("default_cc", "2156334"))
    folder = safe_folder_name(body.name, body.year)
    book_dir = DB.books_dir / folder
    if book_dir.exists():
        raise HTTPException(400, f"папка «{folder}» уже есть — выбери другое "
                                 f"название или удали папку вручную")
    create_book(book_dir, body.name.strip(), body.year, body.doc_type,
                body.link.strip(), parsed["wc"], parsed["cc"],
                extra=extra or None)
    DB.sync_from_disk()
    SEARCH.mark_dirty()
    log.info("книга добавлена: %s (wc=%s cc=%s)", folder, parsed["wc"], parsed["cc"])
    return {"ok": True, "folder": folder}


@app.post("/api/books/{book_id}/download")
def api_books_download(book_id: int, body: DownloadIn | None = None) -> dict:
    book = DB.book_by_id(book_id)
    if not book:
        raise HTTPException(404, "книга не найдена")
    # ручная книга (папка создана руками, без ссылки FS): качать нечего —
    # заполняется файлами в images/, бекенд подхватывает их сам
    try:
        m = load_manifest(DB.books_dir / book["folder"])
    except Exception:
        m = {}
    if (m.get("manual") or (not m.get("link") and not m.get("wc")
                             and not m.get("ark"))):
        raise HTTPException(400, "это ручная книга — скачивание с FamilySearch "
                                 "для неё не запускается. Клади листы в "
                                 "images/ (jpg/png), бекенд подхватит их "
                                 "сам как свежескачанные")
    if JOBS.busy(book_id, "download") or JOBS.busy(book_id, "prepare"):
        raise HTTPException(409, "по этой книге уже идёт задача")
    cfg = cfgmod.load()
    client = make_client(cfg)
    if not client.token:
        raise HTTPException(400, "нет бета-токена — пройди авторизацию выше")
    if not client.cookie:
        raise HTTPException(400, "нет куки fssessionid — вставь её выше")
    # Problem 2 (п.4): диапазон скачивания — "" = всё, "20-100" = с 20 по 100
    rng = parse_image_range((body.range if body else None) or "")
    if rng is None and (body and body.range and body.range.strip()):
        raise HTTPException(400, "диапазон не понятен: пиши «20-100», «5» "
                                 "или оставь пустым (всё)")
    stop = threading.Event()
    job = _AutoSliceDownloadJob(book_id, DB.books_dir / book["folder"], client,
                                 cfg, stop, image_range=rng)
    if not JOBS.start_if_free(book_id, ("download", "prepare"),
                              "download", job, stop):
        raise HTTPException(409, "по этой книге уже идёт задача")
    job.start()
    # v6.2.0: страницы нарежутся автоматически сразу после скачивания
    log.info("книга %s: скачивание запущено, нарезка последует автоматически",
             book["folder"])
    return {"ok": True, "range": f"{rng[0]}–{rng[1]}" if rng else ""}


@app.delete("/api/books/{book_id}")
def api_books_delete(book_id: int) -> dict:
    """Problem 2 (п.1): удалить книгу — папку с диска и записи из БД.

    Сначала останавливаем задачи книги (если идут), потом rmtree — БД
    чистится каскадом при sync_from_disk (FIX-8: база есть зеркало диска).
    """
    book = DB.book_by_id(book_id)
    if not book:
        raise HTTPException(404, "книга не найдена")
    JOBS.stop_all_book(book_id)
    # дождаться остановки живых задач (коротко: они завершают текущий шаг)
    for kind in ("download", "prepare"):
        j = JOBS.book_jobs.get(book_id, {}).get(kind)
        if j and j.is_alive():
            j.join(timeout=10)
    book_dir = DB.books_dir / book["folder"]
    try:
        shutil.rmtree(book_dir)
    except FileNotFoundError:
        pass
    except Exception as e:
        raise HTTPException(500, f"папку книги удалить не удалось: {e} — "
                                 "закрой файлы/проводник и попробуй снова")
    DB.sync_from_disk()
    SEARCH.mark_dirty()
    log.info("книга удалена: %s", book["folder"])
    return {"ok": True, "folder": book["folder"]}


@app.post("/api/books/{book_id}/prepare")
def api_books_prepare(book_id: int, body: PrepareIn) -> dict:
    """Аварийная перенарезка «✂ заново» (force) или обычный проход —
    общий путь с автонарезкой (_start_prepare). Кнопки «Нарезать» в UI
    больше нет: обычная нарезка происходит автоматически."""
    book = DB.book_by_id(book_id)
    if not book:
        raise HTTPException(404, "книга не найдена")
    if not _start_prepare(book_id, force=body.force):
        raise HTTPException(409, "по этой книге уже идёт задача")
    return {"ok": True}


@app.get("/api/books/{book_id}/pages")
def api_book_pages(book_id: int) -> dict:
    book = DB.book_by_id(book_id)
    if not book:
        raise HTTPException(404, "книга не найдена")
    pages = DB.book_pages(book_id)
    return {"pages": pages[:2000]}


# ------------------------------------------------------------------ индексация
@app.get("/api/gateway/health")
def api_gateway_health(url: str = "") -> dict:
    cfg = cfgmod.load()
    base = (url or cfg.get("ai", {}).get("base_url", "")).strip()
    if not base:
        raise HTTPException(400, "URL шлюза не задан")
    sec = cfgmod.load_secrets()
    client = GatewayClient(base, sec["gateway"].get("api_key", ""), cfg)
    return client.health()


@app.post("/api/index/start")
def api_index_start(body: IndexStartIn) -> dict:
    if JOBS.index_job and JOBS.index_job.is_alive():
        raise HTTPException(409, "индексация уже идёт")
    if not body.book_ids:
        raise HTTPException(400, "выбери хотя бы одну книгу")
    books = []
    for bid in body.book_ids:
        b = DB.book_by_id(int(bid))
        if not b:
            raise HTTPException(404, f"книга {bid} не найдена")
        # FIX-3 (аудит 2026-11-07): раньше индексацию можно было запустить
        # во время перенарезки той же книги — IndexJob читал pages/*.jpg,
        # которые prepare в этот момент перезаписывал (битые карточки).
        if JOBS.busy(int(bid), "download") or JOBS.busy(int(bid), "prepare"):
            raise HTTPException(409, f"по книге {bid} идёт скачивание/нарезка")
        books.append({"id": b["id"], "folder": b["folder"],
                      "doc_type": b["doc_type"]})
    # FS-BUG-010: сначала ВСЕ проверки, и только потом запись в config.yaml —
    # раньше ai.base_url записывался до валидации mode/ai_mode, и неуспешный
    # запрос (400) успевал изменить конфиг
    if body.mode not in ("new", "range", "force"):
        raise HTTPException(400, "mode: new | range | force")
    if body.mode == "range" and not body.ranges.strip():
        raise HTTPException(400, "укажи диапазон, например: 5-40, 42, 55-L")
    if body.ai_mode and body.ai_mode not in ("htr", "htr+vlm"):
        raise HTTPException(400, "ai_mode: htr | htr+vlm")
    cfg = cfgmod.load()
    new_base = body.base_url.strip() or cfg.get("ai", {}).get("base_url", "").strip()
    if not new_base:
        raise HTTPException(400, "URL шлюза (cloudflare) не задан")
    if body.base_url.strip() and body.base_url.strip() != cfg.get("ai", {}).get("base_url"):
        cfgmod.patch({"ai.base_url": body.base_url.strip()})
        cfg = cfgmod.load()
    sec = cfgmod.load_secrets()
    client = GatewayClient(cfg["ai"]["base_url"],
                           sec["gateway"].get("api_key", ""), cfg)
    # Problem 2: pre-flight — туннель мёртв ещё ДО старта (умер за ночь,
    # ноутбук выключен) => раньше все страницы уходили в ретраи по 3+9 с.
    # Теперь — мгновенный отказ с подсказкой. VLM-даун не блокирует:
    # страницы уйдут в htr-режим (vlm.ok=False в карточке).
    h = client.health()
    if not h.get("ok"):
        raise HTTPException(400, f"шлюз не готов: {h.get('msg')} — проверь, "
                                 "что ноутбук Kaggle запущен и URL туннеля "
                                 "актуален (кнопка «Проверить шлюз»)")
    stop = threading.Event()
    # FS-BUG-002: по завершении индексации поисковый индекс узнаёт о новых
    # карточках (без этого поиск отдаёт устаревшие результаты до пересборки)
    job = IndexJob(DB, books, client, cfg, body.mode, body.ranges, stop,
                   ai_mode=body.ai_mode,
                   on_finish=SEARCH.mark_dirty)
    JOBS.index_job = job
    JOBS.index_stop = stop
    job.start()
    return {"ok": True}


@app.post("/api/index/stop")
def api_index_stop() -> dict:
    # FS-BUG-001: останавливаем ТОЛЬКО индексацию. Скачивание/нарезка книг
    # останавливаются своей кнопкой «Стоп» у конкретной книги.
    if JOBS.index_stop:
        JOBS.index_stop.set()
    return {"ok": True}


@app.post("/api/index/gateway")
def api_index_gateway(body: GatewayUrlIn) -> dict:
    """v6.3.2 (S-3): смена URL туннеля БЕЗ перезапуска бэкенда.

    Прогон 2026-11-17: два падения ядра Kaggle = два новых адреса
    trycloudflare = два ручных перезапуска бэкенда (8,9 и 26,9 мин
    простоя). Теперь: URL пишется в config.yaml и, если индексация
    жива (в т.ч. на паузе S-2), — в её клиент; health-watcher
    просыпается и проверяет новый адрес немедленно."""
    url = (body.url or "").strip()
    if not url:
        raise HTTPException(400, "URL не задан")
    if not url.startswith(("http://", "https://")):
        raise HTTPException(400, "URL должен начинаться с http(s)://")
    cfgmod.patch({"ai.base_url": url})
    applied = False
    state = ""
    if JOBS.index_job and JOBS.index_job.is_alive():
        JOBS.index_job.update_gateway_url(url)
        applied = True
        state = str(dict(JOBS.index_job.status).get("state") or "")
    return {"ok": True, "applied_to_running_job": applied,
            "job_state": state}


@app.post("/api/books/{book_id}/stop")
def api_book_stop(book_id: int) -> dict:
    """FS-BUG-001: остановка скачивания/нарезки КОНКРЕТНОЙ книги."""
    if not DB.book_by_id(book_id):
        raise HTTPException(404, "книга не найдена")
    JOBS.stop_all_book(book_id)
    return {"ok": True}


@app.get("/api/index/status")
def api_index_status() -> dict:
    if JOBS.index_job is None:
        return {"state": "idle"}
    return dict(JOBS.index_job.status)


# ------------------------------------------------------------------ ручная загрузка книги (v6.2.0, UI-UP-1, п.7 ТЗ)
_IMAGE_SUFFIXES = (".jpg", ".jpeg", ".png")


@app.post("/api/books/upload")
async def api_books_upload(
    name: str = Form(""),
    year: str = Form(""),
    doc_type: str = Form("исповедка"),
    files: list[UploadFile] | None = File(None),
) -> dict:
    """Третий способ добавления книги (п.7 ТЗ): файлы образов прямо
    с сайта. Файлы проверяются как изображения, складываются в images/
    под последовательными номерами (0001.jpg…), регистрируются в
    манифесте, книга появляется в списке и АВТОМАТИЧЕСКИ нарезается
    на страницы (кнопка «Нарезать» не нужна). Способы (a) по ссылке и
    (b) вручную в папку остаются."""
    name = (name or "").strip()
    if not name:
        raise HTTPException(400, "укажи название книги")
    if not files:
        raise HTTPException(400, "приложи хотя бы один файл образа (jpg/png)")
    # прочитать и проверить ВСЕ файлы до записи на диск (валидация целиком:
    # книга не должна появиться наполовину)
    from io import BytesIO
    from PIL import Image
    payloads: list[tuple[str, bytes]] = []
    for f in files:
        fname = (f.filename or "").strip()
        if Path(fname).suffix.lower() not in _IMAGE_SUFFIXES:
            raise HTTPException(400, f"«{fname}» — не изображение "
                                     f"(jpg/png; файлы не приняты)")
        data = await f.read()
        try:
            with Image.open(BytesIO(data)) as im:
                im.verify()
        except Exception:
            raise HTTPException(400, f"«{fname}» не читается как "
                                     f"изображение (файл не принялся)")
        payloads.append((fname, data))
    folder = safe_folder_name(name, year)
    book_dir = DB.books_dir / folder
    if book_dir.exists():
        raise HTTPException(400, f"папка «{folder}» уже есть — выбери другое "
                                 f"название или удали её в списке книг")
    create_book(book_dir, name, year, doc_type or "исповедка",
                link="", wc="", cc="")
    # последовательная нумерация в порядке отправленных файлов (алфавит)
    for n, (fname, data) in enumerate(sorted(payloads, key=lambda p: p[0]),
                                     start=1):
        suffix = Path(fname).suffix.lower() or ".jpg"
        (book_dir / "images" / f"{n:04d}{suffix}").write_bytes(data)
    # зарегистрировать образы в манифесте (как свежескачанные) и показать
    # книгу в БД немедленно
    adopt_disk_images(book_dir, FileManifestStorage())
    DB.sync_from_disk()
    SEARCH.mark_dirty()
    book_id = DB.book_id_by_folder(folder)
    if book_id is not None and _start_prepare(book_id):
        log.info("книга %s: загружена с сайта, нарезается автоматически",
                 folder)
    return {"ok": True, "folder": folder}


def _bbox_is_pixels(bb: Any) -> bool:
    """Problem 2 (п.3): bbox в пикселях, а не долях [0..1]?

    Нормализованный bbox не бывает больше 1.0; пиксельный почти всегда
    имеет координату > 1.5 (картинки меньше 2px не бывает).
    """
    return (isinstance(bb, (list, tuple)) and len(bb) == 4
            and all(isinstance(v, (int, float)) and not isinstance(v, bool)
                    for v in bb)
            and max(abs(float(v)) for v in bb) > 1.5)


@app.get("/api/page/{book_id}/{page_id}")
def api_page(book_id: int, page_id: str) -> dict:
    detail = DB.page_detail(book_id, page_id)
    if not detail:
        raise HTTPException(404, "страница не найдена")
    # Problem 2 (п.3): старые карточки (v2.1, CRNN-ридер) кладут bbox
    # ПИКСЕЛЯМИ — на проверке квадратики уезжали за страницу и «выделяли
    # непонятно что». Нормализуем по реальному размеру файла страницы:
    # UI рисует рамки процентами от [0..1].
    lines = detail.get("lines") or []
    if any(_bbox_is_pixels(l.get("bbox")) for l in lines):
        page_file = (DB.books_dir / detail["page"]["folder"]
                     / detail["page"]["file"])
        try:
            from PIL import Image
            with Image.open(page_file) as im:
                w, h = im.size
            if w > 0 and h > 0:
                for l in lines:
                    bb = l.get("bbox")
                    if _bbox_is_pixels(bb):
                        l["bbox"] = [round(bb[0] / w, 5), round(bb[1] / h, 5),
                                     round(bb[2] / w, 5), round(bb[3] / h, 5)]
        except Exception:
            log.exception("bbox: страницу %s не открыть для нормализации",
                          page_id)
    # полная карточка с диска — метаданные моделей, vlm_notes и пр.
    # FS-BUG-006: имя файла — единый card_filename() (с паддингом),
    # плюс фолбэк на старое имя без паддинга для карточек прошлых версий
    card = {}
    m = re.match(r"^(\d+)(?:-([LR]))?$", page_id, re.IGNORECASE)
    if m:
        card_path = (DB.books_dir / detail["page"]["folder"] / "index"
                     / card_filename(page_id))
        if not card_path.exists():
            legacy = legacy_card_filename(page_id)
            if legacy:
                card_path = (DB.books_dir / detail["page"]["folder"]
                             / "index" / legacy)
        if card_path.exists():
            try:
                card = json.loads(card_path.read_text(encoding="utf-8"))
            except Exception:
                card = {}
    detail["card"] = card
    detail["image_url"] = "/files/books/" + urllib.parse.quote(
        detail["page"]["folder"]) + "/" + detail["page"]["file"]
    # v6.1 (P2-10): словарь книги — редкие сущности, похожие на частые
    # (расстояние 1–2, та же первая буква): «вероятно, опечатка → вариант».
    # Только флаги для UI — уверенные не трогаем автоматически
    try:
        from fsbooks.application.lexicon import (
            book_lexicon_hints, page_entities_from_records)
        p2 = [p for r in (detail.get("records") or [])
               for p in (r.get("persons") or [])]
        entities = page_entities_from_records(
            detail.get("records") or [], p2)
        detail["lexicon_hints"] = book_lexicon_hints(DB, book_id, entities)
    except Exception:                                  # pragma: no cover
        log.exception("lexicon hints")
        detail["lexicon_hints"] = []
    return detail


# ------------------------------------------------------------------ поиск
@app.post("/api/search")
def api_search(body: SearchIn) -> dict:
    cfg = cfgmod.load()
    q = body.model_dump()
    q["max_results"] = int(cfg.get("search", {}).get("max_results", 500))
    if q.get("fuzzy", -1) < 0:  # -1 = «не присылали» → берём из конфига
        q["fuzzy"] = int(cfg.get("search", {}).get("fuzzy_threshold", 80))
    return do_search(SEARCH, q)


# ------------------------------------------------------------------ база/логи
@app.get("/api/telemetry/export")
def api_telemetry_export() -> dict:
    """v6.3.1 (K-TEL-009): собрать всю локальную телеметрию в zip.

    Кнопка «Скачать телеметрию» в табе «Логи»: zip с data/logs/telemetry/
    (indexer/client/search jsonl) + всеми *.log* — прислать владельцу
    для разбора после прогона (тот же контракт, что у ячейки 9 ноутбука).
    """
    logs_dir = DB.logs_dir
    extra = []
    try:
        extra = sorted(logs_dir.glob("*.log*")) if logs_dir.exists() else []
    except Exception:                                    # pragma: no cover
        log.exception("telemetry export: сбор логов")
    res = telemetry_mod.export_zip(logs_dir / "telemetry_local.zip",
                                   extra=extra)
    if not res.get("ok"):
        raise HTTPException(500, "не удалось собрать телеметрию")
    log.info("telemetry export: %s (%s файлов)", res["path"], res["files"])
    return res


@app.post("/api/db/rebuild")
def api_db_rebuild() -> dict:
    # сначала подхват ручных папок/файлов (force: даже если что-то занято)
    if WATCHER is not None:
        try:
            WATCHER.poll(force=True)
        except Exception:
            log.exception("disk watcher poll (rebuild)")
    stats = DB.sync_from_disk()
    SEARCH.mark_dirty()
    return {"ok": True, "stats": stats}


@app.get("/api/logs")
def api_logs() -> dict:
    files = []
    if DB.logs_dir.exists():
        for f in sorted(DB.logs_dir.glob("*.log*"), reverse=True):
            files.append({"name": f.name, "size": f.stat().st_size})
    return {"files": files}


@app.get("/api/logs/tail")
def api_logs_tail(name: str, lines: int = 200) -> dict:
    p = DB.logs_dir / name
    if not p.exists() or ".." in name or "/" in name or "\\" in name:
        raise HTTPException(404, "нет такого лога")
    # FIX-11 (аудит 2026-11-07): lines=0/-N раньше означало [-0:] = ВЕСЬ
    # файл (до 2 МБ в ответе); огромные значения — то же самое.
    lines = max(1, min(int(lines), 5000))
    try:
        text = p.read_text(encoding="utf-8", errors="replace")
    except Exception:
        raise HTTPException(500, "лог не читается")
    tail = "\n".join(text.splitlines()[-lines:])
    return {"text": tail}


# ------------------------------------------------------------------ стартап
@app.on_event("startup")
def on_startup() -> None:
    global DB, SEARCH, WATCHER
    cfg = cfgmod.load()
    data = cfgmod.data_dir(cfg)
    setup_logging(data / "logs")
    # v6.3.1 (K-TEL-005..009): включить тихую телеметрию локального
    # бэкенда (до этого вызова все писатели — no-op). Первое событие
    # фиксирует версию и каталог данных — по нему понятно, каким
    # билдом сняты присланные логи.
    tel_dir = telemetry_mod.init(data / "logs" / "telemetry")
    if tel_dir is not None:
        telemetry_mod.get_writer("indexer_telemetry").log(
            "app_start", backend_version=BACKEND_VERSION,
            data_dir=str(data))
    if DB is None:
        DB = Database(data)
    SEARCH = SearchIndex(DB)
    # v6.2.0 (BUG-SRCH-2): каждая сохранённая карточка немедленно
    # помечает поисковый индекс «грязным» — повторный «Поиск» без
    # перезагрузки вкладки видит новые страницы ещё во время индексации
    DB.on_card_saved = lambda book_id, page_id: SEARCH.mark_dirty()
    # ручные книги: папки без манифеста → дефолтная структура; файлы в
    # images/ → манифест (как свежескачанные). Первый проход — с force,
    # дальше watcher живёт в /api/state
    WATCHER = BookDiskWatcher(DB.books_dir, is_busy=_disk_busy,
                              on_change=_sync_after_disk_change)
    try:
        poll = WATCHER.poll(force=True)
        # v6.2.0 (UI-SLICE-1): образы, лежавшие в images/ к моменту старта,
        # нарезаются сразу (кнопка «Нарезать» удалена)
        adopted = (poll or {}).get("adopted_folders")
        if adopted:
            _maybe_autoprepare_adopted(adopted)
    except Exception:
        log.exception("первичный проход disk watcher")
    DB.sync_from_disk()
    log.info("=== FS Books запущен: %s ===", data)


# Статика: сначала API-маршруты выше, потом файлы.
_web = Path(__file__).resolve().parent.parent / "web"
if _web.exists():
    app.mount("/web", StaticFiles(directory=str(_web), html=True), name="web")

_data = cfgmod.data_dir(cfgmod.load())
app.mount("/files", StaticFiles(directory=str(_data)), name="files")


@app.get("/")
def index() -> FileResponse:
    return FileResponse(_web / "index.html")