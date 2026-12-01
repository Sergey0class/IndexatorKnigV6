# -*- coding: utf-8 -*-
"""v6.2.8/v6.2.9 — тесты admission по worst-токенам и диспетчера v3.

Порт tests/kaggle/test_v627_admission.py (v6.2.7) на API v6.2.8/6.2.9.
Что изменилось и почему тесты переписаны, а не скопированы:

  • Оценка запроса теперь ТОЧНАЯ, а не эвристика с калибровкой:
    _req_worst = _text_tokens (токенизатор движка; фоллбек len/1,6)
    + _img_tokens (ceil(W/28)×ceil(H/28), патч 14 + merge 2×2)
    + кап max_tokens. Калибровка EMA (_adm_calibrate) и адаптивный
    запас (детектор вытеснения, safety 1,10→1,18) УДАЛЕНЫ за
    ненадобностью — admission теперь не пускает невлезающие пары
    по построению (K-ADM-001..003 v6.2.8);
  • Конфиг: vlm.kv_budget (>0 — явно; 0 — авто: лог vLLM → движок →
    фоллбек 13 000; <0 — батчинг выключен) вместо пары
    admission/kv_budget_tokens (K-ADM-002). Запас — фиксированный
    _ADM_SAFETY = 1,05 (бюджет из лога больше НЕ умножается на 0,90);
  • Критерий допуска группы (K-ADM-004, хотфикс v6.2.9): сумма n_seq
    (=max_num_seqs) НАИБОЛЬШИХ worst × 1,05 ≤ KV — плотная страница
    (2 чанка) + сосед допускаются, если два самых тяжёлых запроса
    группы влезают. Прежняя сумма ВСЕХ worst отвергала такие пары
    всегда (контрольный прогон 2026-11-16: 0005+0007 top-2 11208 ≤
    14872 при Σall 16147 — единственная причина E.batched=0);
  • «Непаруемая страница не ждёт окно» (v6.2.7) УДАЛЕНО сознательно:
    K-PAIR-002 (v6.2.8) — барьер пар шлюза (pair_wait_s 30 с) приводит
    страницы пары в очередь практически вместе, окно 12 с — только
    страховка таймаута барьера; ранний выход больше не нужен;
  • Диспетчер v3 (K-POST-001): диспетчер исполняет ТОЛЬКО первые
    генерации и будит события; пост-обработка — в потоках вызвавших
    /structure, движок сериализован _ENGINE_LOCK. Поэтому в прямых
    циклах «исполнение» = событие + прегенерации (пост делает
    вызывающий, его ждём через настоящий /structure — см.
    TestParallelPost);
  • Метрики: wait_s (очередь) + cyc_s (генерации цикла, v6.2.9)
    + gen_s (пост в вызывающем). Инвариант elapsed ≈ wait+cyc+gen;
    приёмка суммирует gen_eff = cyc_s + gen_s (acceptance._gen_eff),
    старые карточки без cyc_s — elapsed − wait.

ВСЁ ЭТО — ПЕСОЧНИЦА: без GPU, на фейковом движке. Kaggle нужен только
для приёмочного прогона (v6.2.9 — PASS 22/22, критерии A–E).
"""
from __future__ import annotations

import base64
import io
import threading
import time

import pytest

from fsbooks_kaggle.services import structurer as S


# ────────────────────────── фикстуры-помощники ───────────────────────────

def _tiny_jpeg_b64(w: int = 48, h: int = 48) -> str:
    from PIL import Image
    img = Image.new("RGB", (w, h), (220, 220, 210))
    buf = io.BytesIO()
    img.save(buf, "JPEG", quality=85)
    return base64.b64encode(buf.getvalue()).decode()


class _FakeBody:
    def __init__(self, pid: str, n_lines: int = 3, marker: str = ""):
        mk = marker or ("PG-" + pid)
        self.page_id = pid
        self.doc_type = "метрика"
        self.profile = {}
        self.lines = [{"n": i + 1, "text": f"{mk} строка {i + 1}",
                       "bbox_norm": [0, 0, 1, 0.05]} for i in range(n_lines)]
        self.image_b64 = _tiny_jpeg_b64()
        self.book = "Kazan. Birth Records 1908 (1908)"
        self.mode = "htr+vlm"


def _mk_job(pid: str, n_lines: int = 3, marker: str = "") -> dict:
    """Работа в формате structure(): v6.2.8 убрал est/prompt_est —
    worst-токены считает диспетчер через _req_worst (фейким его в
    тестах группы, см. TestAdmissionGroup)."""
    return {"body": _FakeBody(pid, n_lines, marker), "t0": time.time(),
            "t_mono": time.monotonic(), "event": threading.Event(),
            "pregens": None, "wait_s": None, "gen_s": None}


# карта «маркер → worst-токены» для фейка _req_worst (группа-тесты)
WORST: dict[str, int] = {}


def _fake_build_request(doc_type, profile, lines, b64):
    """Маркерные messages: 1-я строка куска несёт маркер PG-…."""
    marker = ((lines[0].get("text") or "?").split() or ["?"])[0]
    msgs = [{"role": "user", "content": [
        {"type": "text", "text": "MARK " + marker},
        {"type": "image_url",
         "image_url": {"url": "data:image/jpeg;base64," + b64}}]}]
    return msgs, None


def _fake_req_worst(messages) -> int:
    text = ""
    for part in (messages[0].get("content") or []):
        if part.get("type") == "text":
            text = part.get("text") or ""
    for tok in text.split():
        if tok in WORST:
            return WORST[tok]
    return 1000


@pytest.fixture()
def kv_state(monkeypatch):
    """Изоляция KV-состояния и счётчиков между тестами."""
    saved_kv, saved_src = S.STATE.kv_tokens, S.STATE.kv_source
    monkeypatch.setattr(S.STATE, "kv_tokens", 0)
    monkeypatch.setattr(S.STATE, "kv_source", "")
    saved_stats = dict(S._DISPATCH_STATS)
    for k in ("cycles", "batched", "solo", "pages", "admit_ok",
              "admit_reject"):
        S._DISPATCH_STATS[k] = 0
    S._DISPATCH_STATS["sum_wait_s"] = 0.0
    S._DISPATCH_STATS["sum_gen_s"] = 0.0
    S._DISPATCH_STATS["last"] = ""
    S._DISPATCH_STATS["last_admit"] = ""
    WORST.clear()
    yield
    monkeypatch.setattr(S.STATE, "kv_tokens", saved_kv)
    monkeypatch.setattr(S.STATE, "kv_source", saved_src)
    S._DISPATCH_STATS.clear()
    S._DISPATCH_STATS.update(saved_stats)
    WORST.clear()


def _stats(key: str) -> int:
    return int(S._DISPATCH_STATS.get(key) or 0)


# ─────────────── K-ADM-001 (v6.2.8): worst-оценка запроса ────────────────

class TestWorstEstimator:
    """Реальные _text_tokens/_img_tokens/_req_worst (движка нет —
    фоллбеки; формулы подтверждены песочницей T3 и логами прогона)."""

    def test_img_tokens_formula(self):
        # 48×48: ceil(48/28)=2 → 2×2=4 → нижний пол 256
        assert S._img_tokens(_tiny_jpeg_b64(48, 48)) == 256
        # страница 1536×1100: ceil(1536/28)×ceil(1100/28)=55×40=2200
        # (совпадает с замером T3 песочницы v6.2.8)
        assert S._img_tokens(_tiny_jpeg_b64(1536, 1100)) == 2200

    def test_text_tokens_fallback_density(self):
        # движок не поднят → фоллбек len/1,6+1 (кириллица ~1,7–2,2
        # симв/ток у refs-промптов; делитель 1,6 ЗАВЫШАЕТ — безопасно)
        n = S._text_tokens("с" * 400)
        assert n == int(400 / 1.6) + 1

    def test_req_worst_sum_of_parts(self, kv_state, monkeypatch):
        monkeypatch.setitem(S.V, "max_tokens", 2048)
        monkeypatch.setattr(S.STATE, "max_len", 8192)
        # кап: min(2048, max(1024, 8192-2048)) = 2048
        assert S._max_tokens_cap(2048, 8192) == 2048
        msgs = [{"role": "user", "content": [
            {"type": "text", "text": "с" * 400},
            {"type": "image_url",
             "image_url": {"url": "data:image/jpeg;base64,"
                                   + _tiny_jpeg_b64(48, 48)}}]}]
        w = S._req_worst(msgs)
        assert w == (int(400 / 1.6) + 1) + 256 + 2048

    def test_req_worst_grows_with_prompt(self, kv_state, monkeypatch):
        monkeypatch.setitem(S.V, "max_tokens", 2048)
        monkeypatch.setattr(S.STATE, "max_len", 0)   # кап = cfg
        light = S._req_worst([{"role": "user", "content": [
            {"type": "text", "text": "с" * 200}]}])
        dense = S._req_worst([{"role": "user", "content": [
            {"type": "text", "text": "с" * 2000}]}])
        assert dense > light


# ─────────────── K-ADM-002 (v6.2.8): KV-бюджет и источники ───────────────

class TestKvBudget:
    def test_kv_from_vllm_log(self, kv_state, monkeypatch):
        """«GPU KV cache size: 15,616 tokens» (реальная строка лога
        vLLM 0.11.1) — бюджет РАВЕН захваченному значению: множителя
        0,90 больше нет, запас переехал в _ADM_SAFETY=1,05."""
        S._install_kv_log_handler()
        import logging
        # pytest душит root до WARNING; в проде vLLM пишет на INFO —
        # фиксируем уровень логгера, как в боевом окружении
        lg = logging.getLogger("vllm")
        monkeypatch.setattr(lg, "level", logging.INFO)
        lg.info("INFO 11-16 10:28:12 [kv_cache_utils.py:1234] "
                "GPU KV cache size: 15,616 tokens")
        assert S.STATE.kv_tokens == 15616
        assert S.STATE.kv_source.startswith("log:")
        assert S._kv_budget() == 15616

    def test_kv_from_engine_introspection(self, kv_state, monkeypatch):
        monkeypatch.setattr(S, "_kv_from_engine", lambda: 14200)
        assert S._kv_budget() == 14200
        assert S.STATE.kv_source == "engine"

    def test_kv_fallback_13000(self, kv_state, monkeypatch):
        monkeypatch.setattr(S, "_kv_from_engine", lambda: 0)
        assert S._kv_budget() == S._KV_FALLBACK == 13000

    def test_kv_cfg_explicit_override(self, kv_state, monkeypatch):
        monkeypatch.setattr(S, "_kv_from_engine", lambda: 14200)
        monkeypatch.setitem(S.V, "kv_budget", 12000)
        assert S._kv_budget() == 12000

    def test_kv_negative_disables_batching(self, kv_state, monkeypatch):
        """kill-switch: kv_budget < 0 → _kv_budget() = -1 — правило
        допуска (kv > 0) никогда не соберёт группу, все циклы соло."""
        monkeypatch.setattr(S, "_kv_from_engine", lambda: 14200)
        monkeypatch.setitem(S.V, "kv_budget", -1)
        assert S._kv_budget() == -1


# ─────────── K-ADM-003/004: группа допуска диспетчера v3 ─────────────────

class TestAdmissionGroup:
    """Логика выбора группы: расширять, пока (Σ n_seq НАИБОЛЬШИХ
    worst)×1,05 ≤ KV; отклонённые — в голову очереди (FIFO)."""

    @pytest.fixture(autouse=True)
    def _patch(self, monkeypatch):
        import queue as _queue
        self.batches: list[int] = []
        monkeypatch.setattr(S, "_JOB_Q", _queue.Queue())
        monkeypatch.setattr(S, "_build_request", _fake_build_request)
        monkeypatch.setattr(S, "_req_worst", _fake_req_worst)

        def _fake_gen(reqs):
            self.batches.append(len(reqs))
            return [("{}", None, "stop", 10)] * len(reqs)

        monkeypatch.setattr(S, "_generate_batch", _fake_gen)
        # кроп не тестируем здесь — только решение допуска
        monkeypatch.setattr(S, "_crop_image_to_lines",
                            lambda b64, ch: b64)
        monkeypatch.setitem(S.V, "max_num_seqs", 2)
        monkeypatch.setitem(S.V, "chunk_lines", 65)
        monkeypatch.setitem(S.V, "batch_wait_s", 0.5)
        monkeypatch.setitem(S.V, "kv_budget", 14000)

    def _done(self, *jobs) -> set[str]:
        return {jb["body"].page_id for jb in jobs if jb["event"].is_set()}

    def test_light_pair_batches(self, kv_state):
        """Лёгкая пара: top-2 = 5900+6600 = 12 500 ×1,05 = 13 125 ≤
        14 000 — один батч на двоих (аналог чистых батчей v6.2.6:
        26-R+27-L = 63 с)."""
        WORST.update({"PG-L1": 5900, "PG-L2": 6600})
        a = _mk_job("26-R", marker="PG-L1")
        b = _mk_job("27-L", marker="PG-L2")
        S._JOB_Q.put(a)
        S._JOB_Q.put(b)
        S._dispatch_cycle()
        assert self.batches == [2]
        assert self._done(a, b) == {"26-R", "27-L"}
        assert _stats("admit_ok") == 1
        assert _stats("batched") == 1
        assert _stats("solo") == 0
        assert _stats("pages") == 2

    def test_dense_pair_rejected_head_solo(self, kv_state):
        """Плотная пара: top-2 = 8100+7000 = 15 100 ×1,05 > 14 000 —
        батч запрещён: голова соло, партнёр — следующим циклом
        (аналог катастроф v6.2.6: 218/380 с вытеснения KV)."""
        WORST.update({"PG-D1": 8100, "PG-D2": 7000})
        a = _mk_job("28-L", marker="PG-D1")
        b = _mk_job("27-R", marker="PG-D2")
        S._JOB_Q.put(a)
        S._JOB_Q.put(b)
        S._dispatch_cycle()
        assert self.batches == [1]
        assert self._done(a, b) == {"28-L"}          # партнёр ждёт
        assert _stats("admit_reject") == 1
        assert _stats("solo") == 1
        S._dispatch_cycle()                          # партнёр из головы
        assert self.batches == [1, 1]
        assert self._done(a, b) == {"28-L", "27-R"}
        assert _stats("batched") == 0

    def test_kadm004_dense_two_chunk_plus_neighbor(self, kv_state):
        """K-ADM-004 (хотфикс v6.2.9): плотная страница (2 чанка,
        worst 7000+4200) + сосед (4400). Сумма ВСЕХ worst = 15 600
        ×1,05 > 14 000 — прежнее правило ОТКАЗАЛО бы (и в контрольном
        прогоне v6.2.8 отказало: E.batched=0). Новое правило: топ-2
        = 7000+4400 = 11 400 ×1,05 = 11 970 ≤ 14 000 — ДПУСК: все 3
        запроса одним LLM.chat, обе страницы-executor'ы разбужены."""
        WORST.update({"PG-0005C1": 7000, "PG-0005C2": 4200,
                      "PG-0007": 4400})
        # 70 строк: чанк 1 — маркер C1, чанк 2 — C2. Граница i<25 —
        # ЗАРАНЕЕ возможной точки разреза (окно [28,42] от центра 35,
        # см. _split_chunks): у обоих чанков однозначный маркер.
        a = _mk_job("0005-L", n_lines=70, marker="PG-0005C1")
        a["body"].lines = [
            {"n": i + 1,
             "text": ("PG-0005C1" if i < 25 else "PG-0005C2")
                     + f" строка {i + 1}",
             "bbox_norm": [0, 0, 1, 0.05]} for i in range(70)]
        b = _mk_job("0007-R", marker="PG-0007")
        S._JOB_Q.put(a)
        S._JOB_Q.put(b)
        S._dispatch_cycle()
        assert self.batches == [3]                   # 2 чанка + сосед
        assert self._done(a, b) == {"0005-L", "0007-R"}
        assert _stats("admit_ok") == 1
        # прегенерации: у плотной — 2 генерации, у соседа — 1
        assert a["pregens"] is not None and len(a["pregens"]) == 2
        assert b["pregens"] is not None and len(b["pregens"]) == 1

    def test_safety_margin_boundary(self, kv_state):
        """Запас 1,05 — граница: 6000+6600=12 600×1,05=13 230 ≤ 14 000
        (допуск); 6800+6600=13 400×1,05=14 070 > 14 000 (отказ)."""
        for wa, wb, admit in ((6000, 6600, True), (6800, 6600, False)):
            self.batches.clear()
            S._DISPATCH_STATS["admit_ok"] = 0
            S._DISPATCH_STATS["admit_reject"] = 0
            WORST.clear()
            WORST.update({"PG-A": wa, "PG-B": wb})
            S._JOB_Q.put(_mk_job("A", marker="PG-A"))
            S._JOB_Q.put(_mk_job("B", marker="PG-B"))
            S._dispatch_cycle()
            assert self.batches == ([2] if admit else [1]), (wa, wb)

    def test_kill_switch_negative_kv_all_solo(self, kv_state,
                                              monkeypatch):
        """kv_budget < 0: группы не собираются никогда — строгие соло
        (аварийный режим «батчинг выключен», аналог admission=False
        v6.2.7, но без слепого батчинга: наоборот, всё соло)."""
        monkeypatch.setitem(S.V, "kv_budget", -1)
        WORST.update({"PG-K1": 3000, "PG-K2": 3000})  # лёгкие — но соло
        a = _mk_job("A", marker="PG-K1")
        b = _mk_job("B", marker="PG-K2")
        S._JOB_Q.put(a)
        S._JOB_Q.put(b)
        S._dispatch_cycle()
        assert self.batches == [1]
        assert self._done(a, b) == {"A"}
        assert _stats("admit_reject") == 1


class TestRejectedPartnerFifo:
    """Отклонённый партнёр возвращается в ГОЛОВУ очереди: порядок
    FIFO сохраняется, новых страниц не подпускает вперёд."""

    @pytest.fixture(autouse=True)
    def _patch(self, monkeypatch):
        import queue as _queue
        self.batches: list[int] = []
        monkeypatch.setattr(S, "_JOB_Q", _queue.Queue())
        monkeypatch.setattr(S, "_build_request", _fake_build_request)
        monkeypatch.setattr(S, "_req_worst", _fake_req_worst)
        monkeypatch.setattr(S, "_generate_batch",
                            lambda reqs: [("{}", None, "stop", 10)]
                            * len(reqs))
        monkeypatch.setattr(S, "_crop_image_to_lines",
                            lambda b64, ch: b64)
        monkeypatch.setitem(S.V, "max_num_seqs", 2)
        monkeypatch.setitem(S.V, "chunk_lines", 65)
        monkeypatch.setitem(S.V, "batch_wait_s", 0.3)
        monkeypatch.setitem(S.V, "kv_budget", 14000)

    def test_rejected_partner_runs_before_newcomer(self, kv_state):
        """A (8100) + B (7000): отказ; B — в голову. Приходит C (9000):
        цикл 2 обязан взять B (не C) — B+C тоже отклоняется (top-2
        16 000×1,05 > 14 000), B соло; цикл 3 — C. Порядок A→B→C."""
        WORST.update({"PG-A": 8100, "PG-B": 7000, "PG-C": 9000})
        a, b = _mk_job("A"), _mk_job("B")
        S._JOB_Q.put(a)
        S._JOB_Q.put(b)
        S._dispatch_cycle()                          # A соло, B отказ
        c = _mk_job("C")
        S._JOB_Q.put(c)
        S._dispatch_cycle()                          # B соло (не C!)
        assert b["event"].is_set() and not c["event"].is_set()
        S._dispatch_cycle()                          # C соло
        assert c["event"].is_set()

    def test_single_job_waits_window(self, kv_state, monkeypatch):
        """Окно batch_wait_s — страховка барьера пар (K-PAIR-002):
        одинокая работа ждёт окно целиком (партнёр может опоздать)."""
        monkeypatch.setitem(S.V, "batch_wait_s", 0.3)
        WORST.update({"PG-A": 3000})
        S._JOB_Q.put(_mk_job("A"))
        t0 = time.monotonic()
        S._dispatch_cycle()
        assert time.monotonic() - t0 >= 0.3

    def test_head_always_executes_no_livelock(self, kv_state):
        """Голова исполняется всегда (даже при kv=-1 и пустой очереди)
        — лайвлока нет: событие выставлено, прегенерации выданы."""
        import queue as _queue
        S.V["kv_budget"] = -1
        WORST.update({"PG-A": 9991})
        jb = _mk_job("A")
        S._JOB_Q.put(jb)
        S._dispatch_cycle()
        assert jb["event"].is_set()
        assert jb["pregens"] is not None and len(jb["pregens"]) == 1
        assert S._JOB_Q.empty()


# ─────────── K-POST-001 (v6.2.8): посты в потоках вызывающих ─────────────

class TestParallelPost:
    """Интеграция через НАСТОЯЩИЙ /structure: два вызывающих, диспетчер
    батчит первые генерации и будит события; пост — в потоках вызывающих
    (эмуляция инцидента v6.2.6: пост A не должен задерживать B)."""

    @pytest.fixture(autouse=True)
    def _patch(self, monkeypatch):
        import queue as _queue
        monkeypatch.setattr(S, "_JOB_Q", _queue.Queue())
        monkeypatch.setattr(S, "_ensure_dispatcher", lambda: None)
        monkeypatch.setattr(S, "_build_request", _fake_build_request)
        monkeypatch.setattr(S, "_req_worst", _fake_req_worst)
        monkeypatch.setattr(S, "_crop_image_to_lines",
                            lambda b64, ch: b64)
        monkeypatch.setitem(S.V, "max_num_seqs", 2)
        monkeypatch.setitem(S.V, "chunk_lines", 65)
        monkeypatch.setitem(S.V, "batch_wait_s", 0.2)
        monkeypatch.setitem(S.V, "kv_budget", 14000)
        monkeypatch.setitem(S.V, "job_timeout_s", 10)
        monkeypatch.setattr(S.STATE, "ok", True)
        monkeypatch.delenv("VLM_DISABLE", raising=False)

        def _fake_gen(reqs):
            time.sleep(0.10)                    # движковое время батча
            return [("{}", None, "stop", 10)] * len(reqs)

        monkeypatch.setattr(S, "_generate_batch", _fake_gen)
        self.post_times = {"A": 0.5, "B": 0.05}
        self.runs: list[tuple[str, object]] = []

        def _fake_run(body, t0, pg):
            self.runs.append((body.page_id, pg))
            time.sleep(self.post_times[body.page_id])
            return {"ok": True, "records": [], "vlm_notes": [],
                    "meta": {"model": "m",
                             "elapsed_s": round(time.time() - t0, 2),
                             "n_records": 0}}

        monkeypatch.setattr(S, "_run_page", _fake_run)

    def _body(self, pid: str) -> S.StructureIn:
        return S.StructureIn(
            page_id=pid, doc_type="метрика", book="Kazan (1908)",
            mode="htr+vlm", lines=_FakeBody(pid, 3).lines,
            image_b64=_tiny_jpeg_b64())

    def test_partner_not_blocked_by_slow_post(self, kv_state):
        """Инцидент v6.2.6: 27-R ждала 26 с повтора 28-L. Теперь
        готовый результат партнёра отдаётся НЕ дожидаясь чужого поста."""
        WORST.update({"PG-A": 3000, "PG-B": 3000})
        done = {}

        def caller(pid):
            done[pid] = (time.monotonic(), S.structure(self._body(pid)))

        thA = threading.Thread(target=caller, args=("A",))
        thB = threading.Thread(target=caller, args=("B",))
        thA.start()
        thB.start()
        time.sleep(0.2)                     # оба в очереди
        S._dispatch_cycle()                 # батч + будим события
        thB.join(3)
        tB_done = time.monotonic()
        thA.join(5)
        tA_join = time.monotonic()
        assert "B" in done and "A" in done
        assert done["B"][1]["ok"] and done["A"][1]["ok"]
        # B закончила задолго до A (пост A = 0,5 с, пост B = 0,05 с)
        assert done["B"][0] < tA_join - 0.2
        assert tB_done < tA_join - 0.2

    def test_honest_metrics_and_invariant(self, kv_state):
        """wait/gen/cyc присутствуют; cyc_s — движковое время цикла
        (не 0.0!); инвариант v6.2.9: elapsed ≈ wait + cyc + gen."""
        WORST.update({"PG-A": 3000, "PG-B": 3000})
        results = {}

        def caller(pid):
            results[pid] = S.structure(self._body(pid))

        thA = threading.Thread(target=caller, args=("A",))
        thB = threading.Thread(target=caller, args=("B",))
        thA.start()
        thB.start()
        time.sleep(0.2)
        S._dispatch_cycle()
        thA.join(5)
        thB.join(5)

        for pid in ("A", "B"):
            r = results[pid]
            assert r["ok"], (pid, r)
            m = r["meta"]
            assert m["wait_s"] is not None
            assert m["gen_s"] is not None
            assert m["cyc_s"] is not None
            assert m["cyc_s"] >= 0.1        # фейковый батч спал 0,10 с
            resid = abs(m["elapsed_s"] - (m["wait_s"] + m["cyc_s"]
                                          + m["gen_s"]))
            assert resid <= max(5.0, 0.25 * m["elapsed_s"]), \
                (pid, m, resid)

    def test_pregens_delivered_to_callers(self, kv_state):
        """Обе страницы пары получили прегенерации батча (по 1_gen)."""
        WORST.update({"PG-A": 3000, "PG-B": 3000})

        def caller(pid):
            S.structure(self._body(pid))

        thA = threading.Thread(target=caller, args=("A",))
        thB = threading.Thread(target=caller, args=("B",))
        thA.start()
        thB.start()
        time.sleep(0.2)
        S._dispatch_cycle()
        thA.join(5)
        thB.join(5)
        by_pid = dict(self.runs)
        assert by_pid["A"] is not None and len(by_pid["A"]) == 1
        assert by_pid["B"] is not None and len(by_pid["B"]) == 1

    def test_heavy_post_counted_in_gen_s(self, kv_state, monkeypatch):
        """Тяжёлый пост (ретраи/сплиты в вызывающем) целиком в gen_s;
        генерации цикла — отдельно в cyc_s (v6.2.9 развёл фазы:
        приёмка считает gen_eff = cyc_s + gen_s)."""
        monkeypatch.setitem(S.V, "batch_wait_s", 0.1)
        WORST.update({"PG-R1": 3000})
        self.post_times["R1"] = 0.3
        out = {}

        def caller():
            out["R1"] = S.structure(self._body("R1"))

        th = threading.Thread(target=caller)
        th.start()
        time.sleep(0.2)                     # работа в очереди
        S._dispatch_cycle()                 # соло-преген + событие
        th.join(5)
        m = out["R1"]["meta"]
        assert out["R1"]["ok"]
        assert m["gen_s"] >= 0.25, m        # пост 0,3 с — в gen_s
        assert m["cyc_s"] >= 0.1, m         # генерации цикла — в cyc_s
        assert m["elapsed_s"] >= 0.4, m


# ─────────────── K-OBS-002 (v6.2.8): /health admission-блок ──────────────

class TestHealthAdmission:
    def test_health_exposes_kv_and_admission(self, kv_state, monkeypatch):
        monkeypatch.setitem(S.V, "kv_budget", 0)
        monkeypatch.setitem(S.V, "max_num_seqs", 2)
        monkeypatch.setattr(S.STATE, "kv_tokens", 15616)
        monkeypatch.setattr(S.STATE, "kv_source", "log:vllm")
        h = S.health()
        eff = h["effective"]
        assert eff["kv_budget"] == 15616
        assert eff["kv_source"] == "log:vllm"
        assert eff["kv_cfg"] == 0
        a = h["admission"]
        assert set(a) >= {"admit_ok", "admit_reject", "last"}
        assert "dispatch" in h


# ─────────── K-TST-001/002 (v6.2.9): приёмка gen_eff и сплиты ────────────

class TestAcceptanceGenMetric:
    """Логика чеков приёмки на фейковых карточках (без HTTP)."""

    def test_gen_eff_cyc_plus_post(self):
        from fsbooks_kaggle.deploy import acceptance as A
        # v6.2.9: gen_eff = cyc_s (цикл диспетчера) + gen_s (пост)
        assert A._gen_eff({"cyc_s": 40.0, "gen_s": 5.0}) == 45.0

    def test_gen_eff_falsy_zero_fallback(self):
        from fsbooks_kaggle.deploy import acceptance as A
        # cyc=0.0 и gen=0.0 (falsy!) — не «быстро», а нет данных:
        # честный fallback elapsed − wait (баг контрольного прогона
        # v6.2.8: чек случайно падал на elapsed)
        vlm = {"cyc_s": 0.0, "gen_s": 0.0, "elapsed_s": 100.0,
               "wait_s": 10.0}
        assert A._gen_eff(vlm) == 90.0

    def test_gen_eff_old_cards_without_cyc(self):
        from fsbooks_kaggle.deploy import acceptance as A
        # старые карточки (до v6.2.9) без cyc_s: gen_s уже честный
        assert A._gen_eff({"gen_s": 30.0}) == 30.0

    def test_gen_budget_matches_field_run(self):
        from fsbooks_kaggle.deploy import acceptance as A
        # D.gen_budget: 90 с — контрольный прогон v6.2.9 ≈29 с/стр,
        # прогноз T4 35–50 с; full-стиль требовал бы 120+ (снят)
        assert A.DEF_GEN_BUDGET_S == 90.0

    def test_dense_chunking_not_a_split(self):
        """K-TST-002: «…разбит на N части (X строк) — плотная» —
        ШТАТНОЕ чанкование (>65 строк, P2-5), не сплит по лимиту."""
        from fsbooks_kaggle.deploy import acceptance as A
        card = {"data": {"review": {"vlm_notes": [
            "страница разбита на 2 части (38 строк) — плотная",
            "ответ VLM обрезан лимитом токенов: кусок разбит на 2 части",
        ]}}}
        notes = A._split_notes(card)
        assert len(notes) == 1
        assert "обрезан" in notes[0]

    def test_records_bad_refs(self):
        from fsbooks_kaggle.deploy import acceptance as A
        card = {"data": {
            "raw_lines": [{"n": i} for i in range(1, 6)],
            "records": [
                {"source_lines": [1, 2]},      # ок
                {"source_lines": [99]},        # вне диапазона
                {"source_lines": []},          # пусто
                {"source_lines": [0]},         # < 1
                {"source_lines": "1-2"},       # не int
            ]}}
        assert A._records_bad_refs(card) == 4
