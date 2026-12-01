"""fsbooks_kaggle.config: дефолты, merge, save/load."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from fsbooks_kaggle import config as cfgmod


@pytest.fixture(autouse=True)
def _tmp_work(tmp_path, monkeypatch):
    monkeypatch.setenv("FSBOOKS_KAGGLE_WORK", str(tmp_path))
    yield tmp_path


@pytest.mark.char
def test_defaults_loaded_when_no_file(tmp_path):
    cfg = cfgmod.load_cfg()
    assert cfg["ports"]["gateway"] == 8000
    assert cfg["pipeline"]["mode"] == "htr+vlm"
    assert cfg["reader"]["conf_min"] == 0.60


@pytest.mark.char
def test_save_load_roundtrip(tmp_path):
    cfg = cfgmod.load_cfg()
    cfg["reader"]["conf_min"] = 0.75
    cfgmod.save_cfg(cfg)
    assert (tmp_path / "cfg.json").exists()
    cfg2 = cfgmod.load_cfg()
    assert cfg2["reader"]["conf_min"] == 0.75


@pytest.mark.char
def test_save_partial_merges_with_defaults(tmp_path):
    (tmp_path / "cfg.json").write_text(
        json.dumps({"reader": {"conf_min": 0.80}}), encoding="utf-8")
    cfg = cfgmod.load_cfg()
    assert cfg["reader"]["conf_min"] == 0.80
    # не переопределённое — из DEFAULTS
    assert cfg["reader"]["disag_max"] == 0.30
    assert cfg["pipeline"]["mode"] == "htr+vlm"


@pytest.mark.char
def test_profiles_have_required_fields():
    for doc_type, prof in cfgmod.PROFILES.items():
        assert "unit" in prof, doc_type
        assert "fields" in prof, doc_type
        assert isinstance(prof["fields"], list), doc_type


@pytest.mark.char
def test_work_dir_env_override(tmp_path, monkeypatch):
    monkeypatch.setenv("FSBOOKS_KAGGLE_WORK", str(tmp_path))
    assert cfgmod.work_dir() == tmp_path
    monkeypatch.delenv("FSBOOKS_KAGGLE_WORK")
    assert cfgmod.work_dir() == Path("/kaggle/working")

# ──────────────────── v4: дефолты боевого движка ─────────────────────────

@pytest.mark.char
def test_defaults_v6_engine_kansa():
    """v6.1: дефолт — kansa (прод-рецепт K1.1), кросс селективный,
    потолок 10 (P2-11: медиана lowconf 2/стр, максимум на дампах — 7)."""
    cfg = cfgmod.load_cfg()
    assert cfg["reader"]["engine"] == "kansa"
    cross = cfg["reader"]["cross"]
    assert cross["enabled"] is True
    assert cross["mode"] == "selective"
    assert cross["select_conf"] == 0.60
    assert cross["model"] == \
        "cyrillic-trocr/trocr-handwritten-cyrillic"
    assert cross["max_lines"] == 10
    geo = cfg["reader"]["geo"]
    assert geo["trim_film_borders"] is True
    assert geo["deskew"] is True
    assert geo["rotate_crops"] is True
    assert geo["smart_order"] is True
    # выключены до пилота K3 (гейт а: меняют состав строк)
    assert geo["merge_fragments"] is False
    assert geo["drop_verticals"] is False


@pytest.mark.char
def test_defaults_v6_version():
    """v6.2.9: версионная унификация — VERSION пакета == CONFIG_VERSION
    (миграции cfg.json идут по ним согласованно)."""
    from fsbooks_kaggle import VERSION
    from fsbooks_kaggle.config import CONFIG_VERSION
    assert VERSION == CONFIG_VERSION