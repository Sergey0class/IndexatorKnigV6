# -*- coding: utf-8 -*-
"""Локальные тяжёлые артефакты из приватного Kaggle Dataset (v6.1.2, K-DISK).

Проблема (инцидент ENOSPC 2026-11-14): чистая установка v6.1.1 занимала
~19,5 ГБ в /kaggle/working (квота ~20 ГБ) — pip-стек pylibs + rfdetr_env
+ hf_cache + cloudflared. Любая запись поверх (скачали туннель, кэш,
БД) падала «[Errno 28] No space left on device».

Решение: тяжёлые СТАТИЧНЫЕ артефакты (модели, wheels, cloudflared)
один раз собираются билдер-ноутбуком в приватный Kaggle Dataset
(лимит 200 ГБ) и монтируются read-only в /kaggle/input/<slug>/.
Манифест manifest.json описывает соответствие repo_id → каталог:

    {
      "dataset": "fsbooks-assets",
      "version": "6.1.2",
      "models": {
        "Kansallisarkisto/cyrillic-large-handwritten": "models/kansa",
        ...
      },
      "surya_det": "models/surya-det",
      "rfdetr_pth": "models/rfdetr/rfdetr_text_seg_model_202510.pth",
      "cloudflared": "bin/cloudflared"
    }

Правила (K-DISK-1..3):
  K-DISK-1  полный фолбэк: датасет не приаттачен / в манифесте нет
            repo_id / каталог не существует → резолвер возвращает
            исходный repo_id, загрузчик качает с HF-hub как раньше
            (в transient-кэш /kaggle/tmp/hf_cache);
  K-DISK-2  манифест ищется по env FSBOOKS_ASSETS (абсолютный путь —
            тесты) → иначе /kaggle/input/*/manifest.json с полем
            dataset == "fsbooks-assets";
  K-DISK-3  каталоги read-only: резолвер только ЧИТАЕТ пути, ничего
            не пишет в /kaggle/input (Kaggle монтирует ro).

Имена локальных каталогов сохраняют подстроки «qwen3-vl» и «awq» —
на них завязаны лестница кандидатов structurer (_is_awq/_is_qwen3_vl)
и фильтрация AWQ на sm<80.
"""
from __future__ import annotations

import json
import os
from functools import lru_cache
from pathlib import Path

DATASET_MARKER = "fsbooks-assets"

# Точка монтирования датасетов Kaggle (read-only)
INPUT_ROOT = Path("/kaggle/input")


@lru_cache(maxsize=1)
def find_assets_root() -> Path | None:
    """Корень приаттаченного датасета fsbooks-assets или None.

    Порядок: env FSBOOKS_ASSETS (явный путь, для тестов/локальной
    отладки) → /kaggle/input/*/manifest.json с dataset == маркеру.
    Ошибки чтения/парсинга глотаем — это кэш-ускоритель, а не критический
    путь: при любом сомнении возвращаем None (фолбэк K-DISK-1 на HF-hub).
    """
    env = os.environ.get("FSBOOKS_ASSETS", "")
    if env:
        p = Path(env)
        return p if (p / "manifest.json").is_file() else None
    try:
        for mf in sorted(INPUT_ROOT.glob("*/manifest.json")):
            try:
                manifest = json.loads(
                    mf.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            if manifest.get("dataset") == DATASET_MARKER:
                return mf.parent
    except OSError:
        pass
    return None


@lru_cache(maxsize=1)
def assets_manifest() -> dict:
    """Манифест датасета (пустой dict, если датасета нет)."""
    root = find_assets_root()
    if root is None:
        return {}
    try:
        return json.loads((root / "manifest.json").read_text(
            encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def local_model_dir(repo_id: str) -> Path | None:
    """Локальный каталог модели по repo_id или None (K-DISK-1).

    Возвращаем путь ТОЛЬКО если каталог существует и непуст — иначе
    загрузчик должен качать с HF-hub, а не падать на пустом каталоге.
    """
    if not repo_id or repo_id.startswith(("/", ".")):
        # уже локальный путь или мусор — не резолвим
        return None
    entry = assets_manifest().get("models", {}).get(repo_id, "")
    if not entry:
        return None
    root = find_assets_root()
    if root is None:
        return None
    p = root / entry
    if p.is_dir() and any(p.iterdir()):
        return p
    return None


def resolve_model(repo_id: str) -> str:
    """repo_id → локальный путь из датасета, иначе сам repo_id.

    Единая точка для kansa/TrOCR (from_pretrained), vLLM (LLM(model=…))
    и любых других HF-загрузчиков: и HF, и vLLM нативно принимают
    локальный каталог со снапшотом модели.
    """
    local = local_model_dir(repo_id)
    return str(local) if local else repo_id


def local_surya_det() -> Path | None:
    """Чекпоинт surya-детектора (s3://text_detection/2025_02_28 целиком)
    из датасета — для DetectionPredictor(checkpoint=…)."""
    entry = assets_manifest().get("surya_det", "")
    if not entry:
        return None
    root = find_assets_root()
    if root is None:
        return None
    p = root / entry
    if p.is_dir() and any(p.iterdir()):
        return p
    return None


def local_rfdetr_pth() -> Path | None:
    """.pth-чекпоинт rfdetr из датасета (rfdetr_text_seg_model_202510.pth)."""
    entry = assets_manifest().get("rfdetr_pth", "")
    if not entry:
        return None
    root = find_assets_root()
    if root is None:
        return None
    p = root / entry
    if p.is_file() and p.stat().st_size > 0:
        return p
    return None


def local_cloudflared() -> Path | None:
    """Бинарник cloudflared из датасета (bin/cloudflared)."""
    entry = assets_manifest().get("cloudflared", "")
    if not entry:
        return None
    root = find_assets_root()
    if root is None:
        return None
    p = root / entry
    if p.is_file() and p.stat().st_size > 0:
        return p
    return None


def assets_summary() -> str:
    """Короткая сводка для логов/health: что нашлось в датасете."""
    man = assets_manifest()
    if not man:
        return "нет (модели — с HF-hub, как в v6.1.1)"
    n = len(man.get("models", {}))
    return (f"{man.get('dataset')} v{man.get('version', '?')} "
            f"({n} моделей, surya={'да' if local_surya_det() else 'нет'}, "
            f"rfdetr={'да' if local_rfdetr_pth() else 'нет'}, "
            f"cloudflared={'да' if local_cloudflared() else 'нет'})")