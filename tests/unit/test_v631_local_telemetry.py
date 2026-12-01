# -*- coding: utf-8 -*-
"""v6.3.1 (K-TEL-005..009, Г-6/Г-7): локальный модуль телеметрии.

Контракт — зеркало fsbooks_kaggle/services/telemetry.py (K-TEL v6.3.0),
плюс локальные особенности:
  • БЕЗ init() и БЕЗ env TELEMETRY_DIR — no-op (тесты/CLI не пишут);
  • init(dir) активирует; env TELEMETRY_DIR побеждает init (консистентно
    с Kaggle-зеркалом);
  • export_zip собирает jsonl (+ extra) в один zip для пересылки;
  • производительность: 1000 записей заметно меньше секунды (Г-7) —
    на фоне 27 с/стр влияние телеметрии неизмеримо.
"""
from __future__ import annotations

import json
import time
import zipfile

import pytest

from fsbooks.infra import telemetry


@pytest.fixture(autouse=True)
def _isolate(tmp_path, monkeypatch):
    monkeypatch.setenv("TELEMETRY_DIR", str(tmp_path))
    monkeypatch.delenv("TELEMETRY_MAX_BYTES", raising=False)
    telemetry.reset_for_tests()
    yield
    telemetry.reset_for_tests()


# ───────────────────── активация / no-op ──────────────────────────────

def test_noop_without_init_and_env(tmp_path, monkeypatch):
    """Г-6: ни init, ни env — писатель тихо молчит (dropped растёт)."""
    monkeypatch.delenv("TELEMETRY_DIR", raising=False)
    telemetry.reset_for_tests()
    w = telemetry.get_writer("indexer_telemetry")
    w.log("session", mode="new")
    assert w.stats()["events"] == 0
    assert w.stats()["dropped"] == 1
    assert w.stats()["dir"] == ""


def test_init_activates(tmp_path, monkeypatch):
    monkeypatch.delenv("TELEMETRY_DIR", raising=False)
    telemetry.reset_for_tests()
    base = telemetry.init(tmp_path / "tel")
    assert base is not None
    w = telemetry.get_writer("probe")
    w.log("app_start", backend_version="6.3.1")
    rec = json.loads((tmp_path / "tel" / "probe.jsonl")
                     .read_text(encoding="utf-8").strip())
    assert rec["event"] == "app_start"
    assert rec["backend_version"] == "6.3.1"
    assert "ts" in rec


def test_env_wins_over_init(tmp_path, monkeypatch):
    """env TELEMETRY_DIR применяется при первом обращении — как на Kaggle."""
    monkeypatch.delenv("TELEMETRY_DIR", raising=False)
    telemetry.reset_for_tests()
    telemetry.init(tmp_path / "from_init")     # сначала init
    monkeypatch.setenv("TELEMETRY_DIR", str(tmp_path / "from_env"))
    telemetry.reset_for_tests()                # env применим лениво
    w = telemetry.get_writer("probe")
    w.log("e")
    assert (tmp_path / "from_env" / "probe.jsonl").exists()
    assert not (tmp_path / "from_init" / "probe.jsonl").exists()


def test_init_bad_dir_is_noop(tmp_path, monkeypatch):
    monkeypatch.delenv("TELEMETRY_DIR", raising=False)
    telemetry.reset_for_tests()
    # каталогом назначен ФАЙЛ — mkdir упадёт → no-op, без исключений
    blocker = tmp_path / "blocker"
    blocker.write_text("i am a file", encoding="utf-8")
    assert telemetry.init(blocker) is None
    w = telemetry.get_writer("probe")
    w.log("e")                                  # не падает
    assert w.stats()["dropped"] == 1


# ───────────────────── контракт записи (зеркало) ──────────────────────

def test_jsonl_record_shape(tmp_path):
    w = telemetry.get_writer("indexer_telemetry")
    w.log("page", page_id="0042-R", ok=True, dur_s=27.3)
    rec = json.loads((tmp_path / "indexer_telemetry.jsonl")
                     .read_text(encoding="utf-8").strip())
    assert rec["event"] == "page"
    assert rec["page_id"] == "0042-R"
    assert rec["ok"] is True
    assert rec["dur_s"] == 27.3


def test_singleton_per_name():
    a = telemetry.get_writer("x")
    assert telemetry.get_writer("x") is a
    assert telemetry.get_writer("y") is not a


def test_rotation_by_size(tmp_path, monkeypatch):
    monkeypatch.setenv("TELEMETRY_MAX_BYTES", "300")
    telemetry.reset_for_tests()
    w = telemetry.get_writer("big")
    for i in range(40):
        w.log("e", i=i, pad="x" * 40)
    files = sorted(p.name for p in tmp_path.glob("big.jsonl*"))
    assert "big.jsonl" in files
    assert "big.jsonl.1" in files


def test_write_errors_swallowed(monkeypatch):
    monkeypatch.setenv("TELEMETRY_DIR", "/proc/definitely/not/writable")
    telemetry.reset_for_tests()
    w = telemetry.get_writer("dead")
    w.log("e", x=1)                     # не должно уронить тест
    assert w.stats()["dropped"] >= 1
    assert w.stats()["events"] == 0


def test_nonserializable_field_does_not_crash(tmp_path):
    """json.dumps(default=str): set/Path/объекты не роняют запись."""
    w = telemetry.get_writer("probe")
    w.log("e", weird={1, 2, 3}, p=tmp_path)
    lines = (tmp_path / "probe.jsonl").read_text(encoding="utf-8") \
        .strip().splitlines()
    assert len(lines) == 1


# ───────────────────── экспорт (K-TEL-009, Г-5) ───────────────────────

def test_export_zip_collects_channels_and_extra(tmp_path):
    for ch in ("indexer_telemetry", "client_telemetry",
               "search_telemetry"):
        telemetry.get_writer(ch).log("e", ch=ch)
    extra = tmp_path / "app.log"
    extra.write_text("log line\n", encoding="utf-8")
    res = telemetry.export_zip(tmp_path / "telemetry_local.zip",
                               extra=[extra])
    assert res["ok"] is True
    assert res["files"] == 4
    with zipfile.ZipFile(tmp_path / "telemetry_local.zip") as z:
        names = set(z.namelist())
    assert "telemetry/indexer_telemetry.jsonl" in names
    assert "telemetry/client_telemetry.jsonl" in names
    assert "telemetry/search_telemetry.jsonl" in names
    assert "app.log" in names


def test_export_zip_no_dir_ok(tmp_path, monkeypatch):
    """Каталога нет/недоступен — экспорт не бросает исключение."""
    monkeypatch.delenv("TELEMETRY_DIR", raising=False)
    telemetry.reset_for_tests()
    res = telemetry.export_zip(tmp_path / "out.zip")
    assert res["ok"] is True            # пустой zip — валидный результат
    assert res["files"] == 0


# ───────────────────── зеркало Kaggle-модуля ──────────────────────────

def test_mirror_contract_with_kaggle_module():
    """Публичный API локального модуля ⊇ API Kaggle-зеркала (контракт
    одинаковый — расхождения ломают перенос кода между сторонами)."""
    from fsbooks_kaggle.services import telemetry as kag
    for name in ("get_writer", "reset_for_tests", "collect_paths"):
        assert hasattr(telemetry, name), f"нет {name}"
        assert hasattr(kag, name), f"у Kaggle-зеркала нет {name}"
    assert hasattr(telemetry, "init"), "локальный init обязателен"
    for meth in ("log", "stats"):
        assert hasattr(telemetry.get_writer("x"), meth)
        assert hasattr(kag.get_writer("x"), meth)


# ───────────────────── производительность (Г-7) ───────────────────────

def test_1000_writes_fast(tmp_path):
    w = telemetry.get_writer("perf")
    t0 = time.monotonic()
    for i in range(1000):
        w.log("page", i=i, page_id=f"{i:04d}-L")
    dt = time.monotonic() - t0
    assert w.stats()["events"] == 1000
    assert dt < 1.0, f"1000 записей заняли {dt:.2f} с — телеметрия тяжёлая"
