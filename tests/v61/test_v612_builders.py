# -*- coding: utf-8 -*-
"""K-DISK (v6.1.2): контракт билдер-ноутбуков ↔ рабочий ноутбук.

Билдеры (fsbooks_build_models_v612 / fsbooks_build_wheels_v612) собирают
приватные датасеты Kaggle один раз; рабочий ноутбук kaggle_htr_v6 потом
ставит окружение offline (--no-index) и резолвит модели из manifest.json.
Эти тесты фиксируют ДВЕ связи, которые иначе ловятся только в бою:

  (a) манифест билдера моделей ↔ deploy/models_local: каждый repo_id
      из лестницы config.DEFAULTS (+kansa/cross) резолвится в ЛОКАЛЬНЫЙ
      путь на мок-структуре, собранной ровно из манифеста билдера;
  (b) pip-спеки установочной ячейки рабочего ноутбука ↔ dl-спеки
      билдера wheels: всякий пакет, который рабочий ноутбук ставит
      offline, билдер обязан был скачать (иначе --no-index упадёт
      «No matching distribution» уже на Kaggle).
"""
from __future__ import annotations

import ast
import json
import os
import re
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO_ROOT))

from fsbooks_kaggle import config as kcfg                     # noqa: E402
from fsbooks_kaggle.deploy import models_local                # noqa: E402


def _find(name: str) -> Path | None:
    """Билдер: kaggle-pkg рядом с бекендом (раскладка песочницы) →
    fsbooks-kaggle рядом (зипы пользователя, распакованные бок о бок) →
    download песочницы."""
    cands = [
        REPO_ROOT / ".." / "kaggle-pkg" / name,
        REPO_ROOT / ".." / "fsbooks-kaggle" / name,
        REPO_ROOT / ".." / ".." / ".." / "download" / name,
    ]
    for c in cands:
        if c.exists():
            return c.resolve()
    return None


def _ver(p: Path):
    m = re.search(r"v(\d+)\.(\d+)\.(\d+)", p.name)
    return tuple(map(int, m.groups())) if m else (0, 0, 0)


_nb_cands = sorted((REPO_ROOT / "kaggle").glob("kaggle_htr_v6*.ipynb"),
                   key=_ver)
NB_WORK = _nb_cands[-1] if _nb_cands else (
    REPO_ROOT / "kaggle" / "kaggle_htr_v6.ipynb")
NB_MODELS = _find("fsbooks_build_models_v612.ipynb")
NB_WHEELS = _find("fsbooks_build_wheels_v612.ipynb")

pytestmark = pytest.mark.skipif(
    not (NB_WORK.exists() and NB_MODELS and NB_WHEELS),
    reason="нет билдеров/ноутбука (чужая машина)")


# ─────────────── утилиты: AST-извлечение вызовов fn(...) ───────────────

def _cell_sources(nb_path: Path) -> list[str]:
    """Источники ТОЛЬКО code-ячеев (markdown не парсится ast'ом)."""
    nb = json.loads(nb_path.read_text(encoding="utf-8"))
    return ["".join(c["source"]) for c in nb["cells"]
            if c.get("cell_type") == "code"]


def _call_specs(src: str, fname: str) -> list[list[str]]:
    """Аргументы-строки каждого вызова fname(...) по порядку (kwarg
    note= игнорируем)."""
    out: list[list[str]] = []
    tree = ast.parse(src)
    for node in ast.walk(tree):
        if (isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
                and node.func.id == fname):
            args = [a.value for a in node.args
                    if isinstance(a, ast.Constant) and isinstance(a.value, str)]
            out.append(args)
    return out


def _assign_literal(src: str, name: str) -> dict | None:
    """Значение словарного присваивания name = {...} (literal)."""
    for node in ast.walk(ast.parse(src)):
        if (isinstance(node, ast.Assign) and len(node.targets) == 1
                and isinstance(node.targets[0], ast.Name)
                and node.targets[0].id == name):
            try:
                return ast.literal_eval(node.value)
            except ValueError:
                continue
    return None


# ─────────────── (a) модели: манифест билдера ↔ резолвер ───────────────

def test_builder_manifest_covers_config_ladder():
    """Манифест билдера обязан покрывать fp16-хвост лестницы VLM (T4),
    kansa и TrOCR-кросс: это то, что реально стартует на Kaggle."""
    manifest = None
    for src in _cell_sources(NB_MODELS):        # noqa: B007
        manifest = _assign_literal(src, "manifest")
        if manifest:
            break
    assert manifest, "в билдере нет присваивания manifest = {...}"
    models: dict[str, str] = manifest["models"]
    d = kcfg.DEFAULTS
    must = [d["reader"]["kansa"]["model"], d["reader"]["cross"]["model"]]
    must.append(d["vlm"]["model"])
    must += d["vlm"]["fallback_models"]
    # AWQ (sm80+) в билдере опциональны — Kaggle T4/P100 их не юзает;
    # fp16-хвост обязан быть всегда
    for repo in must:
        if "awq" in repo.lower():
            continue
        assert repo in models, (
            f"манифест билдера не содержит {repo}: на T4 этот шаг "
            f"лестницы качался бы с HF вместо датасета")
    # служебные ключи резолвера
    for key in ("surya_det", "rfdetr_pth", "cloudflared"):
        assert manifest.get(key), f"нет ключа {key} в манифесте билдера"


def test_builder_manifest_resolves_via_models_local(tmp_path, monkeypatch):
    """Мок-датасет, собранный ПО манифесту билдера, резолвится
    models_local'ом полностью (repo_id → локальный каталог)."""
    manifest = None
    for src in _cell_sources(NB_MODELS):        # noqa: B007
        manifest = _assign_literal(src, "manifest")
        if manifest:
            break
    assert manifest
    root = tmp_path / "fsbooks-assets"
    root.mkdir()
    for rel in manifest["models"].values():
        d = root / rel
        d.mkdir(parents=True)
        (d / "config.json").write_text("{}", "utf-8")
    for rel in (manifest["surya_det"],):
        d = root / rel
        d.mkdir(parents=True)
        (d / "model.safetensors").write_bytes(b"x" * 32)
    pth = root / manifest["rfdetr_pth"]
    pth.parent.mkdir(parents=True, exist_ok=True)
    pth.write_bytes(b"x" * 128)
    cf = root / manifest["cloudflared"]
    cf.parent.mkdir(parents=True, exist_ok=True)
    cf.write_bytes(b"#!/bin/sh\n")
    (root / "manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False), "utf-8")

    monkeypatch.setenv("FSBOOKS_ASSETS", str(root))
    models_local.find_assets_root.cache_clear()
    models_local.assets_manifest.cache_clear()
    try:
        assert models_local.find_assets_root() == root
        for repo, rel in manifest["models"].items():
            got = models_local.resolve_model(repo)
            assert got == str(root / rel), (
                f"{repo}: {got} != {root / rel}")
        # всё, что НЕ в манифесте, уходит на HF (K-DISK-1)
        assert models_local.resolve_model("other/org-model") == \
            "other/org-model"
        assert models_local.local_surya_det() == root / manifest["surya_det"]
        assert models_local.local_rfdetr_pth() == pth
        assert models_local.local_cloudflared() == cf
    finally:
        monkeypatch.delenv("FSBOOKS_ASSETS", raising=False)
        models_local.find_assets_root.cache_clear()
        models_local.assets_manifest.cache_clear()


# ─────────────── (b) wheels: pip-спеки ноутбука ↔ dl-спеки ───────────────

def _install_cell(srcs: list[str]) -> str:
    for s in srcs:
        if "writefile" not in s.splitlines()[0] and "vllm==0.11.1" in s \
                and "pip install" in s:
            return s
    raise AssertionError("нет установочной ячейки в рабочем ноутбуке")


def test_wheels_builder_covers_install_specs():
    """Каждая pip-спека установочной ячейки должна была быть скачана
    билдером (dl-спека ⊇ pip-спека): иначе offline-установка с --no-index
    упадёт «No matching distribution found»."""
    work = _cell_sources(NB_WORK)
    inst = _install_cell(work)
    wheels = "\n".join(_cell_sources(NB_WHEELS))

    # pylibs: последовательность pip(...) == dl(...) (те же спеки)
    pip_specs = [a for a in _call_specs(inst, "pip")
                 if a and a[0] not in ("--no-index",)]
    dl_specs = [a for a in _call_specs(wheels, "dl")]
    assert dl_specs, "в билдере wheels нет вызовов dl(...)"
    # билдер = pip-спеки + возможные ДОПОЛНИТЕЛЬНЫЕ пины (torch-пары)
    flat_pip = [s for spec in pip_specs for s in spec]
    flat_dl = [s for spec in dl_specs for s in spec]
    for spec in flat_pip:
        assert spec in flat_dl, (
            f"рабочий ноутбук ставит '{spec}', а билдер wheels его не "
            f"скачивал — offline-установка упадёт")

    # rfdetr_env: pip_rf ⊆ dl (в dl ещё пин torch==2.9.0/torchvision)
    rf_specs = [a for a in _call_specs(inst, "pip_rf")]
    assert rf_specs, "нет pip_rf-вызовов в установочной ячейке"
    rf_dl = [a for a in dl_specs if "rfdetr==1.9.4" in a or
             "transformers==5.22.2" in a]
    assert rf_dl, "в билдере нет dl-стека rfdetr_env"
    for spec in rf_specs:
        for s in spec:
            assert s in [x for sub in rf_dl for x in sub], (
                f"rfdetr_env: рабочий ноутбук ставит '{s}', "
                f"билдер не скачивал")


def test_wheels_builder_marker_and_must():
    """Маркер fsbooks-wheels.json (по нему рабочий ноутбук находит
    wheels-датасет) и MUST-валидация в билдере на месте."""
    wheels_all = "\n".join(_cell_sources(NB_WHEELS))
    assert '"fsbooks-wheels.json"' in wheels_all or \
        "fsbooks-wheels.json" in wheels_all
    assert '"dataset": "fsbooks-wheels"' in wheels_all
    assert "MUST = [" in wheels_all
    # в MUST — ключевые пины конвейера
    for pin in ("vllm-0.11.1", "torch-2.9.0", "transformers-4.57.6",
                "surya_ocr-0.13.1", "rfdetr-1.9.4"):
        assert pin in wheels_all, f"нет {pin} в MUST билдера wheels"
