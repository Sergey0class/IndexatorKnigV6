# -*- coding: utf-8 -*-
"""app/config.py — загрузка/сохранение config.yaml и secrets.yaml.

config.yaml правится руками или из веба; при программной правке отдельных
ключей (ruamel.yaml round-trip) комментарии файла сохраняются.
"""
from __future__ import annotations

import copy
import logging
import os
import threading
from pathlib import Path
from typing import Any

import yaml as _pyyaml
from ruamel.yaml import YAML as _RYAML

log = logging.getLogger("fsbooks.config")

ROOT = Path(__file__).resolve().parent.parent
CONFIG_PATH = ROOT / "config.yaml"
SECRETS_PATH = ROOT / "secrets.yaml"

_lock = threading.Lock()

DEFAULTS: dict[str, Any] = {
    "web": {"host": "127.0.0.1", "port": 8000},
    "paths": {"data_dir": "data"},
    "fs": {
        "default_cc": "2156334",
        "timeout_sec": 60,
        "pause_page": 1.5,
        "pause_every": 10,
        "pause_group": 8.0,
        "ban_pause_min": 12,
    },
    "downloader": {"retries": 3, "min_image_bytes": 20000, "verify_sha_on_resume": True},
    "prepare": {
        # v6.1 (P0-4, backend_config_v6_patch.md): 0 — титулы/обложки тоже
        # режем (v5.3.2 пропускал первые 2 образа целиком — развороты
        # уходили на Kaggle неразрезанными)
        "no_split_first": 0,
        # Problem 2 (п.5): порог разворота. Было 1.6 — развороты Казани
        # (aspect 1.31–1.67) НЕ резались и уходили на Kaggle целыми
        # (боевой лог: split=0, whole=60) — страдало и качество чтения.
        # 1.15 отделяет развороты от одиночных листов (~0.7–0.9).
        "aspect_min": 1.15,
        # v6.1 (P1-4): умная резка разворота — корешок ищется в окне
        # 0.42–0.58 ширины (вертикальная медиана яркости + глубина тени
        # >= spine_min_depth), split_fraction = откат при неуверенности;
        # перекрытие split_overlap страхует строки у сгиба
        "smart_split": True,
        "split_window": 0.08,
        "spine_min_depth": 15.0,
        "split_overlap": 0.025,
        "split_fraction": 0.5,
        "crop_bottom_px": 0,
        "jpeg_quality": 92,
    },
    "indexer": {
        "concurrency": 2,
        # K-OPT-001: не меньше лимита шлюза v2.1 (600+900+120=1620 с) + запас;
        # при 420 клиент рвал связь, пока шлюз ещё работал → ложные «ошибки»
        "timeout_sec": 1680,
        "retries": 2,
        "bad_json_retries": 1,
        # v6.1 (P0-4, аудит A4): 1800 -> 4000 — половинки 1885×2787
        # уходили на Kaggle как 1215×1800 (42% пикселей), детекция шла
        # по 1800-копии, калибровка min_line_h=18 (под 2600) вырезала
        # живые строки. 4000 = не ресайзить: encode_gateway ридера сам
        # приведёт к 2600 для детекции, кропы идут из оригинала
        "max_image_side": 4000,
        "jpeg_quality": 88,
        # Problem 2 (v5.0): асинхронный режим + рубильник связи
        "use_async": True,          # /ocr/async + опрос результата (короткие
                                    # запросы — Cloudflare не рвёт 524)
        "poll_interval": 3,         # период опроса результата, с
        "poll_fail_tolerance": 8,   # сколько подряд неудачных опросов терпим
        # v6.3.3 (FIX-B2): 5 → 2 — порог ПАУЗЫ при ошибках связи подряд.
        # Инцидент 2026-11-20 (Ефановка, 8-L/8-R): ядро Kaggle умерло,
        # в полёте было 2 страницы (concurrency=2) — серия дошла только
        # до 2 из 5, пауза S-2 не включилась, обе страницы записались
        # ошибками. 2 подряд связных сбоя = туннель лежит ≥24 с
        # (poll_fail_tolerance уже пережил мигание) — это пауза с
        # health-watcher'ом и авто-возобновлением, а не «ошибка».
        "fail_streak_stop": 2,
        # v6.3.3 (FIX-B1): сколько раз страница, упавшая от потери
        # связи, возвращается в очередь БЕЗ карточки ошибки (волна
        # дозапуска подберёт после восстановления туннеля)
        "requeue_attempts": 3,
    },
    "ai": {
        "base_url": "",
        "api_path": "/ocr",
        "health_path": "/health",
        "model": "a",
        "max_tokens": 6144,
        "temperature": 0.0,
        "seed": 1234,
        "pipeline": "v2.1",   # v1 (kaggle_t4_vlm_server) | v2.1 (kaggle_htr_v2_1)
        "mode": "htr+vlm",    # конвейер v2.1: htr | htr+vlm
    },
    # v6.1 (P0-3, аудит A3): ЗЕРКАЛО полных профилей шлюза Kaggle
    # (fsbooks_kaggle/config.py PROFILES). Раньше здесь был один голый
    # default [f,i,o,settlement] — index_book._profile_for брал его для
    # doc_type=исповедка/метрика/ревизия и ОТПРАВЛЯЛ на шлюз: override с
    # fields побеждал встроенный профиль шлюза, и инструкция исповедки
    # (age/age_prev/relation, «два столбца возрастов НЕ путай») никогда
    # не доходила до VLM. Теперь дефолты бекенда = профиль шлюза; своя
    # секция profiles в config.yaml по-прежнему перекрывает (merge).
    "profiles": {              # профили типов книг для конвейера v2.1
        "исповедка": {
            "unit": "семья/двор",
            "fields": ["household_no", "settlement", "f", "i", "o",
                       "age", "age_prev", "relation", "notes"],
            "instruction": (
                "Документ: исповедная роспись. Таблица: семьи по дворам.\n"
                "ЗАПИСЬ = одна семья/двор. Заголовок селения («деревня …», "
                "«село …») — не запись: вынеси его в settlement ПОСЛЕДУЮЩИХ "
                "записей, пока не встретится следующий заголовок.\n"
                "У каждого человека: фамилия/имя/отчество КАК НАПИСАНО "
                "(включая ъ, ѣ, і), age — возраст по исповеди за нынешний "
                "год, age_prev — за прошлый (два столбца возрастов, НЕ "
                "путай), relation — отношение к главе (глава, жена, сын, "
                "дочь, вдова, приёмыш…).\n"
                "Духовенство в начале — отдельные записи (relation="
                "духовенство).\n"
                "Каждое поле снабди source_lines — номерами строк-"
                "источников из списка ниже. Нечитаемо или нет — null (не "
                "выдумывай). НЕ исправляй текст строк."
            ),
        },
        "метрика": {
            "unit": "запись о событии",
            "fields": ["event_type", "date", "f", "i", "o", "role",
                       "settlement", "notes"],
            "instruction": (
                "Документ: метрическая книга (рождения/браки/смерти по "
                "месяцам).\nЗАПИСЬ = одно событие. event_type: рождение|"
                "брак|смерть. date — дата события как написано. Всех людей "
                "записи выноси в persons с ролью role: младенец, отец, "
                "мать, восприемник, венчающийся, умерший, причастник, "
                "священник…\n"
                "У каждого человека: f = фамилия, i = ИМЯ (личное: Анна, "
                "Иван), o = отчество. Слова «жена», «мать», «дочь», «сын», "
                "«девица» — НЕ имя: их место в relation, не в i/o. «жена "
                "его Анна Никифорова» → i = Анна, o = Никифорова, "
                "relation = жена. У РАЗНЫХ людей записи — РАЗНЫЕ ф/и/о: "
                "не дублируй одно ФИО на младенца, отца и мать (прогон "
                "2026-11-17, страница 6-R).\n"
                "Имена КАК НАПИСАНО. Каждое поле — source_lines. Нечитаемо "
                "— null."
            ),
        },
        "ревизия": {
            "unit": "домохозяйство",
            "fields": ["household_no", "f", "i", "o", "age", "age_prev",
                       "relation", "notes"],
            "instruction": (
                "Документ: ревизская сказка. ЗАПИСЬ = одно домохозяйство "
                "(двор).\nage — возраст по текущей ревизии, age_prev — по "
                "предыдущей (два столбца, НЕ путай). Отмеченных «умер», "
                "«отбышл» и т.п. — в notes, человека из persons НЕ "
                "удаляй.\n"
                "Фамилия бывает только у главы или отсутствует — это "
                "нормально (\"\"). Имена КАК НАПИСАНО. Каждое поле — "
                "source_lines. Нечитаемо — null."
            ),
        },
        "default": {"unit": "запись", "fields": ["f", "i", "o", "settlement"],
                    "instruction": ""},
    },
    "search": {"fuzzy_threshold": 80, "max_results": 500},
    "normalization": {
        "enabled": True,
        "variants": [
            ["степан", "стефан"],
            ["иван", "иоанн"],
            ["федор", "феодор"],
            ["матвей", "матфей"],
            ["савелий", "савва"],
            ["аксинья", "аксиния"],
            ["дарья", "дария"],
            ["мария", "марья"],
            ["пелагея", "полагаия"],
            ["евдокия", "авдотья"],
        ],
    },
    "prompts": {"base": "", "hints": {"default": ""}},
}


def _deep_merge(base: dict, override: dict) -> dict:
    out = copy.deepcopy(base)
    for k, v in (override or {}).items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = _deep_merge(out[k], v)
        else:
            out[k] = v
    return out


# v6.3.3 (FIX-B2, урок K-CFG-001): миграция СМЕНИВШИХСЯ дефолтов в
# config.yaml пользователя. Инцидент 2026-11-20: fail_streak_stop=5
# (дефолт v6.3.2, записанный в config.yaml при первом запуске) молча
# перекрывал бы новый дефолт 2 — пауза S-2 не включалась бы и после
# обновления. Значение, РАВНОЕ старому дефолту, пользователь не менял
# руками — заменяем на новый; любые другие значения не трогаем.
# Идемпотентно: после миграции значение уже равно новому дефолту.
_LOCAL_MIGRATIONS: list[tuple[tuple[str, ...], object, object]] = [
    (("indexer", "fail_streak_stop"), 5, 2),
]


def _migrate_file_defaults(data: dict) -> list[str]:
    """Провести миграции дефолтов в словаре config.yaml (на месте).

    Возвращает список применённых ключей (для лога/телеметрии).
    """
    applied: list[str] = []
    for path, old, new in _LOCAL_MIGRATIONS:
        d: dict = data
        ok = True
        for k in path[:-1]:
            if not isinstance(d.get(k), dict):
                ok = False
                break
            d = d[k]
        if not ok:
            continue
        last = path[-1]
        if d.get(last) == old:
            d[last] = new
            applied.append(".".join(path))
    return applied


def load() -> dict:
    """Конфиг: файл поверх значений по умолчанию (без записи на диск).

    v6.3.3: перед слиянием проводятся миграции сменённых дефолтов
    (_LOCAL_MIGRATIONS) — иначе старый config.yaml молча отключал бы
    новые исправления (урок K-CFG-001 у Kaggle-конфига).
    """
    data: dict = {}
    if CONFIG_PATH.exists():
        try:
            data = _pyyaml.safe_load(CONFIG_PATH.read_text(encoding="utf-8")) or {}
        except Exception as e:
            raise RuntimeError(f"config.yaml не читается: {e}")
        if isinstance(data, dict) and data:
            applied = _migrate_file_defaults(data)
            if applied:
                log.info("config.yaml: миграция дефолтов v6.3.3: %s "
                         "(было: fail_streak_stop=5 — пауза не включалась "
                         "при concurrency=2)", ", ".join(applied))
    cfg = _deep_merge(DEFAULTS, data)
    # Абсолютный путь к данным можно задать переменной окружения (для тестов).
    env_data = os.environ.get("FS_BOOKS_DATA")
    if env_data:
        cfg["paths"]["data_dir"] = env_data
    return cfg


def data_dir(cfg: dict) -> Path:
    d = Path(cfg["paths"]["data_dir"])
    if not d.is_absolute():
        d = ROOT / d
    d.mkdir(parents=True, exist_ok=True)
    return d


def config_text() -> str:
    if CONFIG_PATH.exists():
        return CONFIG_PATH.read_text(encoding="utf-8")
    return _pyyaml.safe_dump(DEFAULTS, allow_unicode=True, sort_keys=False)


def save_text(text: str) -> None:
    """Валидация + запись config.yaml (текст приходит из веб-редактора)."""
    parsed = _pyyaml.safe_load(text)  # бросит исключение, если YAML битый
    if not isinstance(parsed, dict):
        raise ValueError("config.yaml должен быть словарём (ключ: значение)")
    with _lock:
        CONFIG_PATH.write_text(text, encoding="utf-8")


def patch(updates: dict[str, Any]) -> None:
    """Точечная правка ключей вида {'ai.base_url': '...'} с сохранением комментариев."""
    with _lock:
        ry = _RYAML()
        ry.preserve_quotes = True
        if CONFIG_PATH.exists():
            data = ry.load(CONFIG_PATH.read_text(encoding="utf-8")) or {}
        else:
            data = {}
        for path, value in updates.items():
            keys = str(path).split(".")
            d = data
            for k in keys[:-1]:
                if not isinstance(d.get(k), dict):
                    d[k] = {}
                d = d[k]
            d[keys[-1]] = value
        with open(CONFIG_PATH, "w", encoding="utf-8") as f:
            ry.dump(data, f)


# --------------------------------------------------------------------------
# secrets.yaml: кука fssessionid, бета-токен, API-ключ шлюза, PKCE-служебное
# --------------------------------------------------------------------------

DEFAULT_SECRETS: dict[str, Any] = {
    "fs": {"cookie": "", "token": "", "pkce": {}},
    "gateway": {"api_key": ""},
}


def load_secrets() -> dict:
    data: dict = {}
    if SECRETS_PATH.exists():
        try:
            data = _pyyaml.safe_load(SECRETS_PATH.read_text(encoding="utf-8")) or {}
        except Exception:
            data = {}
    return _deep_merge(DEFAULT_SECRETS, data)


def save_secrets(secrets: dict) -> None:
    with _lock:
        SECRETS_PATH.write_text(
            _pyyaml.safe_dump(secrets, allow_unicode=True, sort_keys=False),
            encoding="utf-8",
        )