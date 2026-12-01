# -*- coding: utf-8 -*-
"""v6.3.3 (FIX-A): антицикловые рычаги структурировщика.

Инцидент 2026-11-20 (Ефановка 1871, страницы 7-R/7-L: 753/921 с):
  • 7-R — всего 18 строк HTR — сгенерировала 2048 токенов: repetition
    loop декодера при temperature=0, а не плотность страницы;
  • каждый расширенный повтор того же промпта давал тот же цикл
    (~233 с впустую), 7-L набрал 4 таких повтора;
  • гейтвей (timeout_vlm_s=900) отдал фолбэк «недоступен» (0 записей),
    а VLM продолжал жечь GPU ещё ~20 минут.

Здесь фиксируем: детектор цикла, бюджет расширенных повторов,
антицикловую температуру повтора и дедлайн страницы с salvage.
"""
from __future__ import annotations

import base64
import io
import json
import time

import pytest

from fsbooks_kaggle.services import structurer as S


def _lines(n):
    return [{"n": i, "bbox": [0, i, 10, i + 1], "text": f"строка {i}",
             "conf": 0.9} for i in range(1, n + 1)]


def _img_b64(w=200, h=300) -> str:
    """Настоящая картинка: _crop_image_to_lines декодирует b64."""
    from PIL import Image
    buf = io.BytesIO()
    Image.new("RGB", (w, h), (250, 250, 250)).save(
        buf, "JPEG", quality=85)
    return base64.b64encode(buf.getvalue()).decode()


# ───────────────────────── A1: детектор цикла ──────────────────────────

def _looped_text(times=40):
    """Цикл: одна и та же запись повторяется до лимита токенов."""
    rec = ('{"n": 1, "f": "Иванов", "i": "Петр", "o": "Сидоров", '
           '"source_lines": [1, 2, 3]},')
    return '{"records": [' + rec * times + '{"n": 1, "f": "Ив'


def _normal_text(n=25):
    return '{"records": [' + ", ".join(
        f'{{"n": {i}, "f": "Фамилия{i}", "i": "Имя", "source_lines": [{i}]}}'
        for i in range(1, n + 1)) + ']}'


class TestLoopDetector:
    def test_repeated_lines_detected(self):
        assert S._looks_looped(_looped_text()) is True

    def test_normal_refs_json_not_loop(self):
        assert S._looks_looped(_normal_text()) is False

    def test_short_text_never_loop(self):
        assert S._looks_looped('{"records": []}') is False
        assert S._looks_looped("") is False

    def test_minified_loop_by_compression(self):
        """Цикл одной строкой (без \\n): ловится zlib-долей."""
        one_line = '{"n":1,"f":"Иванов","i":"Петр"},' * 90
        assert "\n" not in one_line
        assert S._looks_looped(one_line) is True


# ───────────────────── A2/A3: бюджет и температура ─────────────────────

class _VEnv:
    """Свой V/STATE (как test_v630_retpolicy): изоляция от других тестов."""

    def __init__(self, monkeypatch, out_style="refs", max_tokens=2048):
        self.saved_v = getattr(S, "V", {})
        self.saved_state = getattr(S, "STATE", None)
        v = {"max_num_seqs": 2, "batch_wait_s": 0.4, "chunk_lines": 65,
             "max_tokens": max_tokens, "out_style": out_style,
             "temperature": 0.0, "loop_temperature": 0.2,
             "extended_retry_per_page": 1, "page_deadline_s": 780}
        S.V = v
        S.STATE = S._State()
        S.STATE.max_len = 8192
        S.STATE.ok = True
        S.STATE.ready = True

    def __enter__(self):
        return self

    def __exit__(self, *a):
        S.V = self.saved_v
        S.STATE = self.saved_state
        S._PG_TLS.deadline = None
        S._PG_TLS.extended_used = 0


@pytest.fixture()
def tel_tmp(tmp_path, monkeypatch):
    monkeypatch.setenv("TELEMETRY_DIR", str(tmp_path))
    from fsbooks_kaggle.services import telemetry
    telemetry.reset_for_tests()
    yield tmp_path
    telemetry.reset_for_tests()


def _tel_events(tel_tmp):
    p = tel_tmp / "vlm_telemetry.jsonl"
    if not p.exists():
        return []
    return [json.loads(x) for x in
            p.read_text(encoding="utf-8").strip().splitlines() if x]


def _pregen(text, finish="length", plen=2800):
    return ([{"role": "user", "content": [
        {"type": "image_url", "image_url": {"url": "data:image/jpeg;base64,x"}},
        {"type": "text", "text": "промпт"}]}], {"schema": 1},
        text, "structured_outputs", finish, plen)


class TestLoopRetryPolicy:
    """Цикл → расширенный повтор с антицикловой температурой и только
    ОДИН раз на кусок (инцидент 7-L: 4 повтора по 190–235 с)."""

    def test_looped_retry_uses_loop_temperature(self, monkeypatch, tel_tmp):
        calls: list[dict] = []

        def fake_generate(messages, schema, max_tokens=None,
                          temperature=None):
            calls.append({"max_tokens": max_tokens,
                          "temperature": temperature})
            # антицикловый повтор СРАБОТАЛ: чистый короткий ответ
            return (_normal_text(3), "structured_outputs", "stop", 2800)

        monkeypatch.setattr(S, "_generate", fake_generate)
        with _VEnv(monkeypatch):
            S._PG_TLS.extended_used = 0
            S._PG_TLS.deadline = None
            data, _kind, note = S._generate_records(
                "метрика", {}, _lines(18), "b64",
                pregen=_pregen(_looped_text()))
        assert data and len(data["records"]) == 3
        assert calls and calls[0]["temperature"] == 0.2, calls
        assert calls[0]["max_tokens"] == 3072, calls
        assert "антицикловый" in note, note
        evs = _tel_events(tel_tmp)
        assert any(e["event"] == "loop_detected" for e in evs), evs
        ext = [e for e in evs if e["event"] == "retry_extended"]
        assert ext and ext[0]["looped"] is True, evs

    def test_retry_budget_one_per_chunk(self, monkeypatch, tel_tmp):
        """Второй вызов на том же куске (например, половина сплита)
        расширенного повтора НЕ получает. Цикленный salvage при этом —
        мусор: маленький кусок честно падает BadJSON (не 40 дублей
        записей в карточку)."""
        calls: list = []

        def fake_generate(messages, schema, max_tokens=None,
                          temperature=None):
            calls.append(max_tokens)
            return (_normal_text(2), "structured_outputs", "stop", 2800)

        monkeypatch.setattr(S, "_generate", fake_generate)
        with _VEnv(monkeypatch):
            S._PG_TLS.extended_used = 1          # уже истратили (7-L!)
            S._PG_TLS.deadline = None
            # прямой вызов: _OutputOverflow с salvage=None (цикленный
            # salvage — мусор); _records_for_lines превратит его в
            # BadJSON на маленьком куске / сплит на большом
            with pytest.raises(S._OutputOverflow) as ei:
                S._generate_records(
                    "метрика", {}, _lines(12), "b64",
                    pregen=_pregen(_looped_text()))
        assert ei.value.salvage is None, "цикленный salvage не спасаем"
        # ни одного вызова с 3072 — расширенного повтора не было
        assert 3072 not in calls, calls
        evs = _tel_events(tel_tmp)
        skipped = [e for e in evs if e["event"] == "retry_skipped"
                   and e.get("reason") == "budget"]
        assert skipped and skipped[0]["used"] == 1, evs

    def test_records_for_lines_resets_budget(self, monkeypatch):
        """Верхний вызов куска начинает с чистого бюджета (счётчик не
        протекает между чанками/страницами)."""
        calls: list = []

        def fake_generate(messages, schema, max_tokens=None,
                          temperature=None):
            calls.append(max_tokens)
            return (_normal_text(2), "structured_outputs", "stop", 2800)

        monkeypatch.setattr(S, "_generate", fake_generate)
        with _VEnv(monkeypatch):
            S._PG_TLS.extended_used = 5          # мусор от прошлого
            S._PG_TLS.deadline = None
            S._records_for_lines("метрика", {}, _lines(18), "b64",
                                 pregen=_pregen(_looped_text()))
        assert 3072 in calls, calls


# ───────────────────── A4: дедлайн страницы ────────────────────────────

class TestPageDeadline:
    def test_deadline_stops_retry_with_salvage(self, monkeypatch, tel_tmp):
        """Дедлайн истёк ДО повтора — каскад останавливается, salvage
        (что успело распарситься) возвращается наверх исключением."""
        monkeypatch.setattr(
            S, "_generate",
            lambda *a, **kw: (_normal_text(1), "sp", "stop", 2800))
        with _VEnv(monkeypatch):
            S._PG_TLS.deadline = time.monotonic() - 1   # уже истёк
            with pytest.raises(S._PageDeadline) as ei:
                S._generate_records(
                    "метрика", {}, _lines(18), "b64",
                    pregen=_pregen(_looped_text(),
                                   plen=8192 - 64 - 300))
        assert ei.value.salvage is not None
        evs = _tel_events(tel_tmp)
        hit = [e for e in evs if e["event"] == "page_deadline_hit"]
        assert hit and hit[0]["stage"] == "retry", evs

    def test_deadline_none_when_disabled(self, monkeypatch):
        with _VEnv(monkeypatch):
            S._PG_TLS.deadline = None
            assert S._page_deadline_left() is None

    def test_structure_locked_returns_salvage_on_deadline(
            self, monkeypatch):
        """_structure_locked: дедлайн в сплите → частичный ok с записями
        из завершившихся кусков (лучше, чем фолбэк «недоступен»)."""
        state = {"calls": 0}

        def fake_rfl(doc_type, profile, lines, image_b64,
                     depth=0, pregen=None):
            state["calls"] += 1
            if state["calls"] == 1:
                # первый чанк успел — записи есть
                return {"records": [{"n": 1, "f": "Иванов",
                                     "source_lines": [1]}]}, None, ""
            # второй чанк — дедлайн с salvage
            raise S._PageDeadline(
                "бюджет исчерпан",
                salvage={"records": [
                    {"n": 1, "f": "Петров", "source_lines": [50]}]})

        monkeypatch.setattr(S, "_records_for_lines", fake_rfl)
        monkeypatch.setattr(S, "hydrate_refs", lambda data, mx: data)
        monkeypatch.setattr(S, "validate_records",
                            lambda data, mx, book_year=None: (data.get(
                                "records") if isinstance(data, dict) else [], []))
        body = S.StructureIn(image_b64=_img_b64(), doc_type="метрика",
                             lines=_lines(90), page_id="7-L", book="B")
        with _VEnv(monkeypatch):
            S._PG_TLS.deadline = time.monotonic() + 30
            res = S._structure_locked(body, time.time())
        assert res["ok"] is True, res
        assert len(res["records"]) == 2, res
        assert any("бюджет" in n for n in res["vlm_notes"]), res

    def test_deadline_zero_disables(self, monkeypatch):
        with _VEnv(monkeypatch):
            S.V["page_deadline_s"] = 0
            # _run_page выключает дедлайн при 0
            S._PG_TLS.deadline = None
            assert S._page_deadline_left() is None
