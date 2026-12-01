"""deploy.smoke: run_smoke, read_smoke, validate_hf_repos, smoke_gate."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from fsbooks_kaggle.deploy import smoke


@pytest.mark.char
def test_read_smoke_missing(tmp_path):
    assert smoke.read_smoke(tmp_path, "smoke_reader.json") == {}


@pytest.mark.char
def test_read_smoke_invalid_json(tmp_path):
    (tmp_path / "smoke_reader.json").write_text("not json", encoding="utf-8")
    assert smoke.read_smoke(tmp_path, "smoke_reader.json") == {}


@pytest.mark.char
def test_smoke_gate_both_ok(tmp_path):
    (tmp_path / "smoke_reader.json").write_text('{"ok": true}',
                                                  encoding="utf-8")
    (tmp_path / "smoke_vlm.json").write_text('{"ok": true}',
                                               encoding="utf-8")
    g = smoke.smoke_gate(tmp_path)
    assert g == {"reader_ok": True, "vlm_ok": True}


@pytest.mark.char
def test_smoke_gate_vlm_fail(tmp_path):
    (tmp_path / "smoke_reader.json").write_text('{"ok": true}',
                                                  encoding="utf-8")
    (tmp_path / "smoke_vlm.json").write_text('{"ok": false}',
                                               encoding="utf-8")
    assert smoke.smoke_gate(tmp_path) == {"reader_ok": True, "vlm_ok": False}


@pytest.mark.char
def test_validate_hf_repos_no_hub(monkeypatch):
    """Если huggingface_hub нет — validate возвращает [] (не блокирует)."""
    import builtins
    real_import = builtins.__import__

    def fake_import(name, *a, **kw):
        if name.startswith("huggingface_hub"):
            raise ImportError("no hub")
        return real_import(name, *a, **kw)

    monkeypatch.setattr(builtins, "__import__", fake_import)
    bad = smoke.validate_hf_repos({"vlm": {"model": "x/y"}})
    assert bad == []


@pytest.mark.char
def test_validate_hf_repos_reports_bad(monkeypatch):
    """Фейковый HfApi: model_info падает для 'bad/repo'."""
    class FakeApi:
        def model_info(self, m):
            if m == "bad/repo":
                raise RuntimeError("404")
            return {"id": m}

    import sys
    fake_mod = type("mod", (), {"HfApi": FakeApi})
    monkeypatch.setitem(sys.modules, "huggingface_hub", fake_mod)
    bad = smoke.validate_hf_repos({
        "vlm": {"model": "good/repo", "fallback_models": ["bad/repo"]},
    })
    assert bad == ["bad/repo"]

# ──────────────────── v4: кросс-читатель в валидации HF ──────────────────

@pytest.mark.char
def test_validate_hf_repos_includes_cross_model(monkeypatch):
    """engine=surya (дефолт) + cross.enabled → репо TrOCR-cyr проверяется."""
    seen: list[str] = []

    class FakeApi:
        def model_info(self, m):
            seen.append(m)
            return {"id": m}

    import sys
    fake_mod = type("mod", (), {"HfApi": FakeApi})
    monkeypatch.setitem(sys.modules, "huggingface_hub", fake_mod)
    bad = smoke.validate_hf_repos({
        "vlm": {"model": "qwen/x", "fallback_models": []},
        "reader": {"engine": "surya",
                   "cross": {"enabled": True,
                             "model": "cyrillic-trocr/trocr"}},
    })
    assert bad == []
    assert "cyrillic-trocr/trocr" in seen


@pytest.mark.char
def test_validate_hf_repos_crnn_skips_cross(monkeypatch):
    """engine=crnn → кросс-модель не проверяется (не нужна)."""
    seen: list[str] = []

    class FakeApi:
        def model_info(self, m):
            seen.append(m)
            return {"id": m}

    import sys
    fake_mod = type("mod", (), {"HfApi": FakeApi})
    monkeypatch.setitem(sys.modules, "huggingface_hub", fake_mod)
    smoke.validate_hf_repos({
        "vlm": {"model": "qwen/x", "fallback_models": []},
        "reader": {"engine": "crnn",
                   "cross": {"enabled": True,
                             "model": "cyrillic-trocr/trocr"}},
    })
    assert "cyrillic-trocr/trocr" not in seen