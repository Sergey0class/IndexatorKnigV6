# -*- coding: utf-8 -*-
"""v6.2.6 — тесты фиксов разбора прогона v6.2.5.

Каждый тест привязан к инциденту прогона v6.2.5 (см. README_v6.2.6):

  K-CFG-001  cfg.json с прошлой сессии держал vlm.max_tokens=4096 и
             молча отключал K-OUT-002 → миграция дефолтов в load_cfg;
  K-BAT-4    окно диспетчера 10 с проигрывало разбегу HTR (8–24 с),
             батч собрался 1 раз из 9 → окно 20 + счётчики + лог циклов;
  K-PAIR-001 шлюз спаривает /structure-запросы (барьер pair_wait_s);
  K-OBS-001  wait_s/gen_s: elapsed_s больше не смешивает очередь
             и генерацию (в v6.2.5 до 90 с «времени VLM» была очередью);
  K-VAL-001  notes-простыни (до 500 симв.) → усечение 140 + флаг;
  K-VAL-002  даты «15.22.» без месяца/года (0022-L: все 4 записи);
  K-VAL-003  год вне года книги (0021-R 1897, 0022-R 1915, 0023-R 1846
             при книге 1908);
  K-VAL-004  мега-запись (0023-R: 23 строки, 1 запись, 4 семьи);
  K-OUT-004  refs-контракт: гидрация «14-20» → source_lines, ref →
             строка человека (с v6.2.9 refs — ДФОЛТ, K-OUT-005).
"""
from __future__ import annotations

import base64
import io
import json
import threading
import time

import pytest

from fsbooks_kaggle.services import structurer as S
from fsbooks_kaggle.services import structurer_logic as SL
from fsbooks_kaggle.gateway import assemble
from fsbooks_kaggle.gateway import app as gw


# ─────────────────────── K-CFG-001: миграция cfg.json ─────────────────────

class TestConfigMigration:
    def _load(self, tmp_path, file_data):
        from fsbooks_kaggle import config as C
        p = tmp_path / "cfg.json"
        p.write_text(json.dumps(file_data), encoding="utf-8")
        orig = C.cfg_path
        C.cfg_path = lambda: p
        try:
            return C.load_cfg()
        finally:
            C.cfg_path = orig

    def test_old_default_4096_migrated_cascade(self, tmp_path):
        """Прогон v6.2.5: cfg.json от v6.2.4 держал 4096 — K-OUT-002
        был неактивен. v6.2.9: миграция каскадом 4096→6144→2048
        (K-OUT-005, refs-норматив) и окно 20→12 (K-PAIR-002)."""
        from fsbooks_kaggle.config import CONFIG_VERSION
        cfg = self._load(tmp_path, {"vlm": {"max_tokens": 4096,
                                            "gpu_memory_utilization": 0.90}})
        assert cfg["vlm"]["max_tokens"] == 2048
        assert cfg["vlm"]["gpu_memory_utilization"] == 0.92
        assert cfg["vlm"]["batch_wait_s"] == 12
        assert cfg["config_version"] == CONFIG_VERSION

    def test_user_custom_value_preserved(self, tmp_path):
        """Значение, не совпадающее со старым дефолтом, не трогаем
        (v6.2.9: 2048 — новый дефолт, миграция его не меняет)."""
        cfg = self._load(tmp_path, {"vlm": {"max_tokens": 2048}})
        assert cfg["vlm"]["max_tokens"] == 2048

    def test_migration_idempotent(self, tmp_path):
        from fsbooks_kaggle import config as C
        cfg = self._load(tmp_path, {"vlm": {"max_tokens": 4096}})
        assert C._apply_migrations(cfg) == []   # повторно не сработает

    def test_fresh_file_gets_new_defaults(self, tmp_path):
        """v6.2.9: refs-дефолты — 2048/12, барьер пар 30 (K-PAIR-002)."""
        cfg = self._load(tmp_path, {})
        assert cfg["vlm"]["max_tokens"] == 2048
        assert cfg["vlm"]["batch_wait_s"] == 12
        assert cfg["pipeline"]["pair_wait_s"] == 30


# ────────── K-BAT-4/K-OBS-001/K-POST-001: диспетчер (v2 → v3) ─────────────

def _tiny_jpeg_b64() -> str:
    from PIL import Image
    img = Image.new("RGB", (48, 48), (220, 220, 210))
    buf = io.BytesIO()
    img.save(buf, "JPEG", quality=85)
    return base64.b64encode(buf.getvalue()).decode()


class _FakeBody:
    def __init__(self, pid: str, book: str = "Kazan. Birth Records 1908 (1908)"):
        self.page_id = pid
        self.doc_type = "метрика"
        self.profile = {}
        self.lines = [{"n": 1, "text": "строка", "bbox_norm": [0, 0, 1, 0.05]}]
        self.image_b64 = _tiny_jpeg_b64()
        self.book = book
        self.mode = "htr+vlm"


def _mk_job(pid: str):
    return {"body": _FakeBody(pid), "t0": time.time(),
            "t_mono": time.monotonic(),
            "event": threading.Event(), "result": None,
            "wait_s": None, "gen_s": None}


class TestDispatcherV3:
    @pytest.fixture(autouse=True)
    def _patch(self, monkeypatch):
        import queue as _queue
        self.seen = []
        # СВОЯ очередь: тесты structurer-сервиса запускают НАСТОЯЩИЙ поток
        # диспетчера, который живёт вечно и выхватывает работы из общей
        # очереди. Свежая очередь + то, что старый поток уже заблокирован
        # в .get() на СТАРОМ объекте, дают полную изоляцию этого теста.
        monkeypatch.setattr(S, "_JOB_Q", _queue.Queue())
        monkeypatch.setattr(S, "_generate_batch",
                            lambda reqs: (self.seen.append(("batch", len(reqs)))
                                          or [("{}", None, "stop", 10)] * len(reqs)))
        monkeypatch.setattr(S, "_run_page", self._fake_run_page)
        monkeypatch.setitem(S.V, "max_num_seqs", 2)
        monkeypatch.setitem(S.V, "chunk_lines", 65)
        for k in ("cycles", "batched", "solo", "pages",
                  "admit_ok", "admit_reject"):
            S._DISPATCH_STATS[k] = 0
        S._DISPATCH_STATS["sum_wait_s"] = 0.0
        S._DISPATCH_STATS["sum_gen_s"] = 0.0
        S._DISPATCH_STATS["last_admit"] = ""

    def _fake_run_page(self, body, t0, pg):
        self.seen.append(("run", body.page_id, bool(pg)))
        time.sleep(0.15)
        return {"ok": True, "records": [], "vlm_notes": [], "meta": {}}

    def _post_as_caller(self, jb):
        """Эмуляция потока вызывающего (v6.2.8 K-POST-001): диспетчер
        раздал прегенерации и разбудил событием — пост идёт ЗДЕСЬ,
        как в structure(): _run_page + учёт gen_s в статистике."""
        t_job0 = time.monotonic()
        try:
            return S._run_page(jb["body"], jb["t0"], jb["pregens"])
        finally:
            jb["gen_s"] = round(time.monotonic() - t_job0, 1)
            with S._STATS_LOCK:
                S._DISPATCH_STATS["sum_gen_s"] = round(
                    S._DISPATCH_STATS["sum_gen_s"] + jb["gen_s"], 1)

    def test_pair_within_window_batches(self, monkeypatch):
        """Вторая работа в пределах окна → ОДИН вызов движка на двоих,
        обе получают прегенерации (в v6.2.5 окно 10 с проигрывало
        разбегу HTR 8–24 с — 1 батч на 9 пар). v6.2.8 (K-POST-001):
        диспетчер только будит вызывающих — посты обеих страниц идут
        в их потоках параллельно."""
        monkeypatch.setitem(S.V, "batch_wait_s", 20)
        j1, j2 = _mk_job("22-L"), _mk_job("21-R")
        S._JOB_Q.put(j1)
        time.sleep(0.3)
        S._JOB_Q.put(j2)
        S._dispatch_cycle()
        assert ("batch", 2) in self.seen
        assert j1["event"].is_set() and j2["event"].is_set()
        assert j1["pregens"] and j2["pregens"]    # прегенерации выданы
        assert S._DISPATCH_STATS["batched"] == 1
        assert S._DISPATCH_STATS["solo"] == 0
        self._post_as_caller(j1)                  # посты — у вызывающих
        self._post_as_caller(j2)
        assert ("run", "22-L", True) in self.seen
        assert ("run", "21-R", True) in self.seen

    def test_solo_when_no_partner(self, monkeypatch):
        monkeypatch.setitem(S.V, "batch_wait_s", 0.2)
        j = _mk_job("23-L")
        S._JOB_Q.put(j)
        S._dispatch_cycle()
        assert S._DISPATCH_STATS["solo"] == 1
        assert j["wait_s"] >= 0.2          # окно честно учтено как ожидание
        self._post_as_caller(j)
        # v3: соло тоже получает прегенерацию (первые генерации группы)
        assert ("run", "23-L", True) in self.seen
        assert j["gen_s"] >= 0.1

    def test_wait_and_gen_sum_to_stats(self, monkeypatch):
        monkeypatch.setitem(S.V, "batch_wait_s", 0.2)
        j = _mk_job("24-R")
        S._JOB_Q.put(j)
        S._dispatch_cycle()
        assert S._DISPATCH_STATS["pages"] == 1
        assert S._DISPATCH_STATS["sum_wait_s"] >= 0.2
        self._post_as_caller(j)
        assert S._DISPATCH_STATS["sum_gen_s"] >= 0.1

    def test_health_reports_effective_config(self):
        """K-OBS-001: /health показывает РЕАЛЬЛЬНЫЕ max_tokens/окно —
        подмена cfg.json ловится до прогона (приёмкой)."""
        S.V.update({"max_tokens": 6144, "max_num_seqs": 2,
                    "batch_wait_s": 20, "out_style": "full"})
        S.STATE.max_len = 8192
        h = S.health()
        assert h["effective"]["max_tokens"] == 6144
        assert h["effective"]["batch_wait_s"] == 20
        assert "dispatch" in h


# ───────────────────── K-PAIR-001: барьер шлюза ───────────────────────────

class TestPairGate:
    def test_two_pages_released_together(self, monkeypatch):
        gw.PIPE.update({"pair_wait_s": 5})
        gw._PAIR_GATE.update({"count": 0, "paired": 0, "timed_out": 0})
        t0 = time.monotonic()
        outs = []

        def worker(pid):
            gw._pair_gate(pid)
            outs.append((pid, time.monotonic()))

        th1 = threading.Thread(target=worker, args=("A",))
        th1.start()
        time.sleep(0.2)
        th2 = threading.Thread(target=worker, args=("B",))
        th2.start()
        th1.join(5)
        th2.join(5)
        assert gw._PAIR_GATE["paired"] == 1
        assert gw._PAIR_GATE["timed_out"] == 0
        # оба вышли из барьера почти одновременно (B пришёл на 0.2 с позже A)
        assert abs(outs[0][1] - outs[1][1]) < 0.5

    def test_solo_timeout(self, monkeypatch):
        gw.PIPE.update({"pair_wait_s": 0.3})
        gw._PAIR_GATE.update({"count": 0, "paired": 0, "timed_out": 0})
        t0 = time.monotonic()
        gw._pair_gate("одинокая")
        assert time.monotonic() - t0 >= 0.3
        assert gw._PAIR_GATE["timed_out"] == 1
        assert gw._PAIR_GATE["paired"] == 0

    def test_disabled_by_zero(self, monkeypatch):
        gw.PIPE.update({"pair_wait_s": 0})
        t0 = time.monotonic()
        gw._pair_gate("X")
        assert time.monotonic() - t0 < 0.2


# ─────────────── K-VAL-001..004: валидаторы (флаги, не правки) ────────────

def _rec(**kw):
    base = {"n": 1, "event_type": "рождение", "date": "5 января",
            "source_lines": [1, 2, 3], "persons": [
                {"f": "Иванъ", "i": "", "o": "", "age": None,
                 "age_prev": None, "relation": "", "role": "отец",
                 "notes": "", "source_lines": [2]}]}
    base.update(kw)
    return base


class TestValidators:
    def test_notes_wall_truncated(self):
        """0022-L: notes-рассуждение на 500+ симв → усечение + флаг."""
        wall = ("Имя и отчество в строке 17, фамилия в строке 20, но "
                "по скану видно и вероятно это ошибка распознавания " * 4)
        data = {"records": [_rec(
            persons=[{"f": "А", "i": "", "o": "", "age": None,
                      "age_prev": None, "relation": "", "role": "отец",
                      "notes": wall, "source_lines": [2]}])]}
        recs, notes = SL.validate_records(data, 10)
        assert len(recs[0]["persons"][0]["notes"]) <= 140
        assert any("усечены" in n for n in notes)

    def test_date_without_month_or_year_flagged(self):
        """0022-L: все 4 даты «15.22.» — флаг «без месяца/года»."""
        recs, notes = SL.validate_records(
            {"records": [_rec(date="15.22.")]}, 10)
        assert any("без месяца/года" in n for n in notes)

    def test_date_with_year_outside_book_flagged(self):
        """0021-R/0022-R/0023-R: 1897/1915/1846 при книге 1908."""
        for bad in ("1897", "1915", "1846"):
            recs, notes = SL.validate_records(
                {"records": [_rec(date=bad)]}, 10, book_year=1908)
            assert any("расходится с годом книги" in n for n in notes), bad

    def test_book_year_extracted_from_title(self):
        assert S._book_year("Kazan. Birth Records 1908 (1908)") == 1908
        assert S._book_year("Ревизия 1816") == 1816
        assert S._book_year("без года") is None

    def test_mega_record_flagged(self):
        """0023-R: 23 строки и 4 семьи в ОДНОЙ записи → флаг склейки."""
        persons = [{"f": f"П{i}", "i": "", "o": "", "age": None,
                    "age_prev": None, "relation": "", "role": "отец",
                    "notes": "", "source_lines": [i]}
                   for i in range(1, 6)]
        data = {"records": [_rec(source_lines=list(range(1, 24)),
                                 persons=persons)]}
        recs, notes = SL.validate_records(data, 30)
        assert any("склейку" in n for n in notes)

    def test_normal_record_not_flagged(self):
        recs, notes = SL.validate_records(
            {"records": [_rec()]}, 10, book_year=1908)
        assert not any(("без месяца" in n or "расходится" in n
                        or "склейку" in n or "усечены" in n) for n in notes)


# ───────────────── K-OUT-004: refs-контракт и гидрация ────────────────────

class TestRefsStyle:
    def test_hydrate_lines_range(self):
        h = SL.hydrate_refs({"records": [
            {"n": 1, "type": "рождение", "date": "5 января",
             "settlement": "Казань", "lines": "3-7",
             "persons": [{"role": "отец", "f": "Иванъ", "i": "", "o": "",
                          "ref": 4}]}]}, 40)
        r = h["records"][0]
        assert r["source_lines"] == [3, 4, 5, 6, 7]
        assert r["event_type"] == "рождение"
        assert r["persons"][0]["source_lines"] == [4]

    def test_hydrate_lines_csv(self):
        h = SL.hydrate_refs({"records": [
            {"lines": "14,15,20", "persons": []}]}, 40)
        assert h["records"][0]["source_lines"] == [14, 15, 20]

    def test_hydrate_drops_out_of_range(self):
        h = SL.hydrate_refs({"records": [{"lines": "38-44",
                                          "persons": []}]}, 40)
        assert h["records"][0]["source_lines"] == [38, 39, 40]

    def test_refs_prompt_compact_and_schema(self):
        prompt, schema = SL.build_refs_prompt(
            "метрика", {"unit": "запись о событии", "fields": ["date"]},
            [{"n": 1, "text": "строка", "bbox_norm": [0, 0, 1, 0.05]}])
        assert "records" in prompt
        assert "notes НЕ писать" in prompt
        assert schema == SL.REFS_ANSWER_SCHEMA

    def test_full_prompt_now_demands_short_notes(self):
        """Правило «≤ 12 слов» обязано быть и в полном промпте."""
        prompt, _ = SL.build_prompt(
            "метрика", {"unit": "запись", "fields": ["date"]},
            [{"n": 1, "text": "строка", "bbox_norm": [0, 0, 1, 0.05]}])
        assert "НЕ ДЛИННЕЕ 12 СЛОВ" in prompt
        assert "НЕ все строки записи" in prompt

    def test_max_line_n_uses_original_numbering(self):
        """Чанк 33..64: потолок ссылок — 64 (сквозная нумерация), не 32."""
        chunk = [{"n": 33 + i, "text": "x"} for i in range(32)]
        assert S._max_line_n(chunk) == 64


# ─────────────────── K-OBS-001: assemble passthrough ──────────────────────

class TestAssemblePassthrough:
    def test_vlm_meta_carries_wait_and_gen(self):
        draft = {"lines": [{"n": 1, "text": "x", "flag": False}],
                 "meta": {"n_lines": 1, "elapsed_s": 5.0,
                          "avg_conf": 0.9, "avg_disagreement": 0.1,
                          "reader_a": "k", "seg_source": "surya"}}
        struct = {"ok": True, "records": [], "vlm_notes": [],
                  "meta": {"model": "m", "elapsed_s": 100.0,
                           "wait_s": 90.0, "gen_s": 10.0}}
        card = assemble.assemble({"page_id": "p", "book": "b",
                                  "doc_type": "метрика", "profile": {}},
                                 draft, struct, "htr+vlm", 0.0)
        vlm = card["data"]["meta"]["vlm"]
        assert vlm["elapsed_s"] == 100.0
        assert vlm["wait_s"] == 90.0
        assert vlm["gen_s"] == 10.0
