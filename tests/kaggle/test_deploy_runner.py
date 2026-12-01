"""deploy.runner: spawn/stop/start_pipeline без реальных процессов."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from fsbooks_kaggle.deploy import runner


# ──────────────────────────── ping_health ────────────────────────────────

@pytest.mark.char
def test_ping_health_ok(monkeypatch):
    class R:
        def json(self):
            return {"ready": True}
    monkeypatch.setattr("requests.get", lambda url, timeout=3: R())
    assert runner.ping_health("http://x/health") == {"ready": True}


@pytest.mark.char
def test_ping_health_fail(monkeypatch):
    def boom(*a, **kw):
        raise ConnectionError("no route")
    monkeypatch.setattr("requests.get", boom)
    assert runner.ping_health("http://x/health") is None


# ──────────────────────────── build_env ──────────────────────────────────

@pytest.mark.char
def test_build_env_merges_and_removes():
    base = {"A": "1"}
    env = runner.build_env(base, B="2", C=None)
    assert env["A"] == "1"
    assert env["B"] == "2"
    assert "C" not in env
    assert env["PYTHONUNBUFFERED"] == "1"


# ──────────────────────────── spawn/stop ─────────────────────────────────

class _FakePopen:
    def __init__(self, *args, **kw):
        self.terminated = False
        self.killed = False
        self._alive = True
        self.pid = kw.get("pid", 4321)

    def poll(self):
        return None if self._alive else 0

    def terminate(self):
        self.terminated = True
        self._alive = False

    def kill(self):
        self.killed = True
        self._alive = False

    def wait(self, timeout=None):
        return 0


@pytest.mark.char
def test_spawn_returns_when_ready(monkeypatch, tmp_path):
    monkeypatch.setattr(runner.subprocess, "Popen", _FakePopen)
    # /health сразу ready
    class R:
        def json(self):
            return {"ready": True}
    monkeypatch.setattr(runner, "ping_health", lambda url, timeout=3: R().json())
    p = runner.spawn("reader", ["-m", "x"], {"A": "1"}, 9002,
                      wait_s=5, logs_dir=tmp_path / "logs")
    assert isinstance(p, _FakePopen)
    assert runner.RUN["reader"] is p


@pytest.mark.char
def test_spawn_dies_raises(monkeypatch, tmp_path):
    """Если subprocess умер и /health не ответил — RuntimeError."""
    class _DeadPopen(_FakePopen):
        def __init__(self, *a, **kw):
            super().__init__(*a, **kw)
            self._alive = False
    monkeypatch.setattr(runner.subprocess, "Popen", _DeadPopen)
    monkeypatch.setattr(runner, "ping_health", lambda url, timeout=3: None)
    with pytest.raises(RuntimeError, match="умер"):
        runner.spawn("x", ["-m", "y"], {}, 1, wait_s=2, logs_dir=tmp_path)


@pytest.mark.char
def test_stop_terminates(monkeypatch):
    fake = _FakePopen()
    runner.RUN["x"] = fake
    # 5.3.2b: stop() добивает группу через _killpg_safe — патчим его,
    # чтобы не тронуть реальные процессы тестовой машины (pid фиктивный)
    monkeypatch.setattr(runner, "_killpg_safe", lambda pid: False)
    stopped = runner.stop(["x"])
    assert "x" in stopped
    assert fake.terminated is True
    assert "x" not in runner.RUN


@pytest.mark.char
def test_stop_unknown_returns_empty():
    runner.RUN.clear()
    assert runner.stop(["nope"]) == []


# ──────────────────────────── start_pipeline ─────────────────────────────

@pytest.mark.char
def test_start_pipeline_spawns_three(monkeypatch, tmp_path):
    """spawn_fn фиксирует 3 вызова (reader, vlm, gateway)."""
    work = tmp_path / "work"
    work.mkdir()
    (work / "cfg.json").write_text(json.dumps({
        "ports": {"gateway": 8000, "vlm": 9001, "reader": 9002},
    }), encoding="utf-8")
    calls = []

    def fake_spawn(name, args, env, port, **kw):
        calls.append({"name": name, "args": list(args), "port": port})
        return _FakePopen()

    runner.start_pipeline(work_dir=work, spawn_fn=fake_spawn, wait_s=1)
    names = [c["name"] for c in calls]
    assert names == ["reader", "vlm", "gateway"]
    assert calls[0]["port"] == 9002
    assert calls[1]["port"] == 9001
    assert calls[2]["port"] == 8000


@pytest.mark.char
def test_start_pipeline_vlm_disable_via_smoke(monkeypatch, tmp_path):
    """smoke_vlm.json с ok=False -> VLM_DISABLE=1 в env vlm."""
    work = tmp_path / "work"
    work.mkdir()
    (work / "cfg.json").write_text(json.dumps({
        "ports": {"gateway": 8000, "vlm": 9001, "reader": 9002},
    }), encoding="utf-8")
    (work / "smoke_vlm.json").write_text('{"ok": false}', encoding="utf-8")
    captured_env = {}

    def fake_spawn(name, args, env, port, **kw):
        captured_env[name] = env
        return _FakePopen()

    runner.start_pipeline(work_dir=work, spawn_fn=fake_spawn, wait_s=1)
    assert captured_env["vlm"].get("VLM_DISABLE") == "1"
    assert "VLM_DISABLE" not in captured_env["reader"]
    assert "VLM_DISABLE" not in captured_env["gateway"]

# ──────────────────── v4: диспетчеризация движка чтения ──────────────────

@pytest.mark.char
def test_reader_module_default_kansa():
    """v6.1: без ключа engine (старый cfg.json) — kansa (рецепт K1.1);
    A1 аудита: ячейка запуска v6.0.1 обходила этот диспетчер тернарником
    и поднимала reader_surya — теперь проводка идёт через runner."""
    assert runner.reader_module({}) == \
        "fsbooks_kaggle.services.reader_kansa"
    assert runner.reader_module({"reader": {}}) == \
        "fsbooks_kaggle.services.reader_kansa"


@pytest.mark.char
def test_reader_module_surya():
    assert runner.reader_module({"reader": {"engine": "surya"}}) == \
        "fsbooks_kaggle.services.reader_surya"


@pytest.mark.char
def test_reader_module_crnn_legacy():
    assert runner.reader_module({"reader": {"engine": "crnn"}}) == \
        "fsbooks_kaggle.services.reader"


@pytest.mark.char
def test_start_pipeline_spawns_reader_kansa_by_default(tmp_path):
    """v6.1: cfg без engine → spawn reader_kansa (K1.1), не v4/legacy."""
    work = tmp_path / "work"
    work.mkdir()
    (work / "cfg.json").write_text(json.dumps({
        "ports": {"gateway": 8000, "vlm": 9001, "reader": 9002},
    }), encoding="utf-8")
    calls = []

    def fake_spawn(name, args, env, port, **kw):
        calls.append({"name": name, "args": list(args)})
        return _FakePopen()

    runner.start_pipeline(work_dir=work, spawn_fn=fake_spawn, wait_s=1)
    assert calls[0]["args"] == ["-m",
                                "fsbooks_kaggle.services.reader_kansa"]


@pytest.mark.char
def test_start_pipeline_engine_crnn_spawns_legacy(tmp_path):
    work = tmp_path / "work"
    work.mkdir()
    (work / "cfg.json").write_text(json.dumps({
        "ports": {"gateway": 8000, "vlm": 9001, "reader": 9002},
        "reader": {"engine": "crnn"},
    }), encoding="utf-8")
    calls = []

    def fake_spawn(name, args, env, port, **kw):
        calls.append({"name": name, "args": list(args)})
        return _FakePopen()

    runner.start_pipeline(work_dir=work, spawn_fn=fake_spawn, wait_s=1)
    assert calls[0]["args"] == ["-m", "fsbooks_kaggle.services.reader"]


# ─────────────────── 5.3.2: kill_group / дерево процессов ────────────────

@pytest.mark.char
class TestKillGroup:
    def test_leader_killed_by_group(self, monkeypatch):
        """pid == pgid (сервис стартован с start_new_session) → killpg."""
        calls = {}
        monkeypatch.setattr(runner.os, "getpgid", lambda pid: pid)
        monkeypatch.setattr(runner.os, "killpg",
                            lambda pgid, sig: calls.setdefault(
                                (pgid, sig), 0) or calls.__setitem__(
                                (pgid, sig), calls[(pgid, sig)] + 1))
        assert runner.kill_group(4242) is True
        assert (4242, runner.signal.SIGKILL) in calls

    def test_non_leader_not_killed(self, monkeypatch):
        """pid != pgid (сервис БЕЗ start_new_session, делит группу с
        ядром ноутбука) — killpg пришибил бы ядро: не трогаем."""
        calls = []
        monkeypatch.setattr(runner.os, "getpgid", lambda pid: 1)
        monkeypatch.setattr(runner.os, "killpg",
                            lambda pgid, sig: calls.append((pgid, sig)))
        assert runner.kill_group(4242) is False
        assert calls == []

    def test_dead_pid_safe(self, monkeypatch):
        """Процесс уже мёртв — ProcessLookupError, не исключение наружу."""
        def boom(pid):
            raise ProcessLookupError(pid)
        monkeypatch.setattr(runner.os, "getpgid", boom)
        assert runner.kill_group(4242) is False


@pytest.mark.char
class TestStopKillsTree:
    def test_stop_finishing_group(self, monkeypatch):
        """stop() после terminate добивает ГРУППУ — осиротевший
        EngineCore (~10,9 ГБ на GPU, лог 2026-11-11 04:30) умирает
        вместе с родителем."""
        fake = _FakePopen()
        fake.pid = 555
        runner.RUN["vlm"] = fake
        groups = []
        monkeypatch.setattr(runner.os, "getpgid", lambda pid: pid)
        monkeypatch.setattr(runner.os, "killpg",
                            lambda pgid, sig: groups.append(pgid))
        runner.stop(["vlm"])
        assert fake.terminated is True
        assert groups == [555]              # группа добита

    def test_spawn_posix_new_session(self, monkeypatch, tmp_path):
        """spawn() на POSIX передаёт start_new_session=True — сервис
        становится лидером группы (иначе kill_group его не найдёт)."""
        seen = {}

        class _RecPopen(_FakePopen):
            def __init__(self, *args, **kw):
                seen.update(kw)
                super().__init__(*args, **kw)

        monkeypatch.setattr(runner.subprocess, "Popen", _RecPopen)
        monkeypatch.setattr(runner, "ping_health",
                            lambda url, timeout=3: {"ready": True})
        runner.spawn("vlm", ["-m", "x"], {}, 9001, wait_s=1,
                     logs_dir=tmp_path)
        assert seen.get("start_new_session") is True

    def test_stop_by_pids_uses_kill_group(self, monkeypatch, tmp_path):
        """stop_by_pids: pid-файл от 5.3.2 (лидер группы) — kill_group;
        старый pid (не лидер) — SIGTERM самому процессу."""
        work = tmp_path
        (work / "run_pids.json").write_text(json.dumps(
            {"vlm": 777, "gateway": 888}))
        killed_groups, termed = [], []
        monkeypatch.setattr(runner.os, "getpgid",
                            lambda pid: pid if pid == 777 else 1)
        monkeypatch.setattr(runner.os, "killpg",
                            lambda pgid, sig: killed_groups.append(pgid))
        monkeypatch.setattr(runner.os, "kill",
                            lambda pid, sig: termed.append(pid))
        stopped = runner.stop_by_pids(work)
        assert sorted(stopped) == ["gateway", "vlm"]
        assert killed_groups == [777]       # vlm — лидер, группа убита
        assert termed == [888]              # gateway — старый запуск, SIGTERM
        assert not (work / "run_pids.json").exists()


@pytest.mark.char
class TestStopReapedLeader:
    """5.3.2b: лидер группы РЕАПНУТ (terminate→wait / poll) — getpgid
    даёт ESRCH, но группа с детьми-сиротами (EngineCore, ~10,9 ГБ)
    живёт. stop() бьёт killpg(pid) напрямую: лидерство гарантировано
    нашим spawn() со start_new_session, а не опросом ядра."""

    def test_stop_group_survives_reaped_leader(self, monkeypatch):
        fake = _FakePopen()
        fake.pid = 556
        runner.RUN["vlm"] = fake

        def esrch(pid):
            raise ProcessLookupError(pid)

        groups = []
        monkeypatch.setattr(runner.os, "getpgid", esrch)
        monkeypatch.setattr(runner.os, "killpg",
                            lambda pgid, sig: groups.append(pgid))
        runner.stop(["vlm"])
        assert fake.terminated is True
        assert groups == [556]              # группа добита мимо ESRCH

    def test_stop_already_dead_still_kills_group(self, monkeypatch):
        """Родитель умер ДО stop() (poll()!=None — реапнут): группа
        детей всё равно добивается."""
        fake = _FakePopen()
        fake.pid = 557
        fake._alive = False                # уже мёртв
        runner.RUN["reader"] = fake

        def esrch(pid):
            raise ProcessLookupError(pid)

        groups = []
        monkeypatch.setattr(runner.os, "getpgid", esrch)
        monkeypatch.setattr(runner.os, "killpg",
                            lambda pgid, sig: groups.append(pgid))
        runner.stop(["reader"])
        assert groups == [557]

    def test_killpg_esrch_quiet(self, monkeypatch):
        """Группы уже нет (ESRCH) — тихо False, без исключения."""

        def esrch(pgid, sig):
            raise ProcessLookupError(pgid)

        monkeypatch.setattr(runner.os, "killpg", esrch)
        assert runner._killpg_safe(558) is False