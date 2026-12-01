# -*- coding: utf-8 -*-
"""Ручные книги: инициализация папок и подхват образов с диска.

Сценарий (запрос пользователя, 2026-11-11):
  • пользователь вручную создаёт папку в data/books — бекенд заполняет её
    дефолтной структурой (images/, pages/, index/, manifest.json);
  • пользователь кладёт файлы в images/ (например, скачанные вручную листы) —
    бекенд регистрирует их в манифесте КАК СВЕЖЕСКАЧАННЫЕ образы
    (file/sha256/size/status=ok — ровно как DownloadJob._fetch_one),
    после чего они идут в общий конвейер: нарезка → индексация → поиск.

Слои (PLAN.md §2.1): storage (ManifestStorage) + PIL-валидация; никаких
импортов из app.*.
"""
from __future__ import annotations

import logging
import re
import time
from pathlib import Path

from fsbooks.application.download_book import sha256_file
from fsbooks.ports.storage import ManifestStorage

log = logging.getLogger("fsbooks.application.disk_sync")

IMAGE_SUFFIXES = {".jpg", ".jpeg", ".png"}
_YEAR_RE = re.compile(r"^(.*?)\s*\((\d{4})(?:\s*г(?:од|\.)?)?\)\s*$")


def _is_hidden(name: str) -> bool:
    """Скрытые и служебные имена: .whatever, ~$doc (офисные лок-файлы),
    desktop.ini, Thumbs.db."""
    n = name.lower()
    return (name.startswith(".") or name.startswith("~$")
            or n in ("desktop.ini", "thumbs.db"))


def _default_name_year(folder_name: str) -> tuple[str, str]:
    """«Рыба (1880)» -> («Рыба», «1880»); иначе (имя, «»)."""
    m = _YEAR_RE.match(folder_name.strip())
    if m and (m.group(1) or "").strip():
        return m.group(1).strip(), m.group(2)
    return folder_name.strip(), ""


def init_manual_books(books_dir: Path, storage: ManifestStorage,
                      *, min_age_s: float = 5.0) -> list[str]:
    """Папки books/ без manifest.json → дефолтная структура книги.

    Возвращает список имён созданных книг (для лога/UI). Идемпотентно:
    папки с манифестом не трогаются, скрытые игнорируются. Пустая папка
    и папка с уже разложенными файлами (images/pages/index) обрабатываются
    одинаково — создаётся только недостающее.

    min_age_s: папки моложе этого возраста пропускаются (до следующего
    прохода). Это страховка от гонки с api_books_add/create_book: между
    mkdir и записью манифеста папка на мгновение выглядит «без манифеста»,
    а ещё так мы не трогаем папку, которую пользователь копирует прямо
    сейчас. Для мгновенного отклика в тестах — 0.
    """
    created: list[str] = []
    books_dir = Path(books_dir)
    if not books_dir.is_dir():
        return created
    now = time.time()
    for folder in sorted(books_dir.iterdir()):
        if not folder.is_dir() or _is_hidden(folder.name):
            continue
        if (folder / "manifest.json").exists():
            continue
        if min_age_s > 0:
            try:
                if now - folder.stat().st_mtime < min_age_s:
                    continue
            except OSError:
                continue
        for sub in ("images", "pages", "index"):
            (folder / sub).mkdir(parents=True, exist_ok=True)
        name, year = _default_name_year(folder.name)
        m = {
            "name": name or folder.name,
            "year": year,
            "doc_type": "исповедка",
            "link": "", "wc": "", "cc": "",
            "arks": [], "image_count": 0,
            "no_split_images": [], "images": {},
            "manual": True,
        }
        storage.save(folder, m)
        created.append(folder.name)
        log.info("ручная книга инициализирована: %s", folder.name)
    return created


def _next_free(numbers: set[int], start_from: int) -> int:
    n = start_from
    while n in numbers:
        n += 1
    return n


def adopt_disk_images(book_dir: Path, storage: ManifestStorage,
                      *, stable_recheck: bool = True) -> list[dict]:
    """Незарегистрированные файлы images/ → manifest.images (как свежескачанные).

    Правила:
      • смотрим только файлы .jpg/.jpeg/.png (скрытые и *.tmp пропускаем);
      • уже зарегистрированные (по rec["file"]) пропускаем — идемпотентно;
      • числовое имя («5.jpg», «0007.jpg») занимает номер 5/7, если свободен;
        иначе (и для нечисловых имён) — первый свободный номер;
      • файл обязан открываться как полноценное изображение (PIL open+load)
        и иметь стабильный размер между двумя замерами — недокопированный
        файл не подхватывается, его возьмёт следующий проход;
      • файлы НЕ переименовываются: rec["file"] хранит исходное имя
        (нарезка и БД работают по rec["file"]).

    Возвращает список принятых записей [{"n", "file", "size"}].
    """
    from PIL import Image   # лениво: диск-скан не должен тянуть PIL на импорт

    book_dir = Path(book_dir)
    images_dir = book_dir / "images"
    if not images_dir.is_dir():
        return []
    # Smoke v5.0 поймал: манифеста ещё нет (init_manual_books пропустил
    # молодую папку — анти-гонка с «Добавить книгу»), а storage.load()
    # для отсутствующего файла возвращает {}. Без этой проверки подхват
    # ЗАПИСАЛ бы манифест-калеку: без name/year/manual и без pages/index —
    # книга без названия. Подхват идёт ТОЛЬКО за инициализацией
    # (init → adopt); молодую папку возьмёт следующий проход.
    if not (book_dir / "manifest.json").exists():
        return []
    try:
        m = storage.load(book_dir)
    except Exception as e:
        log.warning("[%s] manifest не читается, подхват пропущен: %s",
                    book_dir.name, e)
        return []
    if not isinstance(m, dict) or not m:
        return []
    images = m.get("images")
    if not isinstance(images, dict):
        images = {}
        m["images"] = images
    registered = {str(rec.get("file", "")).replace("\\", "/")
                  for rec in images.values() if isinstance(rec, dict)}
    numbers: set[int] = set()
    for k in images:
        try:
            numbers.add(int(k))
        except (TypeError, ValueError):
            pass

    adopted: list[dict] = []
    changed = False
    for f in sorted(images_dir.iterdir(), key=lambda p: p.name.lower()):
        if not f.is_file() or _is_hidden(f.name) or f.name.endswith(".tmp"):
            continue
        if f.suffix.lower() not in IMAGE_SUFFIXES:
            continue
        rel = "images/" + f.name
        if rel in registered:
            continue
        # номер: числовое имя, если свободно; иначе первый свободный
        n = None
        stem = f.stem
        if stem.isdigit():
            want = int(stem)
            if 1 <= want <= 99999 and want not in numbers:
                n = want
        if n is None:
            n = _next_free(numbers, max(numbers) + 1 if numbers else 1)
        try:
            size1 = f.stat().st_size
            if size1 <= 0:
                continue
            with Image.open(f) as img:
                img.load()
            if stable_recheck and f.stat().st_size != size1:
                # файл ещё копируется/синхронизируется (OneDrive) — не трогаем
                continue
        except Exception as e:
            log.info("[%s] %s пока не принят (%s) — возьму следующим проходом",
                     book_dir.name, f.name, str(e)[:80])
            continue
        numbers.add(n)
        registered.add(rel)
        images[str(n)] = {
            "file": rel,
            "sha256": sha256_file(f),
            "size": size1,
            "status": "ok",
        }
        adopted.append({"n": n, "file": rel, "size": size1})
        changed = True
        log.info("[%s] образ %d подхвачен с диска: %s (%d КБ)",
                 book_dir.name, n, f.name, size1 // 1024)
    if changed:
        storage.save(book_dir, m)
    return adopted