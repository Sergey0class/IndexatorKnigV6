# -*- coding: utf-8 -*-
"""v6.3.0 (K-TEL, T5): тихая телеметрия — контракт модуля.

  • JSONL-запись с ts/event и полями;
  • ротация по размеру (TELEMETRY_MAX_BYTES → <name>.jsonl.1);
  • ошибки записи ГЛОТАЮТСЯ (недоступный каталог → no-op, счётчик
    dropped растёт, исключение наружу не выходит);
  • collect_paths отдаёт файлы для ячейки-сборщика telemetry.zip.
"""
from __future__ import annotations

import json

import pytest

from fsbooks_kaggle.services import telemetry


@pytest.fixture(autouse=True)
def _isolate(tmp_path, monkeypatch):
    monkeypatch.setenv("TELEMETRY_DIR", str(tmp_path))
    monkeypatch.delenv("TELEMETRY_MAX_BYTES", raising=False)
    telemetry.reset_for_tests()
    yield
    telemetry.reset_for_tests()


def test_jsonl_record_shape(tmp_path):
    w = telemetry.get_writer("probe")
    w.log("page", page_id="17-R", n_records=2)
    lines = (tmp_path / "probe.jsonl").read_text(encoding="utf-8") \
        .strip().splitlines()
    assert len(lines) == 1
    rec = json.loads(lines[0])
    assert rec["event"] == "page"
    assert rec["page_id"] == "17-R"
    assert rec["n_records"] == 2
    assert "ts" in rec and "T" in rec["ts"]


def test_writer_is_singleton_per_name():
    a = telemetry.get_writer("x")
    b = telemetry.get_writer("x")
    assert a is b
    assert telemetry.get_writer("y") is not a


def test_rotation_by_size(tmp_path, monkeypatch):
    monkeypatch.setenv("TELEMETRY_MAX_BYTES", "300")
    telemetry.reset_for_tests()
    w = telemetry.get_writer("big")
    for i in range(40):
        w.log("e", i=i, pad="x" * 40)
    files = sorted(p.name for p in tmp_path.glob("big.jsonl*"))
    assert "big.jsonl" in files
    assert "big.jsonl.1" in files, f"ротация не произошла: {files}"
    # активный файл снова маленький
    assert (tmp_path / "big.jsonl").stat().st_size <= 300 + 200


def test_write_errors_swallowed(monkeypatch):
    monkeypatch.setenv("TELEMETRY_DIR", "/proc/definitely/not/writable")
    telemetry.reset_for_tests()
    w = telemetry.get_writer("dead")
    w.log("e", x=1)          # не должно уронить тест
    assert w.stats()["dropped"] >= 1
    assert w.stats()["events"] == 0


def test_collect_paths(tmp_path):
    telemetry.get_writer("vlm_telemetry").log("cycle", wall_s=1.0)
    telemetry.get_writer("reader_telemetry").log("page", n_lines=10)
    paths = telemetry.collect_paths()
    names = [p.name for p in paths]
    assert "vlm_telemetry.jsonl" in names
    assert "reader_telemetry.jsonl" in names
    assert all(p.stat().st_size > 0 for p in paths)


def test_default_dir_kaggle(monkeypatch):
    """Без TELEMETRY_DIR каталог — /kaggle/working/logs; в песочнице его
    нет → no-op (dropped), исключений нет."""
    monkeypatch.delenv("TELEMETRY_DIR", raising=False)
    telemetry.reset_for_tests()
    w = telemetry.get_writer("kag")
    w.log("e")               # /kaggle/... недоступен — тихо
    assert w.stats()["events"] + w.stats()["dropped"] == 1
