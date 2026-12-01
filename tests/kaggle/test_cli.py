"""Phase 4a4: cli.py (version/help/pilot/stop) + runner PID-файл."""
from __future__ import annotations

import json
from pathlib import Path

import pytest


@pytest.fixture(autouse=True)
def _tmp_work(tmp_path, monkeypatch):
    monkeypatch.setenv("FSBOOKS_KAGGLE_WORK", str(tmp_path))
    yield tmp_path


# ─────────────────────────────── version ────────────────────────────────

@pytest.mark.char
def test_version_prints(capsys):
    from fsbooks_kaggle import cli, VERSION
    assert cli.main(["version"]) == 0
    assert capsys.readouterr().out.strip() == VERSION


# ─────────────────────────────── help ───────────────────────────────────

@pytest.mark.char
def test_help_exits(capsys):
    from fsbooks_kaggle import cli
    with pytest.raises(SystemExit):
        cli.main(["--help"])


# ─────────────────────────────── pilot ──────────────────────────────────

@pytest.mark.char
def test_pilot_no_dataset_fails(tmp_path, capsys):
    from fsbooks_kaggle import cli
    rc = cli.main(["pilot", "--dataset", str(tmp_path / "none")])
    assert rc == 2
    assert "не найден" in capsys.readouterr().err


@pytest.mark.char
def test_pilot_ok(tmp_path, monkeypatch, capsys):
    from fsbooks_kaggle import cli
    ds = tmp_path / "ds"
    ds.mkdir()
    (ds / "a.jpg").write_bytes(b"\xff\xd8\xff\xe0" + b"x" * 100)
    (ds / "b.jpg").write_bytes(b"\xff\xd8\xff\xe0" + b"x" * 100)

    captured = {}

    class _R:
        def json(self):
            return {"ok": True, "cards": [
                {"page_id": "a", "ok": True,
                 "data": {"meta": {"htr": {"n_lines": 3},
                                    "vlm": {"n_records": 1}}}},
                {"page_id": "b", "ok": True,
                 "data": {"meta": {"htr": {"n_lines": 2},
                                    "vlm": {"n_records": 0}}}},
            ]}

    def fake_post(url, json=None, headers=None, timeout=None):
        captured["url"] = url
        captured["n_items"] = len((json or {}).get("items", []))
        captured["mode"] = (json or {}).get("mode")
        return _R()

    monkeypatch.setattr("requests.post", fake_post)
    rc = cli.main(["pilot", "--dataset", str(ds), "--mode", "htr+vlm"])
    assert rc == 0
    assert captured["n_items"] == 2
    assert captured["mode"] == "htr+vlm"
    out = capsys.readouterr().out
    assert "страниц: 2" in out
    assert "a" in out and "b" in out


# ─────────────────────── runner: save/load/stop_by_pids ──────────────────

@pytest.mark.char
def test_save_load_pids(tmp_path):
    from fsbooks_kaggle.deploy import runner
    runner.save_pids(tmp_path, {"reader": 123, "vlm": 456, "gateway": 789})
    got = runner.load_pids(tmp_path)
    assert got == {"reader": 123, "vlm": 456, "gateway": 789}


@pytest.mark.char
def test_load_pids_missing(tmp_path):
    from fsbooks_kaggle.deploy import runner
    assert runner.load_pids(tmp_path) == {}


@pytest.mark.char
def test_stop_by_pids_no_file(tmp_path):
    from fsbooks_kaggle.deploy import runner
    assert runner.stop_by_pids(tmp_path) == []