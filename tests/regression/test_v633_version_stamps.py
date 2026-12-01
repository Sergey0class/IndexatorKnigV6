"""v6.3.3 (патчи боевого прогона 2026-11-20): версионный инвариант.

Наследие инцидента v6.3.2 (репак 2026-11-18): первая сборка подняла
BACKEND_VERSION (app/main.py), но метки пакета fsbooks_kaggle остались
6.3.1 — инвариант «версия одна» (VERSION_MAP_RU.txt) был нарушен.

Тест пинит АБСОЛЮТНОЕ значение всех меток релиза и их равенство между
собой: патч, поднимающий одну метку без остальных, падает здесь же.
Файл переименован под текущий релиз (v6.3.3), маркеры старых имён
документированы в VERSION_MAP_RU.txt.
"""
from __future__ import annotations

import json
from pathlib import Path

RELEASE = "6.3.3"
REPO = Path(__file__).resolve().parents[2]


def test_release_version_stamps():
    from fsbooks_kaggle import VERSION
    from fsbooks_kaggle.config import CONFIG_VERSION
    from fsbooks_kaggle.deploy.acceptance import ACCEPTANCE_VERSION
    from fsbooks_kaggle.gateway.app import VERSION as GATEWAY_VERSION

    assert VERSION == RELEASE, "fsbooks_kaggle.VERSION"
    assert CONFIG_VERSION == RELEASE, "fsbooks_kaggle.config.CONFIG_VERSION"
    assert ACCEPTANCE_VERSION == RELEASE, "acceptance.ACCEPTANCE_VERSION"
    assert GATEWAY_VERSION == RELEASE, "gateway.VERSION"


def test_backend_version_matches_kaggle_package():
    """Инвариант VERSION_MAP: локальный бэкенд и Kaggle-пакет — одна
    версия релиза (раньше проверялось только равенство внутри пакета)."""
    import importlib.util

    from fsbooks_kaggle import VERSION

    spec = importlib.util.spec_from_file_location(
        "fsbooks_app_main_version_probe", REPO / "app" / "main.py"
    )
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    # не исполняем модуль (FastAPI-приложение): читаем константу парсингом
    src = (REPO / "app" / "main.py").read_text(encoding="utf-8")
    marker = 'BACKEND_VERSION = "'
    i = src.index(marker) + len(marker)
    backend_version = src[i: src.index('"', i)]
    assert backend_version == RELEASE, "app/main.py BACKEND_VERSION"
    assert VERSION == backend_version


def test_notebook_metadata_version():
    """metadata ноутбука == версии пакета (проверяется новейший
    kaggle_htr_v6*.ipynb в kaggle/ репозитория)."""
    from fsbooks_kaggle import VERSION

    import re

    def ver(p: Path):
        m = re.search(r"v(\d+)\.(\d+)\.(\d+)", p.name)
        return tuple(map(int, m.groups())) if m else (0, 0, 0)

    nbs = sorted((REPO / "kaggle").glob("kaggle_htr_v6*.ipynb"), key=ver)
    assert nbs, "в kaggle/ нет ноутбука"
    nb = json.loads(nbs[-1].read_text(encoding="utf-8"))
    assert nb["metadata"].get("kaggle_htr_version") == VERSION
