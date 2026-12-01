# -*- coding: utf-8 -*-
"""v6.2.5 (K-BAT-3/K-OUT-002/K-GPU-002): скорость и наблюдаемость VLM.

Диагноз прогона v6.2.4 (T4 ×2, 2026-11-16, книга Kazan 1908):
  • VLM — 93% времени страницы, но движок работал строго ПО ОДНОЙ
    странице: /structure держал _GPU_LOCK на всё время разбора, а
    бекенд присылал страницы парами (indexer.concurrency=2). Вторая
    страница ждала в лочке — max_num_seqs=2 простаивал;
  • ответы плотных страниц (0020-L/0020-R) резались на капе 4096
    (len=8192 позволял 6144) → сплит → 234/396 с и задвоенные
    фрагменты в заметках;
  • в логе бекенда «модель both» читалась как «обе GPU», хотя
    both = ОБЕ МОДЕЛИ (HTR+VLM); раскладка GPU: VLM→0, HTR→1.

Фикс v6.2.5:
  • диспетчер: все /structure → очередь; до max_num_seqs страниц за
    цикл, их ПЕРВЫЕ генерации — одним _generate_batch (один LLM.chat);
    одна страница в очереди — соло-путь 1:1 v6.2.4;
  • прегенерации батча доезжают до чанк-цикла через thread-local
    (_PG_TLS) — сигнатура _structure_locked(body, t0) не изменилась
    ( characterization-тесты и патчи остаются валидны);
  • cfg.vlm.max_tokens 4096 → 6144, cfg.vlm.batch_wait_s = 10;
  • /health шлюза: layout (gpu0/gpu1), vlm_details, phase-секунды.

Тесты не требуют vllm/torch: движок и батч — моки.
"""
from __future__ import annotations

import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO_ROOT / "fsbooks_kaggle"))

from services import structurer as S  # noqa: E402

GOOD = ('{"records": [{"n": 1, "source_lines": [1], '
        '"persons": [{"f": "Иванъ", "source_lines": [1]}]}]}')
GOOD2 = ('{"records": [{"n": 1, "source_lines": [1], '
         '"persons": [{"f": "Анна", "source_lines": [1]}]}]}')


def _lines(n):
    return [{"n": i + 1, "text": f"строка {i + 1}",
             "bbox": [0, i * 10, 100, i * 10 + 8],
             "bbox_norm": [0.0, i / max(n, 1), 0.1,
                           (i + 1) / max(n, 1)]}
            for i in range(n)]


def _body(page_id="t1", n_lines=4):
    return S.StructureIn(image_b64="img-b64-" + page_id,
                         doc_type="метрика", profile={},
                         lines=_lines(n_lines), mode="htr+vlm",
                         page_id=page_id, book="B")


class _VEnv:
    """Контекст: V с настройками батчинга + восстановление.

    getattr с дефолтом: test_v622_batch.py после себя ДЕЛАЕТ del S.V
    (модульный атрибут исчезает) — не полагаемся на его существование.
    """

    def __init__(self, monkeypatch, **over):
        # test_v622/620 после себя оставляют del S.V и ЗАМЕНУ S.STATE на
        # урезанный fake без model/error — не полагаемся на их состояние:
        # поднимаем собственные чистые V и STATE, на выходе возвращаем.
        self.saved_v = getattr(S, "V", {})
        self.saved_state = getattr(S, "STATE", None)
        # v6.2.9: max_tokens 2048 — refs-норматив (K-OUT-005); с ним
        # worst-оценка пары ~4,7k×2×1,05 ≤ фоллбека 13000 — admission
        # допускает батч (прежде 6144 давал ~18,5k → отказ → соло)
        v = {"max_num_seqs": 2, "batch_wait_s": 0.4, "chunk_lines": 65,
             "max_tokens": 2048}
        v.update(over)
        S.V = v
        S.STATE = S._State()
        S.STATE.max_len = 8192
        S.STATE.ok = True
        S.STATE.ready = True
        S.STATE.model = "fake-4B"

    def __enter__(self):
        return self

    def __exit__(self, *a):
        S.V = self.saved_v
        S.STATE = self.saved_state


# ─────────────────────── _first_round_chunks ───────────────────────────

class TestFirstRoundChunks:
    def test_single_chunk(self, monkeypatch):
        with _VEnv(monkeypatch):
            out = S._first_round_chunks(_body(n_lines=30))
        assert len(out) == 1
        assert out[0][1] == "img-b64-t1", "весь образ, без кропа"

    def test_two_chunks_dense_page(self, monkeypatch):
        crop_calls = []

        def fake_crop(b64, lines):
            crop_calls.append(list(lines))
            return "crop-" + str(len(crop_calls))

        monkeypatch.setattr(S, "_crop_image_to_lines", fake_crop)
        with _VEnv(monkeypatch):
            out = S._first_round_chunks(_body(n_lines=80))
        assert len(out) == 2, "плотная страница (>65 строк) — 2 чанка"
        # чанки с перекрытием 5 строк (P2-5): 39 + 46 = 80 + 5
        assert len(out[0][0]) + len(out[1][0]) == 80 + 5, \
            "перекрытие 5 строк между чанками (by design, P2-5)"
        assert out[0][0] and out[1][0]
        assert all(b.startswith("crop-") for _l, b in out)
        assert len(crop_calls) == 2


# ─────────── потребление прегенераций чанк-циклом (thread-local) ───────

class TestPregenConsumption:
    def test_single_chunk_takes_pregen_once(self, monkeypatch):
        captured = {}

        def fake_rfl(doc_type, profile, lines, image_b64,
                     depth=0, pregen=None):
            captured["pregen"] = pregen
            captured["depth"] = depth
            return {"records": []}, None, ""

        monkeypatch.setattr(S, "_records_for_lines", fake_rfl)
        pg = (["msgs"], {"schema": 1}, GOOD, None, "stop", 100)
        with _VEnv(monkeypatch):
            S._PG_TLS.pregens = [pg]
            try:
                res = S._structure_locked(_body(), time.time())
            finally:
                assert S._PG_TLS.pregens is None, "потреблены один раз"
        assert captured["pregen"] is pg
        assert captured["depth"] == 0
        assert res["ok"] is True

    def test_no_pregen_is_plain_path(self, monkeypatch):
        captured = {}

        def fake_rfl(doc_type, profile, lines, image_b64,
                     depth=0, pregen=None):
            captured["pregen"] = pregen
            return {"records": []}, None, ""

        monkeypatch.setattr(S, "_records_for_lines", fake_rfl)
        with _VEnv(monkeypatch):
            S._PG_TLS.pregens = None
            S._structure_locked(_body(), time.time())
        assert captured["pregen"] is None

    def test_records_for_lines_passes_pregen_to_generate(self, monkeypatch):
        """pregen доезживает до _generate_records только на верхнем вызове."""
        seen = []

        def fake_gr(doc_type, profile, lines, image_b64, pregen=None):
            seen.append(pregen)
            return {"records": []}, None, ""

        monkeypatch.setattr(S, "_generate_records", fake_gr)
        pg = (["m"], {"s": 1}, GOOD, None, "stop", 10)
        S._records_for_lines("метрика", {}, _lines(4), "b64",
                             pregen=pg)
        assert seen == [pg]


# ────────────────── диспетчер: батч первых генераций ───────────────────

class TestDispatcher:
    def test_two_pages_one_batch(self, monkeypatch):
        """Две страницы в очереди → ПЕРВЫЕ генерации одним
        _generate_batch (один LLM.chat на обе), результаты каждой
        странице — свои, порядок сохранён."""
        batches = []

        def fake_batch(reqs):
            batches.append(len(reqs))
            assert len(reqs) == 2
            return [(GOOD, None, "stop", 100), (GOOD2, None, "stop", 120)]

        monkeypatch.setattr(S, "_generate_batch", fake_batch)
        monkeypatch.setattr(S, "prepare_image", lambda b64: b64)
        with _VEnv(monkeypatch):
            with ThreadPoolExecutor(max_workers=2) as pool:
                f1 = pool.submit(S.structure, _body("A"))
                time.sleep(0.02)
                f2 = pool.submit(S.structure, _body("B"))
                r1, r2 = f1.result(timeout=30), f2.result(timeout=30)
        assert batches == [2], f"ожидался один батч из 2: {batches}"
        assert r1["ok"] and r2["ok"]
        assert r1["records"][0]["persons"][0]["f"] == "Иванъ"
        assert r2["records"][0]["persons"][0]["f"] == "Анна", \
            "результаты не перепутаны между страницами"

    def test_single_page_direct_locked(self, monkeypatch):
        """Одна страница — соло-путь: прямой _structure_locked, без
        сборки первых запросов и без _generate_batch."""
        calls = []

        def fake_locked(body, t0):
            calls.append(body.page_id)
            return {"ok": True, "records": [], "vlm_notes": [],
                    "meta": {"model": "m"}}

        def no_batch(reqs):
            raise AssertionError("соло-страница не должна батчиться")

        monkeypatch.setattr(S, "_structure_locked", fake_locked)
        monkeypatch.setattr(S, "_generate_batch", no_batch)
        with _VEnv(monkeypatch, batch_wait_s=0.2):
            r = S.structure(_body("solo"))
        assert r["ok"] is True
        assert calls == ["solo"]

    def test_batch_failure_falls_back_solo(self, monkeypatch):
        """Батч целиком упал → обе страницы по одной (старый путь),
        каждая получает честный результат."""
        locked = []

        def fake_locked(body, t0):
            locked.append(body.page_id)
            return {"ok": True, "records": [], "vlm_notes": [],
                    "meta": {}}

        def boom_batch(reqs):
            raise RuntimeError("vllm batch died")

        monkeypatch.setattr(S, "_structure_locked", fake_locked)
        monkeypatch.setattr(S, "_generate_batch", boom_batch)
        with _VEnv(monkeypatch):
            with ThreadPoolExecutor(max_workers=2) as pool:
                f1 = pool.submit(S.structure, _body("X"))
                time.sleep(0.02)
                f2 = pool.submit(S.structure, _body("Y"))
                r1, r2 = f1.result(timeout=30), f2.result(timeout=30)
        assert r1["ok"] and r2["ok"]
        assert sorted(locked) == ["X", "Y"], \
            "после провала батча — соло-путь обеих страниц"

    def test_dispatcher_error_returns_ok_false(self, monkeypatch):
        """Падение _structure_locked — честный ok=False (контракт
        прежнего try/except в structure() сохранён)."""

        def boom(body, t0):
            raise RuntimeError("fake OOM")

        monkeypatch.setattr(S, "_structure_locked", boom)
        with _VEnv(monkeypatch, batch_wait_s=0.2):
            r = S.structure(_body("err"))
        assert r["ok"] is False
        assert "OOM" in r["error"]
        assert r["records"] == []


# ─────────────────── кап токенов: 6144 при len=8192 ────────────────────

class TestMaxTokensCap:
    def test_cap_6144_at_8192(self):
        assert S._max_tokens_cap(6144, 8192) == 6144, \
            "len=8192: резерв 2048, cfg 6144 больше не зажимается до 4096"

    def test_cap_2048_at_4096_unchanged(self):
        assert S._max_tokens_cap(6144, 4096) == 2048, \
            "ступень 4096: как в v6.2.4 — max(1024, 4096-2048)"

    def test_defaults(self):
        """v6.2.9: max_tokens 2048 (refs-норматив, K-OUT-005),
        batch_wait_s 12 (K-PAIR-002); кап-функция по-прежнему
        допускает до 6144 при len=8192 (см. test_cap_6144_at_8192)."""
        from fsbooks_kaggle.config import DEFAULTS
        v = DEFAULTS["vlm"]
        assert v["max_tokens"] == 2048
        # v6.2.9 (K-PAIR-002): окно 20 → 12 с (барьер пар 30 с)
        assert v["batch_wait_s"] == 12
        assert v["max_num_seqs"] == 2


# ─────────────────── /health шлюза: layout + phase ─────────────────────

class TestGatewayHealth:
    def test_health_layout_and_phase(self, tmp_path, monkeypatch):
        from fsbooks_kaggle.gateway import app as gw
        monkeypatch.setenv("GATEWAY_WORK", str(tmp_path))
        (tmp_path / "cfg.json").write_text("{}", encoding="utf-8")
        gw._INITIALIZED = False
        gw.STATS.clear()
        gw.STATS.update({"done": 0, "errors": 0, "in_flight": 0,
                         "last": "", "cache_hits": 0})
        gw._PHASE.update({"pages": 0, "htr_s": 0.0, "vlm_s": 0.0,
                          "vlm_wait_s": 0.0, "vlm_gen_s": 0.0})

        class _Resp:
            def __init__(self, js):
                self._js = js

            def json(self):
                return self._js

        monkeypatch.setattr(gw.requests, "get",
                            lambda url, timeout=5: _Resp(
                                {"ok": True, "vram_gb": 2.6}))
        monkeypatch.setattr(gw, "VLM", "http://127.0.0.1:9001")
        monkeypatch.setattr(gw, "READER", "http://127.0.0.1:9002")
        # чужие тесты оставляют ЗАКРЫТЫЙ JobsDB в глобале — нашему
        # /health он не нужен; кэш живости VLM (60 с) тоже сбрасываем
        monkeypatch.setattr(gw, "_JOBS", None)
        monkeypatch.setattr(gw, "_VLM_STATE",
                            {"checked_at": 0.0, "ok": None, "error": ""})
        js = gw.health()
        assert js["backends"] == {"htr": True, "vlm": True}
        assert "gpu0" in js["layout"] and "gpu1" in js["layout"]
        assert "VLM" in js["layout"]["gpu0"]
        # v6.2.6 (K-OBS): в phase добавлены vlm_wait_s/vlm_gen_s
        assert js["phase"] == {"pages": 0, "htr_s": 0.0, "vlm_s": 0.0,
                               "vlm_wait_s": 0.0, "vlm_gen_s": 0.0}
        assert js["vlm_details"]["vram_gb"] == 2.6
