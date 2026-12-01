# -*- coding: utf-8 -*-
"""5.3.2: гигиена GPU — санитарная чистка от осиротевших движков.

Лог запуска 2026-11-11 04:30: VLM-сервис упал «Free memory on device
(4.42/14.56 GiB) < 13.11» — на GPU 0 сидел осиротевший EngineCore-ребёнок
vLLM (~10,9 ГБ), чья командная строка не матчится pkill'ом по имени.
parse/stale — чистая логика; sweep_gpu — на подменяемых коллбеках.
"""
from __future__ import annotations

import pytest

from fsbooks_kaggle.deploy.gpu_hygiene import (
    parse_compute_apps, stale_gpu_pids, sweep_gpu,
)


@pytest.mark.char
class TestParseComputeApps:
    def test_typical_output(self):
        """Живой формат nvidia-smi (noheader,nounits): pid, MiB."""
        text = ("337, 10473\n"
                "1042, 513\n")
        apps = parse_compute_apps(text)
        assert apps == [{"pid": 337, "mb": 10473},
                        {"pid": 1042, "mb": 513}]

    def test_mib_suffix_tolerance(self):
        """Некоторые драйверы пишут суффикс вопреки nounits."""
        assert parse_compute_apps("337, 10473 MiB") == [
            {"pid": 337, "mb": 10473}]

    def test_not_supported_line(self):
        """Нет compute-приложений → «[Not Supported]» — не числа, пропускаем."""
        assert parse_compute_apps("[Not Supported]") == []

    def test_empty_and_whitespace(self):
        assert parse_compute_apps("") == []
        assert parse_compute_apps("\n  \n") == []
        assert parse_compute_apps(None) == []        # type: ignore[arg-type]

    def test_no_memory_column(self):
        """Только pid (старые драйверы) — mb=None, pid валиден."""
        assert parse_compute_apps("337,") == [{"pid": 337, "mb": None}]
        assert parse_compute_apps("337") == [{"pid": 337, "mb": None}]

    def test_header_line_ignored(self):
        """Заголовок csv (если noheader не сработал) не парсится."""
        assert parse_compute_apps("pid, used_gpu_memory\n337, 10") == [
            {"pid": 337, "mb": 10}]


@pytest.mark.char
class TestStaleGpuPids:
    def test_all_stale(self):
        assert stale_gpu_pids("337, 10\n1042, 20") == [337, 1042]

    def test_keep_pids_excluded(self):
        assert stale_gpu_pids("337, 10\n1042, 20",
                              keep_pids=(337,)) == [1042]

    def test_no_apps(self):
        assert stale_gpu_pids("[Not Supported]") == []


@pytest.mark.char
class TestSweepGpu:
    def test_kills_orphans_then_clean(self):
        """Первый проход находит сироту, убивает; второй — уже чисто."""
        calls = {"run": 0, "kills": [], "sleeps": []}
        outputs = ["337, 10473\n1042, 513", ""]

        def run():
            i = min(calls["run"], len(outputs) - 1)
            calls["run"] += 1
            return outputs[i]

        rep = sweep_gpu(run=run, kill=calls["kills"].append,
                        sleep=calls["sleeps"].append, say=lambda _l: None)
        assert sorted(rep["killed"]) == [337, 1042]
        assert rep["leftover"] == []
        assert calls["sleeps"] == [2.0]           # пауза после убийства
        assert calls["run"] >= 2                  # контрольный проход был

    def test_clean_gpu_no_kills(self):
        """Чистая GPU — никого не трогаем, пауз нет."""
        calls = {"kills": [], "sleeps": []}
        rep = sweep_gpu(run=lambda: "", kill=calls["kills"].append,
                        sleep=calls["sleeps"].append, say=lambda _l: None)
        assert rep == {"killed": [], "leftover": []}
        assert calls["kills"] == []
        assert calls["sleeps"] == []

    def test_unkillable_reported(self):
        """Сирота пережила SIGKILL (D-state) — честный leftover в отчёте."""
        lines = []

        def run():
            return "337, 10473"          # не исчезает между проходами

        rep = sweep_gpu(run=run, kill=lambda _pid: None,
                        sleep=lambda _s: None, say=lines.append)
        assert rep["killed"] == [337]
        assert rep["leftover"] == [337]
        assert any("перезапусти сессию" in l for l in lines)

    def test_say_prints_killed_pids(self):
        lines = []
        sweep_gpu(run=lambda: "337, 10473\n", kill=lambda _p: None,
                  sleep=lambda _s: None, say=lines.append)
        assert any("337" in l and "убиты" in l for l in lines)