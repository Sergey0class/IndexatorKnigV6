"""Characterization: fsbooks_kaggle.services.structurer (FastAPI /structure).

TestClient без vLLM — патчим STATE, _structure_locked, VLM_DISABLE.
"""
from __future__ import annotations

import pytest
from fastapi.testclient import TestClient


@pytest.fixture()
def structurer_mod(monkeypatch):
    from fsbooks_kaggle.services import structurer
    monkeypatch.delenv("VLM_DISABLE", raising=False)
    structurer.STATE.ready = False
    structurer.STATE.ok = False
    structurer.STATE.error = ""
    structurer.STATE.model = ""
    structurer.STATE.quant = ""
    structurer.STATE.attempts = []
    structurer.STATE.t_load_s = 0.0
    structurer.STATE.vram_gb = 0.0
    structurer.STATE.structured_output = False
    return structurer


@pytest.fixture()
def client(structurer_mod):
    return TestClient(structurer_mod.app)


# ──────────────────────────────── /health ────────────────────────────────

@pytest.mark.char
def test_health_before_init(client):
    r = client.get("/health")
    js = r.json()
    assert js["ok"] is False
    assert js["ready"] is False
    assert js["model"] == ""


@pytest.mark.char
def test_health_after_fake_init(client, structurer_mod):
    structurer_mod.STATE.ready = True
    structurer_mod.STATE.ok = True
    structurer_mod.STATE.model = "Qwen-test"
    structurer_mod.STATE.quant = "awq"
    structurer_mod.STATE.vram_gb = 5.5
    js = client.get("/health").json()
    assert js["ok"] is True
    assert js["ready"] is True
    assert js["model"] == "Qwen-test"
    assert js["quant"] == "awq"
    assert js["vram_gb"] == 5.5


# ──────────────────────────────── /structure ─────────────────────────────

@pytest.mark.char
def test_structure_vlm_disabled(client, monkeypatch):
    monkeypatch.setenv("VLM_DISABLE", "1")
    r = client.post("/structure", json={"image_b64": "x",
                                          "lines": [], "mode": "htr+vlm"})
    js = r.json()
    assert js["ok"] is False
    assert "отключён по конфигу" in js["error"]
    assert js["records"] == []


@pytest.mark.char
def test_structure_not_ready(client):
    r = client.post("/structure", json={"image_b64": "x",
                                          "lines": [], "mode": "htr+vlm"})
    js = r.json()
    assert js["ok"] is False
    assert "не поднялся" in js["error"]


@pytest.mark.char
def test_structure_ok_via_fake_locked(client, structurer_mod, monkeypatch):
    structurer_mod.STATE.ok = True
    fake = {
        "ok": True,
        "records": [{"n": 1, "household_no": "1",
                      "persons": [{"f": "Ивановъ"}],
                      "source_lines": [1]}],
        "vlm_notes": [],
        "meta": {"model": "Qwen", "elapsed_s": 5.0,
                 "sampling": "guided_decoding", "n_records": 1},
    }
    monkeypatch.setattr(structurer_mod, "_structure_locked",
                        lambda body, t0: fake)
    r = client.post("/structure", json={"image_b64": "x",
                                          "lines": [{"n": 1, "text": "a"}],
                                          "mode": "htr+vlm"})
    js = r.json()
    assert js["ok"] is True
    assert js["records"][0]["persons"][0]["f"] == "Ивановъ"
    assert js["meta"]["n_records"] == 1


@pytest.mark.char
def test_structure_catches_exception(client, structurer_mod, monkeypatch):
    structurer_mod.STATE.ok = True

    def boom(body, t0):
        raise RuntimeError("fake OOM")

    monkeypatch.setattr(structurer_mod, "_structure_locked", boom)
    r = client.post("/structure", json={"image_b64": "x",
                                          "lines": [], "mode": "htr+vlm"})
    js = r.json()
    assert js["ok"] is False
    assert "OOM" in js["error"]


@pytest.mark.char
def test_structure_passes_request_fields(client, structurer_mod, monkeypatch):
    """Проверить, что все поля body доходят до _structure_locked."""
    structurer_mod.STATE.ok = True
    captured = {}

    def capture(body, t0):
        captured["image_b64"] = body.image_b64
        captured["doc_type"] = body.doc_type
        captured["profile"] = body.profile
        captured["lines"] = body.lines
        captured["mode"] = body.mode
        captured["page_id"] = body.page_id
        captured["book"] = body.book
        return {"ok": True, "records": [], "vlm_notes": [], "meta": {}}

    monkeypatch.setattr(structurer_mod, "_structure_locked", capture)
    client.post("/structure", json={
        "image_b64": "b64data", "doc_type": "исповедка",
        "profile": {"unit": "двор"}, "lines": [{"n": 1}],
        "mode": "htr+vlm", "page_id": "0037-L", "book": "B (1880)",
    })
    assert captured["image_b64"] == "b64data"
    assert captured["doc_type"] == "исповедка"
    assert captured["profile"] == {"unit": "двор"}
    assert captured["lines"] == [{"n": 1}]
    assert captured["mode"] == "htr+vlm"
    assert captured["page_id"] == "0037-L"
    assert captured["book"] == "B (1880)"

# ───────────── 5.3.1 (финальный обзор): умный повтор и cap лимита ─────────────
# Регрессия бага, найденного финальным обзором: _generate не передавал
# cap=False в _sampling — «расширенный лимит» умного повтора зажимался
# контекстным капом обратно (max(1024, max_len-2048)), и при
# temperature=0 повтор генерировал ТОТ ЖЕ обрезанный JSON, съедая
# 75–125 с. Плюс min(headroom, cfg_tokens) на sm80+ давал лимит,
# равный первой попытке. Оба места чинятся здесь и закрыты тестами.

class _FakeGenerate:
    """Запоминает вызовы _generate, раздаёт заготовленные ответы."""

    def __init__(self, scripted):
        self.calls = []
        self._scripted = list(scripted)

    def __call__(self, messages, schema, max_tokens=None):
        self.calls.append({"schema": schema is not None,
                           "max_tokens": max_tokens})
        return self._scripted.pop(0)


@pytest.fixture()
def smart_env(structurer_mod, monkeypatch):
    """Окружение _structure_locked без vLLM: STATE поднята, V настроена."""
    import time as _time
    m = structurer_mod
    m.STATE.ok = True
    m.STATE.ready = True
    m.STATE.error = ""
    m.STATE.max_len = 4096
    m.V = {"max_tokens": 4096, "temperature": 0.0,
           "image_max_side": 64, "image_quality": 60}
    monkeypatch.setattr(m, "prepare_image", lambda b64: "x")
    m._now = _time.time
    return m


@pytest.mark.char
def test_generate_explicit_tokens_bypasses_cap(smart_env, monkeypatch):
    """Явный max_tokens (умный повтор) идёт в _sampling с cap=False;
    путь по умолчанию (max_tokens=None) — как раньше, с cap=True."""
    import types
    m = smart_env
    seen = []

    def fake_sampling(max_tokens=None, schema=None, *, cap=True,
                     temperature=None):
        seen.append({"max_tokens": max_tokens, "cap": cap})
        return object(), None

    out = types.SimpleNamespace(
        outputs=[types.SimpleNamespace(text="{}", finish_reason="stop")],
        prompt_token_ids=[1, 2, 3])
    monkeypatch.setattr(m, "_sampling", fake_sampling)
    monkeypatch.setattr(m, "_chat", lambda messages, sp: out)

    m._generate([{"role": "user", "content": []}], None, max_tokens=2732)
    m._generate([{"role": "user", "content": []}], None)
    assert seen == [
        {"max_tokens": 2732, "cap": False},   # повтор: без капа
        {"max_tokens": None, "cap": True},    # дефолт: с капом
    ]


@pytest.mark.char
def test_smart_retry_extends_limit(smart_env, monkeypatch):
    """Обрезка + salvage не спасает → ОДИН повтор с max_tokens=headroom
    (весь свободный контекст), а не min(headroom, cfg_tokens).

    T4: max_len 4096, промпт 1300 → headroom 2732; первая попытка шла
    с кап-лимитом min(4096, max(1024, 4096-2048)) = 2048 — повтор
    обязан быть ШИРЕ, иначе (temp=0) вернётся тот же обрезок.
    """
    m = smart_env
    fake = _FakeGenerate([
        ("вот записи", None, "length", 1300),       # 1-я: обрезка, JSON нет
        ('{"records": []}', None, "stop", 1300),    # 2-я: повтор успешен
    ])
    monkeypatch.setattr(m, "_generate", fake)
    body = m.StructureIn(doc_type="исповедка", lines=[])
    res = m._structure_locked(body, m._now())
    assert res["ok"] is True
    assert len(fake.calls) == 2
    assert fake.calls[0]["max_tokens"] is None      # дефолтный лимит
    assert fake.calls[1]["max_tokens"] == 2732      # headroom = 4096-1300-64
    assert fake.calls[1]["max_tokens"] > 2048       # шире капа 1-й попытки
    assert fake.calls[1]["schema"] is True          # повтор со схемой
    assert any("расширенным лимитом" in n for n in res["vlm_notes"])


@pytest.mark.char
def test_smart_retry_skipped_without_plen(smart_env, monkeypatch):
    """prompt_len неизвестен (0) → headroom нечем считать: умный повтор
    пропускается, идёт третья попытка с ИЗМЕНЁННЫМ промптом (schema=None,
    max_tokens=None) — не просим у vLLM больше токенов, чем влезает."""
    m = smart_env
    fake = _FakeGenerate([
        ("вот записи", None, "length", 0),          # plen неизвестен
        ('{"records": []}', None, "stop", 0),       # третья попытка
    ])
    monkeypatch.setattr(m, "_generate", fake)
    body = m.StructureIn(doc_type="исповедка", lines=[])
    res = m._structure_locked(body, m._now())
    assert res["ok"] is True
    assert len(fake.calls) == 2
    assert fake.calls[1]["max_tokens"] is None      # НЕ умный повтор
    assert fake.calls[1]["schema"] is False         # перепромпт без схемы


@pytest.mark.char
def test_no_retry_when_salvage_saves(smart_env, monkeypatch):
    """v6.2.1 (K-OUT-001): обрезанный salvage → повтор с реальным остатком
    (headroom), повтор тоже обрезан → salvage остаётся страховкой: страница
    ок, целые записи сохранены, заметка честная. До v6.2.1 повтор не
    выполнялся вовсе (мёртвое условие headroom > tok_cap + 256 на T4)."""
    m = smart_env
    fake = _FakeGenerate([
        ('{"records": [{"i": "Иван"}, {"i": "Пётр"', None, "length", 1300),
        # повтор с расширенным лимитом (headroom=4096-1300-64) — тот же
        # обрезанный ответ: best-of оставляет первый salvage (2 записи)
        ('{"records": [{"i": "Иван"}, {"i": "Пётр"', None, "length", 1300),
    ])
    monkeypatch.setattr(m, "_generate", fake)
    body = m.StructureIn(doc_type="исповедка", lines=[])
    res = m._structure_locked(body, m._now())
    assert res["ok"] is True
    assert len(fake.calls) == 2, \
        "повтор с расширенным лимитом обязан выполняться (K-OUT-001)"
    assert fake.calls[1]["max_tokens"] == 4096 - 1300 - 64
    assert any("salvage" in n for n in res["vlm_notes"])


# ────────────── 5.3.2: адаптивный gpu_memory_utilization ─────────────────

@pytest.mark.char
class TestUtilHeadroom:
    """Потолок утиля по фактической свободной памяти (лог 2026-11-11
    04:30: осиротевший EngineCore держал ~10,9 из 14,56 ГБ — свободно
    4,42, а все три ступени лестницы требовали 0.90×total = 13,11 и
    падали одинаково)."""

    def test_no_data_cfg_as_is(self):
        assert _u(None, None, 0.90) == 0.90
        assert _u(0, 14.56e9, 0.90) == 0.90

    def test_full_gpu_cfg_as_is(self):
        assert _u(14.5e9, 14.56e9, 0.90) == 0.90

    def test_squeezed_gpu_cuts_util(self):
        # живой случай: 4.42 свободно из 14.56 → 0.92*0.3036 ≈ 0.279
        assert _u(4.42e9, 14.56e9, 0.90) == 0.279

    def test_floor_025(self):
        # почти всё занято → пол 0.25, а не 0.02
        assert _u(0.2e9, 14.56e9, 0.90) == 0.25

    def test_partial_squeeze_allows_2b(self):
        # 9 ГБ свободно: 0.92*0.6181 ≈ 0.569 — 2B (веса ~4,4 ГБ) влезает
        assert _u(9e9, 14.56e9, 0.90) == 0.569

    def test_never_above_cfg(self):
        assert _u(20e9, 14.56e9, 0.50) == 0.5   # cfg ниже потолка — cfg


def _u(free, total, cfg):
    from fsbooks_kaggle.services.structurer import _util_headroom
    return _util_headroom(free, total, cfg)


@pytest.mark.char
def test_llm_kwargs_util_propagates(structurer_mod):
    """_llm_kwargs получает утиль параметром — во ВСЕХ вариантах kwargs
    (раньше конфиговая константа сидела намертво в каждом варианте)."""
    from fsbooks_kaggle.services import structurer as st
    st.V = {"max_num_seqs": 2}
    variants = st._llm_kwargs("Qwen/X", None, 4096, util=0.35)
    assert variants
    for kw in variants:
        assert kw["gpu_memory_utilization"] == 0.35