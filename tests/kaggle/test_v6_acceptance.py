# -*- coding: utf-8 -*-
"""Гейт (а) патчноута v6.1: репродукция приёмки K1.1 на дампах K1.

Каждое изменение чтения (P1 геометрия, P2 контракт VLM) обязано пройти
этот тест без регрессии — числа ниже закреплены результатом K1.1
(6/6 GOAL, gen17) и аудитом v6.0.1 (gen28):

  • карандашный фильтр Б3 v6.0.1: 42→36 дропов, 6 восстановленных
    контентных строк (Устякова/Агафия/Секретарь/Никиткиной/Акилина/Елена);
  • канонизация Г-1 (фикс K1.1): 19 замен;
  • латинский фильтр Г-6: 103 дропа;
  • C45 (45 страниц без cut/gt): 1902 строки после фильтров,
    lowconf conf_k<0.60 — 105 (5,52%), медиана 2/страницу;
  • GT metrica_01 strong @90: 15/20 построчно, 16/20 с кросс-строчными
    окнами (утверждённая метрика П2);
  • селективный кросс: ни на одной странице lowconf-строк не больше 10
    (кап 40→10 из P2-11 ничего не режет).

Дампы живут вне репозитория (research/k1/k1_run/K1, инструкция
EXPERIMENT_PROTOCOL); путь — через env FSBOOKS_K1_DUMPS или относительный
../../../k1/k1_run/K1 от корня репо. Нет дампов → тест пропускается
(на машине без песочницы), но в песочнице обязан проходить.
"""
from __future__ import annotations

import json
import os
import statistics
import sys
from pathlib import Path

import pytest

rapidfuzz = pytest.importorskip("rapidfuzz")

from fsbooks_kaggle.services import reader_kansa as rk  # noqa: E402

REPO_ROOT = Path(__file__).resolve().parents[2]
DUMPS = Path(os.environ.get(
    "FSBOOKS_K1_DUMPS",
    str(REPO_ROOT / ".." / ".." / "k1" / "k1_run" / "K1")))
GT = Path(os.environ.get(
    "FSBOOKS_GT_PHRASES",
    str(REPO_ROOT / ".." / ".." / ".." / "download"
        / "gt_phrases_metrica01.json")))

pytestmark = [
    pytest.mark.char,
    pytest.mark.skipif(not DUMPS.is_dir(),
                       reason=f"нет дампов K1: {DUMPS}"),
]


def _load_arm() -> list[dict]:
    out = []
    for f in sorted(DUMPS.glob("*.json")):
        d = json.loads(f.read_text(encoding="utf-8"))
        d["_page"] = f.stem
        out.append(d)
    assert out, "каталог дампов пуст"
    return out


def _best_match(ph_n: str, texts_norm: list[str]):
    best = (0.0, "", 1.0, -1)
    for k, ln in enumerate(texts_norm):
        if len(ln) < 4:                      # грабля v1.6: partial_ratio('')
            continue
        try:
            al = rapidfuzz.fuzz.partial_ratio_alignment(ph_n, ln)
        except Exception:                    # noqa: BLE001
            continue
        if al is None:
            continue
        window = ln[al.dest_start:al.dest_end]
        cer = rapidfuzz.distance.Levenshtein.distance(
            window, ph_n) / max(1, len(ph_n))
        if al.score > best[0] or (al.score == best[0] and cer < best[2]):
            best = (float(al.score), window, cer, k)
    return best


@pytest.fixture(scope="module")
def pages() -> dict[str, list[dict]]:
    """Выжившие строки по страницам: карандаш v6.0.1 (lines+pencil_dropped)
    → канонизация Г-1 фикс → латинский фильтр."""
    out: dict[str, list[dict]] = {}
    for p in _load_arm():
        pool = list(p["lines"]) + list(p.get("pencil_dropped") or [])
        surv = [l for l in pool
                if not rk.classify_pencil(l.get("text_k") or "",
                                          l.get("conf_k"))[0]]
        texts = [l.get("text_k_raw") or l.get("text_k") or "" for l in surv]
        confs = [l.get("conf_k") for l in surv]
        canon, _refs = rk.canonize_page_fix(texts, confs)
        fixed = []
        for n, l in enumerate(surv):
            tk = canon.get(n, texts[n])
            if not rk.is_latin_stamp(tk):
                fixed.append({"text_k_fix": tk, "conf_k": l.get("conf_k"),
                              "bbox": l.get("bbox")})
        out[p["_page"]] = fixed
    return out


def test_pages_loaded(pages):
    assert len(pages) == 51            # полный прогон K1


def test_pencil_guard_v601_restores_content(pages):
    """Б3 v6.0.1: 42→36 дропов, 6 контентных строк восстановлены."""
    arm = _load_arm()
    old = sum(p["n_pencil_dropped"] for p in arm)
    restored = []
    for p in arm:
        for l in p.get("pencil_dropped") or []:
            if not rk.classify_pencil(l.get("text_k") or "",
                                      l.get("conf_k"))[0]:
                restored.append(l.get("text_k") or "")
    assert old == 42
    assert len(restored) == 6
    joined = " ".join(restored)
    for name in ("Устякова", "Агафия", "Евстафий", "Никиткиной",
                 "Акилина", "Елена"):
        assert name in joined, name


def test_canonize_fix_total(pages):
    """Г-1 фикс K1.1: 19 замен по всем 51 страницам (было 385 в бою)."""
    arm = _load_arm()
    total = 0
    for p in arm:
        pool = list(p["lines"]) + list(p.get("pencil_dropped") or [])
        surv = [l for l in pool
                if not rk.classify_pencil(l.get("text_k") or "",
                                          l.get("conf_k"))[0]]
        texts = [l.get("text_k_raw") or l.get("text_k") or "" for l in surv]
        confs = [l.get("conf_k") for l in surv]
        canon, _ = rk.canonize_page_fix(texts, confs)
        total += len(canon)
    assert total == 19


def test_latin_drops(pages):
    """Г-6: 103 штампа микрофильма по всем страницам."""
    arm = _load_arm()
    assert sum(p["n_pencil_dropped"] for p in arm) >= 0   # smoke читаемости
    # латиница уже вырезана в fixture pages; пересчитаем честно
    total = 0
    for p in arm:
        pool = list(p["lines"]) + list(p.get("pencil_dropped") or [])
        surv = [l for l in pool
                if not rk.classify_pencil(l.get("text_k") or "",
                                          l.get("conf_k"))[0]]
        texts = [l.get("text_k_raw") or l.get("text_k") or "" for l in surv]
        confs = [l.get("conf_k") for l in surv]
        canon, _ = rk.canonize_page_fix(texts, confs)
        total += sum(1 for n, t in enumerate(texts)
                     if rk.is_latin_stamp(canon.get(n, t)))
    assert total == 103


def test_c45_lines_and_lowconf(pages):
    """C45: 1902 строки, lowconf 105 (5,52%), медиана 2/страницу,
    ни одна страница не превышает 10 lowconf (кап P2-11)."""
    c45_names = {p["_page"] for p in _load_arm()
                 if not p["_page"].startswith("cut-")
                 and p["_page"] not in ("gt-L", "gt-R")}
    assert len(c45_names) == 45
    lines = [l for pn in c45_names for l in pages[pn]]
    low = [l for l in lines
           if l["conf_k"] is not None and l["conf_k"] < 0.60]
    by_page = [sum(1 for l in pages[pn]
                   if l["conf_k"] is not None and l["conf_k"] < 0.60)
               for pn in c45_names]
    assert len(lines) == 1902
    assert len(low) == 105
    assert round(100 * len(low) / len(lines), 2) == 5.52
    assert statistics.median(by_page) == 2
    assert max(by_page) <= 10


@pytest.mark.skipif(not GT.exists(), reason=f"нет GT-фраз: {GT}")
def test_gt_strong_at_90(pages):
    """GT metrica_01 strong @90: 15/20 построчно, 16/20 окна (П2)."""
    phrases = json.loads(GT.read_text(encoding="utf-8"))["strong"]
    assert len(phrases) == 20
    for variant in ("single", "win"):
        pool: list[str] = []
        for pn in ("gt-L", "gt-R"):
            arr = [rk.norm_txt(l["text_k_fix"]) for l in pages[pn]]
            pool.extend(arr)
            if variant == "win":
                for i in range(len(arr) - 1):
                    pool.append(arr[i] + " " + arr[i + 1])
                for i in range(len(arr) - 2):
                    pool.append(arr[i] + " " + arr[i + 1]
                                + " " + arr[i + 2])
        got = sum(1 for ph in phrases
                  if _best_match(rk.norm_txt(ph), pool)[0] >= 90)
        expected = 15 if variant == "single" else 16
        assert got == expected, f"{variant}: {got}/{len(phrases)}"


@pytest.mark.skipif(not GT.exists(), reason=f"нет GT-фраз: {GT}")
def test_gt_strong_at_90_with_smart_order(pages):
    """P1-5 (v6.1): умный порядок чтения (Y-полосы + колонки, БЕЗ
    склеек — прод-дефолт) на РЕАЛЬНЫх боксах дампов gt-L/gt-R не
    меняет метрику GT: 15/20 построчно, 16/20 окна. Состав строк
    не меняется (merge_gap_k=None), меняется только порядок."""
    import statistics
    phrases = json.loads(GT.read_text(encoding="utf-8"))["strong"]
    for variant in ("single", "win"):
        pool: list[str] = []
        for pn in ("gt-L", "gt-R"):
            fixed = pages[pn]
            boxes = [l["bbox"] for l in fixed if l.get("bbox")]
            if not boxes:
                continue
            med_h = statistics.median(
                [b[3] - b[1] for b in boxes]) or 30.0
            W = max(b[2] for b in boxes)
            groups, _rep = rk.group_lines_smart(
                boxes, [0.0] * len(boxes), W, med_h, merge_gap_k=None)
            # состав не изменился
            assert sum(len(g["parts"]) for g in groups) == len(boxes)
            arr = [rk.norm_txt(fixed[pi]["text_k_fix"])
                   for g in groups for pi in g["parts"]]
            pool.extend(arr)
            if variant == "win":
                for i in range(len(arr) - 1):
                    pool.append(arr[i] + " " + arr[i + 1])
                for i in range(len(arr) - 2):
                    pool.append(arr[i] + " " + arr[i + 1]
                                + " " + arr[i + 2])
        got = sum(1 for ph in phrases
                  if _best_match(rk.norm_txt(ph), pool)[0] >= 90)
        expected = 15 if variant == "single" else 16
        assert got == expected, f"{variant}: {got}/{len(phrases)}"


def test_smart_order_line_set_unchanged_on_dumps(pages):
    """P1-5: на ВСЕХ страницах дампов умный порядок (без склеек)
    сохраняет состав строк — меняет только их порядок."""
    import statistics
    changed = 0
    for pn, fixed in pages.items():
        boxes = [l["bbox"] for l in fixed if l.get("bbox")]
        if len(boxes) < 3:
            continue
        med_h = statistics.median([b[3] - b[1] for b in boxes]) or 30.0
        W = max(b[2] for b in boxes)
        groups, _rep = rk.group_lines_smart(
            boxes, [0.0] * len(boxes), W, med_h, merge_gap_k=None)
        assert sum(len(g["parts"]) for g in groups) == len(boxes)
        assert sorted(tuple(b) for b in boxes) == sorted(
            tuple(boxes[pi]) for g in groups for pi in g["parts"])
        if [tuple(boxes[pi]) for g in groups
            for pi in g["parts"]] != [tuple(b) for b in boxes]:
            changed += 1
    # порядок реально меняется (иначе фича ничего не делает),
    # но не на всех страницах (одноколоночные страницы не трогает)
    assert 0 < changed < len(pages)


def test_disagreement_norm_fix_is_safe(pages):
    """P2-1 (норм-расхождение, B4): на дампах K1 в ПРОД-условиях
    (селективный кросс — второе мнение только у conf_k<0.60, гейт
    conf_b>=0.85 + анти-галлюцинация) переход на norm-сравнение:

      (а) не добавляет НИ ОДНОГО нового флага расхождения
          (raw<=0.30 < norm не встречается);
      (б) не снимает флагов СТРОК: расхождение>0.30 при raw теряется
          только у коротких (<4 норм-символов) пар — а они и так
          флагнуты по lowconf (conf_k<0.60), т.е. строка остаётся
          в очереди проверки.

    Известный эффект P2-1 на ПОЛНОМ кроссе (v4-читатель): −30 ложных
    флагов дореформенной орфографии («МЕТОРИЧЕСКОЙ КНИГИ» vs «Метрической
    вниги» — регистр+ѣ+комбинирующие знаки), см. B4 аудита.
    """
    arm = _load_arm()
    prod_pairs = 0
    for p in arm:
        for l in p["lines"]:
            ck, cb = l.get("conf_k"), l.get("conf_t")
            tb, tk = l.get("text_t") or "", l.get("text_k") or ""
            if (ck is None or ck >= 0.60 or not tb or not tk
                    or cb is None or cb < 0.85
                    or rk.cross_looks_hallucinated(tb)):
                continue
            prod_pairs += 1
            raw = rk.disagreement(tk, tb)
            na, nb = rk.norm_txt(tk), rk.norm_txt(tb)
            if min(len(na), len(nb)) >= 4:
                nn = rk.disagreement(na, nb)
                # (а) новых флагов нет
                assert not (raw <= 0.30 < nn), (p["_page"], l["n"],
                                                tk[:40], tb[:40])
            else:
                # (б) короткая пара: расхождение гасится guard'ом len>=4,
                # строка остаётся флагнутой по lowconf (conf_k<0.60)
                assert ck < 0.60
    assert prod_pairs >= 2      # реальные prod-пары с надёжным кроссом есть


def test_rk_importable_standalone():
    """A2-класс: модуль импортируется без GPU/torch (чистые функции)."""
    assert callable(rk.canonize_page_fix)
    assert callable(rk.classify_pencil)
    assert callable(rk.norm_txt)
