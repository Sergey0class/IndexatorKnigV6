# -*- coding: utf-8 -*-
"""v6.1: контракт VLM (P2-2/P2-3/P2-4/P2-9) и чанкование (P2-5).

Без GPU: проверяются чистые функции structurer_logic (промпт,
валидации) и механика чанкования structurer (разбиение/обрезка).
"""
from __future__ import annotations

import base64
import io
import json

import pytest

pytest.importorskip("PIL")

from PIL import Image  # noqa: E402

from fsbooks_kaggle.services import structurer as st  # noqa: E402
from fsbooks_kaggle.services import structurer_logic as sl  # noqa: E402


# ───────────────────────────── P2-2: второе мнение ─────────────────────────────

def test_prompt_second_opinion_for_flagged_lines():
    """Флаговая строка с кросс-чтением получает [kansa | trocr: «…»]."""
    lines = [
        {"n": 14, "text": "Иван Петров", "flag": True,
         "conf_k": 0.48, "conf_b": 0.87, "text_b": "Иоаннъ Петровъ"},
        {"n": 15, "text": "просто строка", "flag": False},
    ]
    prompt, _schema = sl.build_prompt("исповедка", {}, lines)
    assert "[kansa 0.48 | trocr 0.87: «Иоаннъ Петровъ»]" in prompt
    assert "14: Иван Петров (?)" in prompt
    assert "15: просто строка" in prompt
    assert "[kansa" not in prompt.split("15: просто строка")[1]


def test_prompt_no_second_opinion_without_cross():
    """Флаговая строка БЕЗ кросс-чтения — просто (?), без скобок
    второго мнения у самой строки (упоминание формата в правилах —
    нормально, это описание, не данные)."""
    lines = [{"n": 1, "text": "текст", "flag": True, "text_b": ""}]
    prompt, _ = sl.build_prompt("метрика", {}, lines)
    assert "1: текст (?)" in prompt
    assert "1: текст (?) [kansa" not in prompt


# ─────────────────────────── P2-3: противоречие снято ───────────────────────────

def test_prompt_no_contradiction():
    """Старое противоречие («ошибки есть» + «НЕ исправляй») убрано:
    теперь явные правила по уровням уверенности."""
    lines = [{"n": 1, "text": "тест", "flag": False}]
    prompt, _ = sl.build_prompt("исповедка", {}, lines)
    assert "НЕ исправляй его" not in prompt
    assert "Не исправляй орфографию" not in prompt
    assert "ПРАВИЛА ЧТЕНИЯ СТРОК" in prompt
    assert "сверяй СО СКАНОМ" in prompt
    assert "скан — арбитр" in prompt
    assert "ничего не выдумывай" in prompt.lower()


def test_prompt_keeps_antianchoring_example():
    """Защита 5.2.0 (Problem 3) жива: пример из ДВУХ записей (не одной)."""
    lines = [{"n": 1, "text": "x", "flag": False}]
    prompt, _ = sl.build_prompt("исповедка",
                                {"fields": ["f", "i", "o", "age"]}, lines)
    example_start = prompt.find('{"records"')
    assert example_start > 0
    # пример-словарь в тексте промпта: ДВЕ записи, вторая — со своими
    # source_lines [2, 3] (кардинальность «несколько записей» задана,
    # защита от якоря на одну гигантскую запись — Problem 3, 5.2.0)
    assert '"source_lines": [2, 3]' in prompt
    assert '"n": 2' in prompt


# ─────────────────────────── P2-4: координаты строк ───────────────────────────

def _col_lines():
    """Многоколоночная страница: 3 полосы по 2 колонки."""
    lines = []
    n = 1
    for row in range(3):
        for (x1, x2) in ((0.05, 0.30), (0.60, 0.90)):
            lines.append({
                "n": n, "text": f"строка {n}", "flag": False,
                "bbox_norm": [x1, 0.1 + row * 0.3, x2, 0.1 + row * 0.3 + 0.04],
            })
            n += 1
    return lines


def test_prompt_coords_only_for_multicolumn():
    """≥2 колонки → строки с координатами [x … y …] + пояснение."""
    lines = _col_lines()
    prompt, _ = sl.build_prompt("исповедка", {}, lines)
    assert " [x .05–.30 y .12]" in prompt
    assert "многоколоночная" in prompt


def test_prompt_no_coords_single_column():
    """Одна колонка → координаты не тратим (токены дороже пользы)."""
    lines = [{"n": i, "text": f"текст {i}", "flag": False,
              "bbox_norm": [0.1, 0.05 * i, 0.9, 0.05 * i + 0.03]}
             for i in range(1, 8)]
    prompt, _ = sl.build_prompt("исповедка", {}, lines)
    assert "[x " not in prompt


def test_detect_columns_single_and_multi():
    assert sl._detect_columns(_col_lines()) == 2
    single = [{"n": i, "text": "x", "bbox_norm": [0.1, 0.1 * i, 0.9,
                                                  0.1 * i + 0.05]}
              for i in range(1, 8)]
    assert sl._detect_columns(single) == 1
    assert sl._detect_columns([]) == 1


# ─────────────────────────── P2-9: доменные флаги ───────────────────────────

def test_domain_notes_age_delta_outlier():
    """Δвозраста выброса — флаг в notes, значения НЕ правятся."""
    raw = {"records": [
        {"n": 1, "source_lines": [1], "persons": [
            {"f": "Иванов", "i": "Иван", "age": 40, "age_prev": 32,
             "source_lines": [1]}]},
        {"n": 2, "source_lines": [2], "persons": [
            {"f": "Петров", "i": "Пётр", "age": 30, "age_prev": 27,
             "source_lines": [2]}]},   # Δ=3 против доминирующей Δ=8
    ]}
    out, notes = sl.validate_records(raw, n_lines=5)
    assert len(out) == 2
    assert any("Δвозраста 3" in n and "расходится" in n for n in notes)
    # значения не тронуты
    assert out[1]["persons"][0]["age"] == 30


def test_domain_notes_kin_surname_hint():
    raw = {"records": [{
        "n": 1, "source_lines": [1, 2], "persons": [
            {"f": "Сидоров", "i": "Кузьма", "source_lines": [1]},
            {"i": "Матвей", "relation": "сын его",
             "source_lines": [2]},
        ],
    }]}
    out, notes = sl.validate_records(raw, n_lines=3)
    assert any("сын его" in n and "Сидоров" in n and "фамилии" in n
               for n in notes)
    # подсказка — НЕ автоправка
    assert out[0]["persons"][1]["f"] == ""


def test_domain_notes_bad_year():
    raw = {"records": [{"n": 1, "source_lines": [1], "date": "7 мая 2101",
                        "persons": [
                            {"f": "A", "i": "Б", "source_lines": [1]}]}]}
    _out, notes = sl.validate_records(raw, n_lines=2)
    assert any("2101" in n and "вне 1500–1950" in n for n in notes)


def test_domain_notes_clean_page_no_noise():
    raw = {"records": [
        {"n": 1, "source_lines": [1], "persons": [
            {"f": "Иванов", "i": "Иван", "age": 40, "age_prev": 32,
             "source_lines": [1]}]},
        {"n": 2, "source_lines": [2], "persons": [
            {"f": "Петров", "i": "Пётр", "age": 30, "age_prev": 22,
             "source_lines": [2]}]},   # Δ=8 у всех — чисто
    ]}
    _out, notes = sl.validate_records(raw, n_lines=5)
    assert not any("Δвозраста" in n for n in notes)


# ─────────────────────────── P2-5: чанкование ───────────────────────────

def _dense_lines(n=80):
    return [{"n": i, "text": f"строка {i}", "flag": False,
             "bbox_norm": [0.05, 0.012 * i, 0.9, 0.012 * i + 0.01]}
            for i in range(1, n + 1)]


def test_split_chunks_small_page_single():
    assert len(st._split_chunks(_dense_lines(50), 65)) == 1


def test_split_chunks_dense_two_with_overlap():
    lines = _dense_lines(80)
    chunks = st._split_chunks(lines, 65)
    assert len(chunks) == 2
    a, b = chunks
    # перекрытие 5 строк
    assert set(id(x) for x in a[-5:]) & set(id(x) for x in b[:5])
    # вместе покрывают всё
    assert a[0] is lines[0]
    assert b[-1] is lines[-1]


def test_split_chunks_cut_prefers_y_jump():
    """Граница режется по прыжку y (между полосами), а не тупо пополам."""
    lines = _dense_lines(80)
    # вставим большой разрыв в середине
    for i in range(38, 44):
        lines[i]["bbox_norm"] = [0.05, 0.012 * i + 0.15,
                                 0.9, 0.012 * i + 0.16]
    chunks = st._split_chunks(lines, 65)
    a, b = chunks
    # граница где-то в окне середины (±10% строк), с перекрытием
    assert 30 <= len(a) <= 55
    assert 30 <= len(b) <= 55


def test_crop_image_to_lines():
    img = Image.new("RGB", (1000, 2000), (250, 250, 250))
    buf = io.BytesIO()
    img.save(buf, "JPEG", quality=90)
    b64 = base64.b64encode(buf.getvalue()).decode()
    lines = [{"n": 1, "text": "x",
              "bbox_norm": [0.1, 0.4, 0.9, 0.6]}]
    out = st._crop_image_to_lines(b64, lines)
    cropped = Image.open(io.BytesIO(base64.b64decode(out)))
    # высота ≈ 0.2·H + 2·5%H = ~0.3·H = 600 ± JPEG
    assert 500 <= cropped.height <= 700
    assert cropped.width == 1000


def test_crop_image_to_lines_degenerate_full():
    """Нет bbox → возвращаем исходное изображение без обрезки."""
    img = Image.new("RGB", (100, 100), (255, 255, 255))
    buf = io.BytesIO()
    img.save(buf, "JPEG", quality=90)
    b64 = base64.b64encode(buf.getvalue()).decode()
    assert st._crop_image_to_lines(b64, [{"n": 1, "text": "x"}]) == b64


def test_structure_locked_chunking_merges_and_dedups(monkeypatch):
    """Сквозной тест: 80 строк → 2 чанка → записи сшиты, дубль из зоны
    перекрытия погашен, в notes — пометка о разбиении."""
    calls = []

    def fake_gen(doc_type, profile, lines, image_b64):
        calls.append(len(lines))
        # чанк 1: записи 1-3 (3 — в перекрытии), чанк 2: записи 3-5
        if len(calls) == 1:
            recs = {"records": [
                {"n": 1, "source_lines": [1, 2], "persons": [
                    {"f": "A", "source_lines": [1]}]},
                {"n": 2, "source_lines": [30, 31], "persons": [
                    {"f": "B", "source_lines": [30]}]},
                {"n": 3, "source_lines": [41, 42], "persons": [
                    {"f": "C", "source_lines": [41]}]},   # перекрытие
            ]}
        else:
            recs = {"records": [
                {"n": 3, "source_lines": [41, 42], "persons": [
                    {"f": "C", "source_lines": [41]}]},   # дубль
                {"n": 4, "source_lines": [60, 61], "persons": [
                    {"f": "D", "source_lines": [60]}]},
            ]}
        return recs, "structured_outputs", ""

    monkeypatch.setattr(st, "_generate_records", fake_gen)
    monkeypatch.setattr(st, "_crop_image_to_lines", lambda b64, ls: b64)

    body = st.StructureIn(image_b64="", doc_type="исповедка",
                          lines=_dense_lines(80))
    res = st._structure_locked(body, t0=0.0)
    assert res["ok"] is True
    assert len(calls) == 2
    assert res["meta"]["n_records"] == 4          # дубль C погашен (A,B,C,D)
    assert any("разбита на 2" in n for n in res["vlm_notes"])
    assert [r["source_lines"] for r in res["records"]] == [
        [1, 2], [30, 31], [41, 42], [60, 61]]
    # порядок: A, B, C, D
    assert [r["persons"][0]["f"] for r in res["records"]] == [
        "A", "B", "C", "D"]
