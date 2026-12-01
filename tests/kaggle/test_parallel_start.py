# -*- coding: utf-8 -*-
"""5.3.0 (Problem 4): сводное ожидание параллельного старта.

Живой прогон 2026-11-10: ячейка «5) Запуск конвейера + туннель»
поднимала сервисы строго последовательно (73 с reader + 4,5 мин VLM +
gateway + туннель ≈ 6,5–8 минут). wait_all убирает очередь: все
компоненты ждутся одним циклом, время = самому тяжёлому.
"""
from __future__ import annotations

import pytest

from fsbooks_kaggle.deploy.parallel_start import summarize, wait_all


class _Clock:
    """Фейковое время + sleep: шаг только в sleep, без реальных пауз."""

    def __init__(self):
        self.t = 1000.0

    def now(self):
        return self.t

    def sleep(self, s):
        self.t += s


@pytest.fixture()
def clock():
    return _Clock()


def _spec(name, *, deadline=900, health=None, expect_ready=True,
          expect_ok=False, is_dead=None, dead_note=None, url=None):
    return {"name": name, "deadline_s": deadline, "health": health,
            "expect_ready": expect_ready, "expect_ok": expect_ok,
            "is_dead": is_dead, "dead_note": dead_note, "url": url}


@pytest.mark.char
class TestWaitAll:
    def test_all_ready_one_pass(self, clock):
        """Все отвечают готовыми на первом опросе → один проход цикла."""
        lines = []
        specs = [
            _spec("reader", health=lambda: {"ready": True, "model": "surya"}),
            _spec("vlm", health=lambda: {"ready": True}),
            _spec("gateway", health=lambda: {"ok": True}, expect_ready=False),
        ]
        done = wait_all(specs, poll_s=3, sleep=clock.sleep, now=clock.now,
                        say=lines.append)
        assert {n: v["ok"] for n, v in done.items()} == {
            "reader": True, "vlm": True, "gateway": True}
        # один sleep-шаг = 3 секунды от старта
        assert all(v["elapsed_s"] == 3.0 for v in done.values())
        assert any("[reader] ✓" in l for l in lines)
        assert any("[vlm] ✓" in l for l in lines)

    def test_slow_component_waits(self, clock):
        """VLM отвечает только после четвёртого опроса — ждём."""
        state = {"n": 0}

        def vlm_health():
            state["n"] += 1
            return {"ready": True} if state["n"] >= 4 else None

        done = wait_all(
            [_spec("reader", health=lambda: {"ready": True}),
             _spec("vlm", health=vlm_health)],
            poll_s=3, sleep=clock.sleep, now=clock.now, say=print)
        assert done["reader"]["elapsed_s"] == 3.0
        assert done["vlm"]["elapsed_s"] == 12.0
        assert done["vlm"]["ok"] is True

    def test_not_ready_not_done(self, clock):
        """/health отвечает, но ready=False → продолжаем ждать."""
        done = wait_all(
            [_spec("vlm", health=lambda: {"ready": False, "error": "грузится"})],
            poll_s=3, sleep=clock.sleep, now=clock.now, say=print)
        # никогда не стал ready → timeout по дедлайну
        assert done["vlm"]["ok"] is False

    def test_dead_process_recorded(self, clock):
        """Процесс умер → ok=False, хвост лога (dead_note) напечатан."""
        lines = []
        done = wait_all(
            [_spec("reader", is_dead=lambda: True,
                   dead_note=lambda: "rc=1; ImportError: surya")],
            poll_s=3, sleep=clock.sleep, now=clock.now, say=lines.append)
        assert done["reader"] == {"ok": False, "elapsed_s": 3.0}
        assert any("УМЕР" in l and "rc=1" in l for l in lines)

    def test_dead_not_polled_after_done(self, clock):
        """После смерти is_dead/health больше не зовутся."""
        calls = {"dead": 0, "health": 0}

        def is_dead():
            calls["dead"] += 1
            return True

        wait_all([_spec("reader", is_dead=is_dead,
                        health=lambda: calls.__setitem__(
                            "health", calls["health"] + 1) or {"ready": True})],
                 poll_s=3, sleep=clock.sleep, now=clock.now, say=print)
        # health не звался ни разу: смерть проверяется раньше
        assert calls["health"] == 0

    def test_timeout(self, clock):
        """Дедлайн истёк без ответа → ok=False с таймаутом."""
        lines = []
        done = wait_all(
            [_spec("gateway", deadline=6, health=lambda: None)],
            poll_s=3, sleep=clock.sleep, now=clock.now, say=lines.append)
        assert done["gateway"]["ok"] is False
        # 3 с — ещё нет, 6 с — не больше, 9 с — timeout
        assert done["gateway"]["elapsed_s"] == 9.0
        assert any("timeout" in l for l in lines)

    def test_url_component(self, clock):
        """Туннель: непустой URL = готово; пустой = ждём до дедлайна."""
        state = {"n": 0}

        def url():
            state["n"] += 1
            return ("https://x.trycloudflare.com"
                    if state["n"] >= 3 else "")

        done = wait_all([_spec("tunnel", deadline=90, url=url)],
                        poll_s=3, sleep=clock.sleep, now=clock.now,
                        say=print)
        assert done["tunnel"]["ok"] is True
        assert done["tunnel"]["url"] == "https://x.trycloudflare.com"
        assert done["tunnel"]["elapsed_s"] == 9.0

    def test_url_timeout(self, clock):
        done = wait_all([_spec("tunnel", deadline=6, url=lambda: "")],
                        poll_s=3, sleep=clock.sleep, now=clock.now,
                        say=print)
        assert done["tunnel"]["ok"] is False

    def test_health_exception_tolerated(self, clock):
        """fetch бросает исключение (сеть мигнула) → трактуем как «нет
        ответа», цикл продолжается."""
        def broken():
            raise OSError("conn refused")

        done = wait_all([_spec("gw", deadline=3, health=broken)],
                        poll_s=3, sleep=clock.sleep, now=clock.now,
                        say=print)
        assert done["gw"]["ok"] is False   # по таймауту, не по крэшу

    def test_mixed_pipeline(self, clock):
        """Боевой расклад: reader жив, vlm умирает, gateway готов,
        туннель отдаёт URL — все фиксируются корректно."""
        done = wait_all(
            [_spec("reader", health=lambda: {"ready": True}),
             _spec("vlm", is_dead=lambda: True,
                   dead_note=lambda: "rc=2; KV-потолок"),
             _spec("gateway", expect_ready=False,
                   health=lambda: {"ok": True}),
             _spec("tunnel", url=lambda: "https://t.trycloudflare.com")],
            poll_s=3, sleep=clock.sleep, now=clock.now, say=print)
        assert done["reader"]["ok"] is True
        assert done["vlm"]["ok"] is False
        assert done["gateway"]["ok"] is True
        assert done["tunnel"]["ok"] is True


@pytest.mark.char
class TestExpectOk:
    """5.3.2 (проверка запуска 2026-11-11 04:30): ложный «[vlm] ✓».

    У структурировщика ready=True значит «попытка загрузки закончена»,
    а ok=False — «не получилось» (лестница исчерпана). Живой прогон:
    сводка ячейки запуска показывала ✓, конвейер тихо деградировал в
    htr, пока пользователь не полез в logs/vlm.log.
    """

    def _vlm_spec(self, health):
        return _spec("vlm", health=health, expect_ok=True)

    def test_ready_but_not_ok_fails_fast(self, clock):
        """ready=True, ok=False → ✗ на ПЕРВОМ же опросе (не 900 с)."""
        lines = []
        done = wait_all(
            [self._vlm_spec(lambda: {"ready": True, "ok": False,
                                     "error": "ни одна конфигурация "
                                              "не взлетела"})],
            poll_s=3, sleep=clock.sleep, now=clock.now, say=lines.append)
        assert done["vlm"]["ok"] is False
        assert done["vlm"]["elapsed_s"] == 3.0      # сразу, без дедлайна
        assert done["vlm"]["error"].startswith("ни одна")
        assert any("[vlm] ✗" in l and "ни одна" in l for l in lines)

    def test_ready_and_ok_passes(self, clock):
        done = wait_all(
            [self._vlm_spec(lambda: {"ready": True, "ok": True,
                                     "model": "Qwen3-VL-4B"})],
            poll_s=3, sleep=clock.sleep, now=clock.now, say=print)
        assert done["vlm"]["ok"] is True

    def test_no_ok_key_legacy_behaviour(self, clock):
        """ok в /health нет (reader/gateway-стайл) — старое поведение:
        ready=True достаточно, expect_ok не мешает."""
        done = wait_all(
            [self._vlm_spec(lambda: {"ready": True, "model": "x"})],
            poll_s=3, sleep=clock.sleep, now=clock.now, say=print)
        assert done["vlm"]["ok"] is True

    def test_without_expect_ok_old_false_positive(self, clock):
        """Без expect_ok поведение НЕ изменилось (обратная совместимость):
        ready=True при ok=False по-прежнему ✓ — какgateway-подобные спеки."""
        done = wait_all(
            [_spec("vlm", health=lambda: {"ready": True, "ok": False})],
            poll_s=3, sleep=clock.sleep, now=clock.now, say=print)
        assert done["vlm"]["ok"] is True

    def test_loading_not_prematurely_failed(self, clock):
        """ready=False (ещё грузится) — expect_ok НЕ фиксирует провал:
        ждём до готовности/дедлайна, как раньше."""
        state = {"n": 0}

        def vlm_health():
            state["n"] += 1
            if state["n"] >= 3:
                return {"ready": True, "ok": True}
            return {"ready": False}

        done = wait_all([self._vlm_spec(vlm_health)],
                        poll_s=3, sleep=clock.sleep, now=clock.now,
                        say=print)
        assert done["vlm"]["ok"] is True
        assert done["vlm"]["elapsed_s"] == 9.0


@pytest.mark.char
class TestSummarize:
    def test_all_ok(self, clock):
        lines = []
        done = {"reader": {"ok": True, "elapsed_s": 73.0},
                "vlm": {"ok": True, "elapsed_s": 275.0}}
        ok = summarize(done, clock.t - 300, now=clock.now, say=lines.append)
        assert ok is True
        assert any("275" in l for l in lines)

    def test_failure(self, clock):
        done = {"vlm": {"ok": False, "elapsed_s": 12.0}}
        assert summarize(done, clock.t - 20, now=clock.now,
                         say=print) is False

    def test_empty(self, clock):
        assert summarize({}, clock.t, now=clock.now, say=print) is False