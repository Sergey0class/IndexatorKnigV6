# -*- coding: utf-8 -*-
"""K-DISK (v6.1.2): локальные тяжёлые артефакты из Kaggle Dataset.

Инцидент ENOSPC 2026-11-14: чистая установка v6.1.1 занимала ~19,5 ГБ
в /kaggle/working (квота ~20 ГБ) — cloudflared падал «[Errno 28] No
space left on device», дальше падало бы всё, что пишет в working.

Лекарство: модели/wheels/cloudflared — в приватном датасете
fsbooks-assets (200 ГБ), pip-стек и transient HF-кэш — в /kaggle/tmp
(FSBOOKS_RUNTIME). Эти тесты фиксируют контракт резолвера
deploy/models_local.py и проводку путей в config/runner/envfix/
rfdetr_worker/structurer.
"""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO))

from fsbooks_kaggle import config as kcfg          # noqa: E402
from fsbooks_kaggle.deploy import models_local     # noqa: E402


@pytest.fixture(autouse=True)
def _clear_caches():
    """lru_cache резолвера чистим до/после каждого теста (env меняется)."""
    models_local.find_assets_root.cache_clear()
    models_local.assets_manifest.cache_clear()
    yield
    models_local.find_assets_root.cache_clear()
    models_local.assets_manifest.cache_clear()


def _make_assets(root: Path) -> Path:
    """Мини-датасет fsbooks-assets с manifest.json и файлами."""
    assets = root / "fsbooks-assets"
    (assets / "models" / "kansa").mkdir(parents=True)
    (assets / "models" / "kansa" / "config.json").write_text("{}", "utf-8")
    (assets / "models" / "qwen3-vl-4b").mkdir(parents=True)
    (assets / "models" / "qwen3-vl-4b" / "config.json").write_text(
        "{}", "utf-8")
    (assets / "models" / "surya-det").mkdir(parents=True)
    (assets / "models" / "surya-det" / "config.json").write_text(
        "{}", "utf-8")
    rfdetr = assets / "models" / "rfdetr"
    rfdetr.mkdir(parents=True)
    (rfdetr / "rfdetr_text_seg_model_202510.pth").write_bytes(b"x" * 128)
    (assets / "bin").mkdir()
    (assets / "bin" / "cloudflared").write_bytes(b"#!/bin/sh\n")
    manifest = {
        "dataset": "fsbooks-assets",
        "version": "6.1.2",
        "models": {
            "Kansallisarkisto/cyrillic-large-handwritten": "models/kansa",
            "Qwen/Qwen3-VL-4B-Instruct": "models/qwen3-vl-4b",
        },
        "surya_det": "models/surya-det",
        "rfdetr_pth": "models/rfdetr/rfdetr_text_seg_model_202510.pth",
        "cloudflared": "bin/cloudflared",
    }
    (assets / "manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=1), "utf-8")
    return assets


# ───────────────────────── K-DISK-2: поиск манифеста ─────────────────────────

def test_assets_root_via_env(tmp_path, monkeypatch):
    assets = _make_assets(tmp_path)
    monkeypatch.setenv("FSBOOKS_ASSETS", str(assets))
    assert models_local.find_assets_root() == assets


def test_assets_root_env_without_manifest_is_none(tmp_path, monkeypatch):
    monkeypatch.setenv("FSBOOKS_ASSETS", str(tmp_path / "nope"))
    assert models_local.find_assets_root() is None


def test_assets_root_none_without_dataset(tmp_path, monkeypatch):
    """Нет env и нет /kaggle/input — резолвер молча вырубается (K-DISK-1)."""
    monkeypatch.delenv("FSBOOKS_ASSETS", raising=False)
    assert models_local.find_assets_root() is None
    assert models_local.assets_manifest() == {}


# ───────────────────────── K-DISK-1: резолвинг моделей ─────────────────────────

def test_resolve_model_local(tmp_path, monkeypatch):
    assets = _make_assets(tmp_path)
    monkeypatch.setenv("FSBOOKS_ASSETS", str(assets))
    resolved = models_local.resolve_model(
        "Kansallisarkisto/cyrillic-large-handwritten")
    assert resolved == str(assets / "models" / "kansa")


def test_resolve_model_fallback_unknown_repo(tmp_path, monkeypatch):
    """repo_id нет в манифесте → сам repo_id (загрузчик пойдёт на HF)."""
    assets = _make_assets(tmp_path)
    monkeypatch.setenv("FSBOOKS_ASSETS", str(assets))
    assert models_local.resolve_model("unknown/repo") == "unknown/repo"


def test_resolve_model_empty_dir_falls_back(tmp_path, monkeypatch):
    """Каталог в манифесте существует, но ПУСТ → фолбэк на repo_id."""
    assets = _make_assets(tmp_path)
    empty = assets / "models" / "empty"
    empty.mkdir()
    mf = json.loads((assets / "manifest.json").read_text("utf-8"))
    mf["models"]["org/empty"] = "models/empty"
    (assets / "manifest.json").write_text(json.dumps(mf), "utf-8")
    monkeypatch.setenv("FSBOOKS_ASSETS", str(assets))
    assert models_local.resolve_model("org/empty") == "org/empty"


def test_resolve_model_local_path_passthrough(tmp_path, monkeypatch):
    """Уже локальный путь — не резолвим (защита от двойной подстановки)."""
    monkeypatch.delenv("FSBOOKS_ASSETS", raising=False)
    assert models_local.resolve_model("/kaggle/input/x") == "/kaggle/input/x"


def test_local_helpers(tmp_path, monkeypatch):
    assets = _make_assets(tmp_path)
    monkeypatch.setenv("FSBOOKS_ASSETS", str(assets))
    assert models_local.local_surya_det() == assets / "models" / "surya-det"
    assert models_local.local_rfdetr_pth() == (
        assets / "models" / "rfdetr" / "rfdetr_text_seg_model_202510.pth")
    assert models_local.local_cloudflared() == assets / "bin" / "cloudflared"


def test_local_helpers_zero_byte_falls_back(tmp_path, monkeypatch):
    """0-байтный .pth/bинарник — считается отсутствующим (битый датасет)."""
    assets = _make_assets(tmp_path)
    (assets / "bin" / "cloudflared").write_bytes(b"")
    monkeypatch.setenv("FSBOOKS_ASSETS", str(assets))
    assert models_local.local_cloudflared() is None


def test_assets_summary(tmp_path, monkeypatch):
    assets = _make_assets(tmp_path)
    monkeypatch.setenv("FSBOOKS_ASSETS", str(assets))
    s = models_local.assets_summary()
    assert "fsbooks-assets" in s and "2" in s and "surya=да" in s


# ───────────────────────── FSBOOKS_RUNTIME (K-DISK-4) ─────────────────────────

def test_runtime_dir_default_is_work():
    """Без FSBOOKS_RUNTIME — прежнее поведение v6.1.1 (work-каталог)."""
    assert kcfg.runtime_dir() == kcfg.work_dir()


def test_runtime_dir_env_override(monkeypatch):
    monkeypatch.setenv("FSBOOKS_RUNTIME", "/kaggle/tmp")
    assert kcfg.runtime_dir() == Path("/kaggle/tmp")


def test_runner_build_env_pylibs_from_runtime(tmp_path, monkeypatch):
    """build_env ищет pylibs в RUNTIME-корне, а pkg — в work-каталоге."""
    rt = tmp_path / "tmp"; rt.mkdir()
    (rt / "pylibs" / "lib" / "python3.11" / "site-packages").mkdir(
        parents=True)
    monkeypatch.setenv("FSBOOKS_RUNTIME", str(rt))
    monkeypatch.setenv("FSBOOKS_KAGGLE_WORK", str(tmp_path))
    from fsbooks_kaggle.deploy import runner
    env = runner.build_env({"K": "V"})
    assert env["K"] == "V"
    assert (str(rt / "pylibs" / "lib" / "python3.11" / "site-packages")
            in env["PYTHONPATH"])
    assert f"{tmp_path}/pkg" in env["PYTHONPATH"]


def test_runner_build_env_back_compat_work(monkeypatch, tmp_path):
    """Без FSBOOKS_RUNTIME pylibs ищутся в work-каталоге (как в v6.1.1)."""
    monkeypatch.delenv("FSBOOKS_RUNTIME", raising=False)
    monkeypatch.setenv("FSBOOKS_KAGGLE_WORK", str(tmp_path))
    (tmp_path / "pylibs" / "lib" / "python3.11" / "site-packages").mkdir(
        parents=True)
    from fsbooks_kaggle.deploy import runner
    env = runner.build_env({})
    assert (str(tmp_path / "pylibs" / "lib" / "python3.11"
                / "site-packages") in env["PYTHONPATH"])


# ───────────────── rfdetr_worker: RFDETR_LOCAL_PTH (K-DISK-5) ─────────────────

def test_rfdetr_worker_local_pth(tmp_path, monkeypatch):
    """Воркер берёт .pth из env, не трогая HF (K-DISK)."""
    sys.path.insert(0, str(REPO / "fsbooks_kaggle" / "services"))
    try:
        import rfdetr_worker  # изолированный модуль-воркер
        pth = tmp_path / "model.pth"
        pth.write_bytes(b"x" * 64)
        monkeypatch.setenv("RFDETR_LOCAL_PTH", str(pth))
        got, repo = rfdetr_worker.download_weights()
        assert got == pth and repo == "dataset"
    finally:
        sys.path.remove(str(REPO / "fsbooks_kaggle" / "services"))
        sys.modules.pop("rfdetr_worker", None)


def test_rfdetr_worker_local_pth_missing_falls_back(tmp_path, monkeypatch):
    """env указывает на отсутствующий файл → цепочка HF (как v6.1.1)."""
    sys.path.insert(0, str(REPO / "fsbooks_kaggle" / "services"))
    try:
        import rfdetr_worker
        monkeypatch.setenv("RFDETR_LOCAL_PTH",
                           str(tmp_path / "missing.pth"))
        calls: list[str] = []

        def _fake_dl(repo_id, filename):
            calls.append(repo_id)
            return "/nonexistent"

        import huggingface_hub  # noqa: F401  (mock ниже — без сети)
        monkeypatch.setattr(
            "huggingface_hub.hf_hub_download", _fake_dl)
        # пустой результат от fake → воркер должен ПАДАТЬ по цепочке,
        # но не по пути env: цепочка = REPO_CHAIN, env больше не мешает
        with pytest.raises(RuntimeError):
            rfdetr_worker.download_weights()
        assert calls  # шли по HF-цепочке, а не вернулись к env
    finally:
        sys.path.remove(str(REPO / "fsbooks_kaggle" / "services"))
        sys.modules.pop("rfdetr_worker", None)


# ───────────────── structurer: резолвинг + guard кэша (K-DISK-6) ─────────────────

def test_structurer_llm_kwargs_resolves_model(tmp_path, monkeypatch):
    """_llm_kwargs подставляет локальный каталог из датасета."""
    assets = _make_assets(tmp_path)
    monkeypatch.setenv("FSBOOKS_ASSETS", str(assets))
    from fsbooks_kaggle.services import structurer
    variants = structurer._llm_kwargs(
        "Qwen/Qwen3-VL-4B-Instruct", None, 4096, 0.9)
    assert variants
    assert all(v["model"] == str(assets / "models" / "qwen3-vl-4b")
               for v in variants)


def test_structurer_llm_kwargs_fallback_without_dataset(monkeypatch):
    monkeypatch.delenv("FSBOOKS_ASSETS", raising=False)
    from fsbooks_kaggle.services import structurer
    variants = structurer._llm_kwargs("Qwen/Qwen3-VL-4B-Instruct",
                                      None, 4096, 0.9)
    assert all(v["model"] == "Qwen/Qwen3-VL-4B-Instruct" for v in variants)


def test_structurer_cache_entry_dead_local_path_skipped(monkeypatch):
    """Кэш vllm_ok.json с путём несуществующего каталога — пропускается."""
    monkeypatch.delenv("FSBOOKS_ASSETS", raising=False)
    from fsbooks_kaggle.services import structurer
    cached = {"model": "/kaggle/input/fsbooks-assets/models/qwen3-vl-4b",
              "quant": None, "max_len": 4096, "cap": 75, "label": "старый"}
    out = structurer.build_candidates(
        "Qwen/Qwen3-VL-4B-Instruct", [], 8192, 75, cached)
    assert out[0][0] != cached["model"]  # мёртвый путь не первый
    assert out[0][0] == "Qwen/Qwen3-VL-4B-Instruct"


def test_structurer_cache_entry_live_local_path_kept(tmp_path, monkeypatch):
    cached_dir = tmp_path / "qwen3-vl-4b"
    cached_dir.mkdir()
    cached = {"model": str(cached_dir), "quant": None, "max_len": 4096,
              "cap": 75, "label": "живой"}
    from fsbooks_kaggle.services import structurer
    out = structurer.build_candidates(
        "Qwen/Qwen3-VL-4B-Instruct", [], 8192, 75, cached)
    assert out[0][0] == str(cached_dir)   # живой путь — первым


# ───────────────── reader_kansa: проводка (K-DISK-7) ─────────────────

def test_reader_kansa_uses_resolver():
    """Исходник ридера режолвит модели/чекпоинты через models_local
    (статическая проверка проводки — без загрузки torch-стека)."""
    src = (REPO / "fsbooks_kaggle" / "services" / "reader_kansa.py"
           ).read_text(encoding="utf-8")
    assert "_resolve_model(kansa_id)" in src
    assert "_resolve_model(model_id)" in src
    assert "_local_surya_det()" in src
    assert "_local_rfdetr_pth()" in src
    assert "RFDETR_USERBASE = _runtime_dir() / \"rfdetr_env\"" in src
    assert 'os.environ.setdefault("HF_HOME", str(_runtime_dir() / "hf_cache"))' in src


def test_reader_kansa_constants_runtime_aware(monkeypatch):
    """Константы rfdetr-воркера следуют за FSBOOKS_RUNTIME (импорт-время)."""
    monkeypatch.setenv("FSBOOKS_RUNTIME", "/kaggle/tmp")
    import importlib
    from fsbooks_kaggle.services import reader_kansa
    importlib.reload(reader_kansa)
    try:
        assert reader_kansa.RFDETR_USERBASE == Path("/kaggle/tmp/rfdetr_env")
        assert reader_kansa.RFDETR_HF_CACHE == Path(
            "/kaggle/tmp/hf_cache_rfdetr")
        assert reader_kansa.RFDETR_TMP == Path("/kaggle/tmp/rfdetr_tmp")
    finally:
        monkeypatch.delenv("FSBOOKS_RUNTIME", raising=False)
        importlib.reload(reader_kansa)
