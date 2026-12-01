# -*- coding: utf-8 -*-
"""Билдер-ноутбуки v6.1.2 (K-DISK): fsbooks-assets + fsbooks-wheels.

Инцидент сборки 2026-11-14: расслоение чтения ФС (страничный кэш
overlayfs) подсунуло генератору СТАРУЮ версию его же исходника — в
билдер wheels попала ячейка с синтаксически битой строкой
``missing =  for m in MUST`` (потерян list-comprehension), и ни один
тест этого не ловил: билдеры лежат ВНЕ тестовых каталогов.

Стражи (по мотивам инцидента):
  1) compile() КАЖДОЙ code-ячейки обоих билдеров — битый синтаксис
     не дойдёт до Kaggle (там это час потерянного Save & Run All);
  2) манифест билдера fsbooks-assets обязан покрывать repo_id,
     которые запрашивает рабочий конвейер (config.DEFAULTS + лестница
     structurer + reader_kansa): непокрытый repo_id тихо вернёт
     K-DISK-1 фолбэк на HF-hub — то есть AGAIN тяжёлое скачивание;
  3) wheels-билдер обязан качать СТРОГО те пины, что ставит рабочий
     ноутбук (vllm/transformers/surya/rfdetr), иначе --no-index
     установка упадёт на версии, которой нет в find-links.
"""
from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
KP = REPO.parent / "kaggle-pkg"


def _builder(name: str) -> Path:
    """Билдер: раскладка песочницы (kaggle-pkg) → зипы пользователя,
    распакованные бок о бок (fsbooks-kaggle) → download песочницы."""
    for cand in (KP / name, REPO.parent / "fsbooks-kaggle" / name,
                 REPO.parents[2] / "download" / name):
        if cand.is_file():
            return cand
    pytest.skip(f"нет билдера {name}")


def _cells(nb_path: Path) -> list[str]:
    """code-ячейки ноутбука как список исходников."""
    nb = json.loads(nb_path.read_text(encoding="utf-8"))
    return ["".join(c["source"]) for c in nb["cells"]
            if c["cell_type"] == "code"]


def _src(nb_path: Path) -> str:
    return "\n".join(_cells(nb_path))


MODELS = "fsbooks_build_models_v612.ipynb"
WHEELS = "fsbooks_build_wheels_v612.ipynb"


@pytest.mark.char
def test_builders_cells_compile():
    """Инцидент 2026-11-14: каждая ячейка обязана компилироваться."""
    for name in (MODELS, WHEELS):
        for i, src in enumerate(_cells(_builder(name))):
            compile(src, f"{name}#cell{i}", "exec"), name


@pytest.mark.char
def test_models_manifest_covers_pipeline_repo_ids():
    """Манифест билдера покрывает ВСЕ repo_id рабочего конвейера.

    K-DISK-1 (фолбэк на HF-hub) — законный запасной выход, но для
    Т4-лестницы он не должен срабатывать: kansa, TrOCR-cyr, 4B/2B
    fp16 обязаны быть в датасете, иначе чистая установка снова качает
    ~12 ГБ моделей (пусть и в transient /kaggle/tmp).
    """
    src = _src(_builder(MODELS))
    must = [
        "Kansallisarkisto/cyrillic-large-handwritten",
        "cyrillic-trocr/trocr-handwritten-cyrillic",
        "Qwen/Qwen3-VL-4B-Instruct",
        "Qwen/Qwen3-VL-2B-Instruct",
    ]
    for repo in must:
        assert repo in src, f"манифест билдера не содержит {repo}"
    # опциональные AWQ (sm80+): упоминаются как опция с флагом
    assert "INCLUDE_AWQ" in src, "нет ячейки-опции AWQ"
    assert "cyankiwi/Qwen3-VL-8B-Instruct-AWQ-4bit" in src
    # rfdetr .pth + surya + cloudflared — те же имена, что в резолвере
    assert "rfdetr_text_seg_model_202510.pth" in src
    assert "text_detection/2025_02_28" in src
    assert "cloudflared-linux-amd64" in src
    assert '"dataset": "fsbooks-assets"' in src
    assert '"version": "6.1.2"' in src


@pytest.mark.char
def test_models_builder_validates_before_dataset():
    """Билдер НЕ должен отпускать битый датасет: валидация манифеста
    (каждый путь существует и непуст) идёт assert'ом до подсказки
    «New Dataset» — иначе в датасет уедет пустышка и рабочий ноутбук
    молча уйдёт на HF-hub (K-DISK-1) вместо локальных весов."""
    src = _src(_builder(MODELS))
    assert "битые записи манифеста" in src
    assert "assert not bad" in src
    # веса каждой HF-модели проверяются на месте
    assert "нет весов (safetensors/bin)" in src


@pytest.mark.char
def test_wheels_builder_pins_match_notebook():
    """Пины wheels-билдера == пины установки рабочего ноутбука.

    Ячейка 1b рабочего ноутбука ставит vllm==0.11.1 (несёт torch
    2.9.0), потом transformers==4.57.6, surya-ocr==0.13.1 без deps,
    rfdetr==1.9.4 без deps + спаренная пара torch/torchvision для
    rfdetr_env. Любое расхождение = --no-index не найдёт пакет."""
    src = _src(_builder(WHEELS))
    for pin in ("vllm==0.11.1", "transformers==4.57.6",
                "surya-ocr==0.13.1", "rfdetr==1.9.4",
                "torch==2.9.0", "torchvision==0.24.0",
                "transformers==5.22.2"):
        assert pin in src, f"пин {pin} пропал из wheels-билдера"
    # surya и rfdetr — БЕЗ deps (иначе притащат чужой torch)
    assert "dl('--no-deps', 'surya-ocr==0.13.1')" in src
    assert "dl('--no-deps', 'rfdetr==1.9.4')" in src
    # маркер датасета
    assert '"dataset": "fsbooks-wheels"' in src
    # список MUST валидируется (регресс инцидента: сломанная строка
    # была именно в этой валидации)
    assert "missing = [m for m in MUST" in src
    assert "assert not missing" in src


@pytest.mark.char
def test_wheels_builder_must_list_covers_stack():
    """MUST-список финальной валидации — не пустышка: ключевые пакеты
    стека обязаны быть в нём, иначе тихая неполная поставка."""
    src = _src(_builder(WHEELS))
    m = re.search(r"MUST = \[(.*?)\]", src, re.S)
    assert m, "нет списка MUST"
    must = m.group(1)
    for pkg in ("vllm", "torch", "transformers", "surya", "rfdetr",
                "fastapi", "opencv", "Pillow"):
        assert pkg.lower() in must.lower(), f"MUST не проверяет {pkg}"
