# -*- coding: utf-8 -*-
"""reader_surya (v4): контракт /read, кросс-чтение, чистые функции.

Тяжёлые зависимости (torch, surya, transformers) НЕ нужны: движки
подменяются фейками, реальные импорты — ленивые (как в services/reader.py).
"""
from __future__ import annotations

import base64
import io
import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from PIL import Image

from fsbooks_kaggle.services import reader_surya as rs


# ─────────────────────────── helpers ─────────────────────────────────────

def _b64_image(w: int = 640, h: int = 300, bands: int = 3) -> str:
    img = Image.new("RGB", (w, h), (252, 250, 246))
    from PIL import ImageDraw
    d = ImageDraw.Draw(img)
    for k in range(bands):
        y0 = 40 + k * 100
        for x in range(30, w - 30, 14):
            d.rectangle([x, y0, x + 8, y0 + 26], fill=(20, 20, 20))
    buf = io.BytesIO()
    img.save(buf, "PNG")
    return base64.b64encode(buf.getvalue()).decode()


class _FakeEngine:
    """SuryaEngine без surya: дет-порядок, bbox, conf None (как 0.13.1)."""

    def __init__(self, lines=None, version="0.13.1"):
        self.version = version
        self.lines = lines if lines is not None else [
            {"text": "деревня Выползово", "bbox": [20, 10, 600, 60],
             "conf": None},
            {"text": "Иванъ Петровъ 45", "bbox": [20, 70, 600, 120],
             "conf": None},
            {"text": "бессмыслица", "bbox": [20, 130, 600, 180],
             "conf": None},
        ]

    def read_page(self, img):
        return [dict(ln) for ln in self.lines]


class _FakeCross:
    """TrOCRCross без transformers: второе чтение по очереди."""

    model_id = "cyrillic-trocr/trocr-handwritten-cyrillic"

    def __init__(self, *args, answers=None, **kwargs):
        # answers: список (text_trocr, conf) по порядку строк
        self.answers = answers or []
        self.calls = 0

    def read_crops(self, crops, batch=16):
        self.calls += len(crops)
        out = list(self.answers[:len(crops)])
        out += [("", None)] * (len(crops) - len(out))
        return out


@pytest.fixture()
def clean_state(monkeypatch):
    """Сброс модульного состояния до/после каждого теста."""
    monkeypatch.setattr(rs, "ENGINE", None)
    monkeypatch.setattr(rs, "CROSS", None)
    monkeypatch.setattr(rs, "CFG", {})
    st = rs._State()
    monkeypatch.setattr(rs, "STATE", st)
    yield monkeypatch


# ─────────────────── чистые функции (без движков) ────────────────────────

@pytest.mark.char
class TestPolyToBbox:
    def test_points_list(self):
        assert rs._poly_to_bbox([[0, 0], [10, 0], [10, 5], [0, 5]]) == \
            [0.0, 0.0, 10.0, 5.0]

    def test_flat_list(self):
        assert rs._poly_to_bbox([1, 2, 3, 4, 5, 6, 7, 8]) == [1.0, 2.0, 7.0, 8.0]

    def test_bbox_passthrough(self):
        assert rs._poly_to_bbox([5, 6, 7, 8]) == [5.0, 6.0, 7.0, 8.0]

    def test_garbage(self):
        assert rs._poly_to_bbox(None) is None
        assert rs._poly_to_bbox([]) is None
        assert rs._poly_to_bbox([1, 2, 3]) is None


@pytest.mark.char
class TestLineConf:
    def test_confidence_attr(self):
        class L:
            confidence = 0.87
        assert rs._line_conf(L()) == 0.87

    def test_score_attr(self):
        class L:
            score = 0.5
        assert rs._line_conf(L()) == 0.5

    def test_missing(self):
        class L:
            pass
        assert rs._line_conf(L()) is None

    def test_out_of_range_ignored(self):
        class L:
            confidence = 7.0
        assert rs._line_conf(L()) is None


@pytest.mark.char
class TestSuryaRecLines:
    def test_text_lines(self):
        class TL:
            def __init__(self, t, p):
                self.text, self.polygon = t, p
        class Page:
            text_lines = [TL("первая", [[0, 0], [9, 9]]),
                          TL("  ", [[0, 0], [9, 9]]),
                          TL("вторая", [[1, 1], [5, 5]])]
        out = rs.surya_rec_lines(Page())
        assert [t for t, _ in out] == ["первая", "вторая"]

    def test_empty_page(self):
        assert rs.surya_rec_lines(None) == []

    def test_list_wrapper(self):
        class Page:
            text_lines = []
        assert rs.surya_rec_lines([Page()]) == []


@pytest.mark.char
class TestSuryaCallRec:
    """Диспетчер сигнатур: 0.13.x (langs) — полигоны готовой детекции."""

    def _rec013(self):
        class Rec013:
            def __init__(self):
                self.calls = []

            def __call__(self, imgs, langs=None, polygons=None,
                         sort_lines=None, recognition_batch_size=None,
                         **kw):
                self.calls.append({"langs": langs, "polygons": polygons,
                                   "sort_lines": sort_lines})
                return {"ok": True}
        return Rec013()

    @staticmethod
    def _det_pred(polys):
        """Фейк det_pred: список страниц с bboxes[].polygon."""
        pages = []
        for plist in polys:
            boxes = [type("B", (), {"polygon": list(p)})() for p in plist]
            pages.append(type("Pg", (), {"bboxes": boxes})())
        return pages

    def test_013_langs_with_polygons(self):
        rec = self._rec013()
        det_pred = self._det_pred([[[0, 0, 1, 1], [0, 0, 1, 1]]])
        res = rs.surya_call_rec(rec, ["img"], det_pred, det_predictor=None)
        assert res == {"ok": True}
        call = rec.calls[0]
        assert call["langs"] == [["ru"]]
        assert call["polygons"] == [[[0, 0, 1, 1], [0, 0, 1, 1]]]
        assert call["sort_lines"] is False

    def test_no_det_falls_back_to_plain(self):
        rec = self._rec013()
        rs.surya_call_rec(rec, ["img"], None, det_predictor=None)
        assert rec.calls[0]["polygons"] is None

    def test_014_no_langs_uses_polygons(self):
        class Rec14:
            def __call__(self, imgs, polygons=None,
                         recognition_batch_size=None, **kw):
                self.polygons = polygons
                return {}
        rec = Rec14()
        det_pred = self._det_pred([[[2, 2, 3, 3]]])
        rs.surya_call_rec(rec, ["img"], det_pred, det_predictor=None)
        assert rec.polygons == [[[2, 2, 3, 3]]]


@pytest.mark.char
def test_compat_patches_no_surya_returns_false():
    """surya не установлен (тестовая среда) → ImportError → False, без notes."""
    notes: list[str] = []
    # в тестовой среде surya нет; если вдруг есть — патч идемпотентен
    result = rs.surya_compat_patches(notes)
    assert isinstance(result, bool)
    if result is False:
        assert notes == []


# ────────────────────────── выбор строк для кросса ────────────────────────

@pytest.mark.char
class TestPickCrossTargets:
    LINES = [{"conf": None}, {"conf": 0.9}, {"conf": 0.3}, {"conf": 0.6}]

    def test_off(self):
        assert rs._pick_cross_targets(self.LINES, "off", 0.85, 80) == []

    def test_all_capped(self):
        idx = rs._pick_cross_targets(self.LINES, "all", 0.85, 2)
        assert len(idx) == 2
        # приоритет: наименьший conf; None (0.13.1) — последним
        assert set(idx) == {2, 3}

    def test_low_conf(self):
        idx = rs._pick_cross_targets(self.LINES, "low_conf", 0.85, 80)
        assert set(idx) == {0, 2, 3}  # None, 0.3 и 0.6 < 0.85

    def test_empty(self):
        assert rs._pick_cross_targets([], "all", 0.85, 80) == []

    def test_all_none_conf_keeps_order(self):
        lines = [{"conf": None}, {"conf": None}, {"conf": None}]
        idx = rs._pick_cross_targets(lines, "all", 0.85, 2)
        assert idx == [0, 1]


# ─────────────────────────── do_read (фейки) ─────────────────────────────

@pytest.mark.char
class TestDoRead:
    def test_contract_with_fakes(self, clean_state):
        clean_state.setattr(rs, "ENGINE", _FakeEngine())
        rs.init_env()
        rs.CFG["reader"] = {}
        clean_state.setattr(
            rs, "CROSS", _FakeCross(
                answers=[("деревня Выползово", 0.9),   # совпадает → dis 0
                         ("Сидоръ Козловъ 77", 0.95),  # расходится, TrOCR уверен
                         ("", None)]))                  # пустое второе
        res = rs.do_read(_b64_image(), {})
        assert res["ok"] is True
        assert res["page"]["width"] == 640 and res["page"]["height"] == 300
        assert len(res["lines"]) == 3
        l1, l2, l3 = res["lines"]
        # формат v3-строки — 1:1
        for ln in (l1, l2, l3):
            assert set(ln) >= {"n", "bbox", "bbox_norm", "text", "conf",
                               "text_b", "conf_b", "disagreement",
                               "seg_source", "flag", "flag_reasons"}
            assert ln["seg_source"] == "surya-det"
        assert l1["n"] == 1 and l2["n"] == 2 and l3["n"] == 3
        assert l1["disagreement"] == 0.0 and l1["flag"] is False
        assert l2["disagreement"] > 0.30 and l2["flag"] is True
        assert any("расхождение" in r for r in l2["flag_reasons"])
        # пустое второе чтение → disagreement None (не с чем сравнивать)
        assert l3["disagreement"] is None
        # meta
        m = res["meta"]
        assert m["seg_source"] == "surya-det"
        assert m["n_lines"] == 3
        assert m["cross_mode"] == "all"
        assert "surya-ocr" in m["reader_a"]
        assert m["reader_b"] == "cyrillic-trocr/trocr-handwritten-cyrillic"
        assert m["avg_conf"] is None  # conf у 0.13.1 нет

    def test_cross_off(self, clean_state):
        clean_state.setattr(rs, "ENGINE", _FakeEngine())
        clean_state.setattr(rs, "CROSS", _FakeCross())
        rs.init_env()
        rs.CFG["reader"] = {"cross": {"mode": "off"}}
        res = rs.do_read(_b64_image(), {})
        assert all(ln["text_b"] == "" for ln in res["lines"])
        assert all(ln["disagreement"] is None for ln in res["lines"])
        assert res["meta"]["cross_mode"] == "off"

    def test_no_engine_error(self, clean_state):
        rs.init_env()
        res = rs.do_read(_b64_image(), {})
        assert res["ok"] is False
        assert "не загружен" in res["error"]

    def test_cross_none_still_reads(self, clean_state):
        """TrOCR не поднялся → читаем только Surya, text_b пуст."""
        clean_state.setattr(rs, "ENGINE", _FakeEngine())
        clean_state.setattr(rs, "CROSS", None)
        rs.init_env()
        res = rs.do_read(_b64_image(), {})
        assert res["ok"] is True
        assert res["meta"]["reader_b"] is None
        assert res["meta"]["cross_mode"] == "off"

    def test_min_line_h_filters_garbage(self, clean_state):
        engine = _FakeEngine(lines=[
            {"text": "норм", "bbox": [0, 0, 500, 40], "conf": None},
            {"text": "шум", "bbox": [0, 50, 500, 60], "conf": None},  # h=10
        ])
        clean_state.setattr(rs, "ENGINE", engine)
        rs.init_env()
        res = rs.do_read(_b64_image(), {})
        assert res["meta"]["n_lines"] == 1
        assert res["lines"][0]["text"] == "норм"

    def test_conf_flag_from_params(self, clean_state):
        engine = _FakeEngine(lines=[
            {"text": "строка", "bbox": [0, 0, 500, 40], "conf": 0.30},
        ])
        clean_state.setattr(rs, "ENGINE", engine)
        clean_state.setattr(rs, "CROSS", None)
        rs.init_env()
        res = rs.do_read(_b64_image(), {"conf_min": 0.5})
        ln = res["lines"][0]
        assert ln["flag"] is True
        assert any("уверенность" in r for r in ln["flag_reasons"])
        assert res["meta"]["avg_conf"] == 0.30

    def test_empty_text_flagged(self, clean_state):
        engine = _FakeEngine(lines=[
            {"text": "", "bbox": [0, 0, 500, 40], "conf": None}])
        clean_state.setattr(rs, "ENGINE", engine)
        rs.init_env()
        res = rs.do_read(_b64_image(), {})
        assert res["lines"][0]["flag"] is True
        assert "пустое чтение" in res["lines"][0]["flag_reasons"]

    def test_bbox_norm(self, clean_state):
        clean_state.setattr(rs, "ENGINE", _FakeEngine())
        rs.init_env()
        res = rs.do_read(_b64_image(), {})
        l1 = res["lines"][0]
        assert l1["bbox"] == [20, 10, 600, 60]
        assert l1["bbox_norm"] == [round(20 / 640, 5), round(10 / 300, 5),
                                   round(600 / 640, 5), round(60 / 300, 5)]

    def test_lines_sorted_reading_order(self, clean_state):
        engine = _FakeEngine(lines=[
            {"text": "нижняя", "bbox": [20, 200, 600, 250], "conf": None},
            {"text": "верхняя", "bbox": [20, 10, 600, 60], "conf": None},
        ])
        clean_state.setattr(rs, "ENGINE", engine)
        rs.init_env()
        res = rs.do_read(_b64_image(), {})
        assert [ln["text"] for ln in res["lines"]] == ["верхняя", "нижняя"]
        assert [ln["n"] for ln in res["lines"]] == [1, 2]


# ─────────────────────────── FastAPI контракт ────────────────────────────

@pytest.mark.char
class TestApi:
    def test_health_not_ready(self, clean_state):
        client = TestClient(rs.app)  # без startup-хука (не with)
        js = client.get("/health").json()
        assert js["ok"] is False
        assert js["ready"] is False
        assert js["engine"] == "surya-ocr 0.13.1 (langs=ru)"

    def test_read_not_ready(self, clean_state):
        client = TestClient(rs.app)
        js = client.post("/read", json={"image_b64": "x"}).json()
        assert js["ok"] is False
        assert "загружается" in js["error"]

    def test_read_ok_with_fakes(self, clean_state):
        clean_state.setattr(rs, "STATE", rs._State())
        rs.STATE.ready = True
        clean_state.setattr(rs, "ENGINE", _FakeEngine())
        clean_state.setattr(rs, "CROSS", None)
        client = TestClient(rs.app)
        js = client.post("/read",
                         json={"image_b64": _b64_image()}).json()
        assert js["ok"] is True
        assert js["meta"]["seg_source"] == "surya-det"


# ───────────────────────── load_models crash-proof ───────────────────────

@pytest.mark.char
class TestLoadModels:
    def test_crash_sets_error(self, clean_state, monkeypatch):
        def boom(*a, **kw):
            raise RuntimeError("нет сети до HF")
        monkeypatch.setattr(rs, "SuryaEngine", boom)
        rs.load_models()
        assert rs.STATE.ready is True      # K-BUG-4: не вечное «грузится»
        assert "RuntimeError" in rs.STATE.error
        assert "нет сети" in rs.STATE.error

    def test_cross_fail_degrades(self, clean_state, monkeypatch):
        clean_state.setattr(rs, "SuryaEngine", lambda device: _FakeEngine())
        monkeypatch.setattr(rs, "TrOCRCross",
                            lambda mid, device: (_ for _ in ()).throw(
                                ImportError("нет transformers")))
        rs.init_env()
        rs.load_models()
        assert rs.STATE.ready is True
        assert rs.STATE.error == ""
        assert rs.STATE.cross_model == ""
        assert rs.CROSS is None

    def test_ok_sets_state(self, clean_state, monkeypatch):
        clean_state.setattr(rs, "SuryaEngine",
                            lambda device: _FakeEngine(version="0.13.1"))
        clean_state.setattr(rs, "TrOCRCross", _FakeCross)
        rs.init_env()
        rs.load_models()
        assert rs.STATE.ready is True
        assert "surya-ocr 0.13.1" in rs.STATE.engine
        assert rs.STATE.cross_model.startswith("cyrillic-trocr/")


# ────────────────────────────── smoke ────────────────────────────────────

@pytest.mark.char
def test_smoke_writes_json(clean_state, monkeypatch, tmp_path):
    monkeypatch.setenv("SMOKE_OUT", str(tmp_path))
    monkeypatch.setattr(rs, "SuryaEngine",
                        lambda device: _FakeEngine())
    monkeypatch.setattr(rs, "TrOCRCross", _FakeCross)
    rs.smoke()
    p = tmp_path / "smoke_reader.json"
    assert p.exists()
    js = json.loads(p.read_text(encoding="utf-8"))
    assert js["ok"] is True
    assert js["engine"].startswith("surya-ocr")
    assert "n_lines" in js and "vram_gb" in js


@pytest.mark.char
def test_smoke_strict_gate_zero_lines(clean_state, monkeypatch, tmp_path):
    """4.0.1: n_lines=0 → честный ok=false (раньше полосы прямоугольников
    давали ok=true при пустом чтении — слепой гейт)."""
    monkeypatch.setenv("SMOKE_OUT", str(tmp_path))
    monkeypatch.setattr(rs, "SuryaEngine",
                        lambda device: _FakeEngine(lines=[]))
    monkeypatch.setattr(rs, "TrOCRCross", _FakeCross)
    rs.smoke()
    js = json.loads((tmp_path / "smoke_reader.json").read_text("utf-8"))
    assert js["ok"] is False
    assert js["n_lines"] == 0
    assert "ни одной строки" in js["error"]


@pytest.mark.char
def test_smoke_font_always_resolves():
    """Цепочка шрифтов разрешается всегда; источник указан."""
    font, src = rs._smoke_font()
    assert font is not None
    assert isinstance(src, str) and src
    # размер достаточный для детекции (строка ≥ min_line_h=25);
    # bitmap-фолбэк Pillow (крошечный) в цепочке — последний, его не меряем
    size = getattr(font, "size", None)
    if size is not None and "bitmap" not in src:
        assert size >= 25


@pytest.mark.char
def test_smoke_image_has_real_text(clean_state, monkeypatch, tmp_path):
    """Smoke рисует НАСТОЯЩИЙ текст: на картинке есть тёмные пиксели,
    и он отличается от пустой страницы."""
    monkeypatch.setenv("SMOKE_OUT", str(tmp_path))
    # движок-шпион: сохраняет картинку, которую ему дали
    seen: dict = {}

    class _SpyEngine(_FakeEngine):
        def read_page(self, img):
            seen["img"] = img.copy()
            return [dict(ln) for ln in self.lines]

    monkeypatch.setattr(rs, "SuryaEngine", lambda device: _SpyEngine())
    monkeypatch.setattr(rs, "TrOCRCross", _FakeCross)
    rs.smoke()
    img = seen["img"]
    assert img.size == (900, 400)
    g = img.convert("L")
    assert g.getextrema()[0] < 128, "текст не нарисован (картинка пустая)"


# ─────────────── 5.2.0 (Problem 3): гейт флагов кросс-чтения ────────────────
# Живой прогон 2026-11-10: TrOCR-cyr галлюцинировал литургические тексты
# («И҆ речѐ гдⷭ҇ь къ мѡѷсе́ю» вместо «МИКРОФИЛЬМИРОВАНО…»), расхождение
# было ~1.0 у 90% строк — вся книга улетала в ручную проверку.

@pytest.mark.char
class TestCrossLooksHallucinated:
    def test_liturgy_marks(self):
        # комбинирующие псили/титло/ударения — живой пример из карточки 0001
        assert rs._cross_looks_hallucinated(
            "И҆ речѐ гдⷭ҇ь къ мѡѷсе́ю, гл҃ѧ:") is True

    def test_archaic_letters(self):
        assert rs._cross_looks_hallucinated("мѡѷсе́ю ѧ҆") is True

    def test_single_mark_ratio(self):
        # одиночный ѧ в длинном слове — не галлюцинация (TrOCR путает я/ѧ)
        assert rs._cross_looks_hallucinated("Казанская консисторіѧ") is False

    def test_prereform_ok(self):
        # дореформенная орфография ЛЕГИТИМНА — ѣ/і/ъ НЕ маркеры
        assert rs._cross_looks_hallucinated("Чистопольскаго уѣзда") is False
        assert rs._cross_looks_hallucinated("Іоаннъ Васильевичъ") is False

    def test_garbage_without_marks_not_caught(self):
        # мусор без маркеров ловит только гейт по conf_b
        assert rs._cross_looks_hallucinated("КОНИКОВИВИНО") is False

    def test_empty(self):
        assert rs._cross_looks_hallucinated("") is False


@pytest.mark.char
class TestMeanTokenConf:
    """Чистая математика уверенности TrOCR (без torch)."""

    def test_perfect_confidence(self):
        assert rs.mean_token_conf([5, 6], [0.0, 0.0], 2, 1) == 1.0

    def test_average_logprob(self):
        # exp(mean(-0.1, -0.3)) = exp(-0.2) ≈ 0.8187
        assert rs.mean_token_conf([5, 6], [-0.1, -0.3], None, None) == 0.8187

    def test_eos_pad_excluded(self):
        # eos=9: токен 9 не считается, среднее только по живым токенам
        assert rs.mean_token_conf([5, 9, 9], [-0.2, -5.0, -5.0], 9, None) \
            == rs._clamp01_exp(-0.2)

    def test_eos_as_list(self):
        assert rs.mean_token_conf([5, 7], [-0.2, -5.0], [7, 8], None) \
            == rs._clamp01_exp(-0.2)

    def test_all_special_none(self):
        assert rs.mean_token_conf([9, 9], [-1.0, -1.0], 9, None) is None

    def test_empty_rows(self):
        assert rs.mean_token_conf([], [], 1, 2) is None

    def test_clamp(self):
        assert rs._clamp01_exp(10.0) == 1.0
        assert rs._clamp01_exp(-10.0) == 0.0


@pytest.mark.char
class TestFlagGate:
    """Расхождение флагает только при надёжном втором мнении."""

    def _run(self, clean_state, answers, lines=None):
        clean_state.setattr(rs, "ENGINE",
                            _FakeEngine(lines=lines) if lines else _FakeEngine())
        clean_state.setattr(rs, "CROSS", _FakeCross(answers=answers))
        rs.init_env()
        rs.CFG["reader"] = {}
        return rs.do_read(_b64_image(), {})

    def test_low_conf_disagreement_not_flagged(self, clean_state):
        """Живой кейс: TrOCR не уверен (0.8 < 0.85) → флага нет, но
        text_b/disagreement сохранены для рецензента."""
        res = self._run(clean_state,
                        [("", None), ("Сидоръ Козловъ 77", 0.8), ("", None)])
        ln = res["lines"][1]
        assert ln["disagreement"] > 0.30
        assert ln["flag"] is False
        assert not any("расхождение" in r for r in ln["flag_reasons"])

    def test_none_conf_disagreement_not_flagged(self, clean_state):
        """conf_b=None (scores недоступны) → мнение ненадёжно, флага нет."""
        res = self._run(clean_state,
                        [("", None), ("Сидоръ Козловъ 77", None), ("", None)])
        ln = res["lines"][1]
        assert ln["disagreement"] > 0.30 and ln["flag"] is False

    def test_hallucinated_disagreement_not_flagged(self, clean_state):
        """Живой кейс 0001: литургия вместо заголовка → флага нет."""
        res = self._run(clean_state,
                        [("И҆ речѐ гдⷭ҇ь къ мѡѷсе́ю, гл҃ѧ:", 0.99),
                         ("", None), ("", None)])
        ln = res["lines"][0]
        assert ln["disagreement"] > 0.30
        assert ln["flag"] is False

    def test_confident_sane_disagreement_flagged(self, clean_state):
        """Оба читателя в здравом уме, TrOCR уверен → флаг есть."""
        res = self._run(clean_state,
                        [("", None), ("Сидоръ Козловъ 77", 0.95), ("", None)])
        ln = res["lines"][1]
        assert ln["disagreement"] > 0.30 and ln["flag"] is True
        assert any("расхождение" in r for r in ln["flag_reasons"])

    def test_conf_flag_still_works(self, clean_state):
        """Низкая уверенность Surya флагает и без второго мнения."""
        res = self._run(clean_state,
                        [("", None), ("Сидоръ Козловъ 77", None), ("", None)],
                        lines=[{"text": "строка", "bbox": [0, 0, 500, 40],
                                "conf": 0.30}])
        ln = res["lines"][0]
        assert ln["flag"] is True
        assert any("уверенность" in r for r in ln["flag_reasons"])

    def test_cross_conf_min_from_config(self, clean_state):
        """Порог надёжности берётся из reader.cross.conf_min."""
        clean_state.setattr(rs, "ENGINE", _FakeEngine())
        clean_state.setattr(rs, "CROSS",
                            _FakeCross(answers=[("", None),
                                                ("Сидоръ Козловъ 77", 0.8),
                                                ("", None)]))
        rs.init_env()
        rs.CFG["reader"] = {"cross": {"conf_min": 0.7}}
        res = rs.do_read(_b64_image(), {})
        ln = res["lines"][1]
        assert ln["disagreement"] > 0.30 and ln["flag"] is True