# -*- coding: utf-8 -*-
"""v6.2.2 (K-DUP-1): дублирующие боксы-контейнеры в union surya∪rfdetr.

Боевые карточки индексации 2026-11-15 (Kazan Birth Records 1908,
13 страниц, 0004-R.zip): 114 пар боксов с перекрытием ≥50% меньшего;
70 из них — ПОЛНОЕ вложение (≥70% площади одного внутри другого), у 63
из этих 70 текст внутреннего бокса входит в текст внешнего — это два
прочтения ОДНОГО места. Проявления:
  • текст страницы задваивался (транскрипция и промпт VLM);
  • широкие rfdetr-прочтения, смешивающие колонки таблицы, ломали
    порядок строк (12 Y-инверсий на 13 страницах);
  • записи VLM — мусор (дата = заголовок «ГОДЪ, ЧАРЪ ПЕРВРОЙ…», f/i
    перепутаны: VLM не может собрать строки таблицы из перемешанных
    дублирующихся фрагментов).

Причина в merge_boxes_surya_priority: проверка против surya была
ОДНОСТОРОННЕЙ (cover_frac(b, k) — «rfdetr внутри surya»), а обратное
направление («surya внутри rfdetr», широкий охват) не проверялось.

Фикс v6.2.2:
  1) merge_boxes_surya_priority — двусторонний containment против surya;
  2) drop_container_boxes — пост-фильтр финального набора (контейнер
     удаляется, внутренний остаётся); вызывается в do_read после
     высотного фильтра;
  3) порядок: после дедупа group_lines_smart даёт 0 Y-инверсий на всех
     13 боевых страницах (проверено на 0004-R/0005-R ниже).

Соседние плотные строки таблицы (IoU 0.3–0.5, РАЗНЫЕ тексты) НЕ
дедупятся: на карточках это реальные соседние записи («Петръ Сергеевъ…»
× «Феофанова, оба православнаго…») — порог вложения 0.7 их не задевает.
"""
from __future__ import annotations

import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO_ROOT))

from fsbooks_kaggle.services.reader_kansa import (  # noqa: E402
    CONTAIN, drop_container_boxes, group_lines_smart,
    merge_boxes_surya_priority)

from tests.kaggle._v622_boxes_fixture import PAGE_0004R, PAGE_0005R  # noqa: E402


def _cover_frac(a, b) -> float:
    """Доля площади a внутри b (копия для независимой проверки)."""
    ix = max(0.0, min(a[2], b[2]) - max(a[0], b[0]))
    iy = max(0.0, min(a[3], b[3]) - max(a[1], b[1]))
    inter = ix * iy
    sa = max(1.0, (a[2] - a[0]) * (a[3] - a[1]))
    return inter / sa


def _containment_pairs(items) -> int:
    n = 0
    for i in range(len(items)):
        for j in range(i + 1, len(items)):
            if (_cover_frac(items[i]["bbox"], items[j]["bbox"]) >= CONTAIN
                    or _cover_frac(items[j]["bbox"], items[i]["bbox"])
                    >= CONTAIN):
                n += 1
    return n


def _y_inversions(bboxes) -> int:
    """Пары i<j, где j ЦЕЛИКОМ выше i (порог 40% медианной высоты)."""
    import statistics
    hs = [b[3] - b[1] for b in bboxes]
    med = statistics.median(hs) if hs else 30.0
    inv = 0
    for i in range(len(bboxes)):
        for j in range(i + 1, len(bboxes)):
            if bboxes[j][3] < bboxes[i][1] - 0.2 * med:
                inv += 1
    return inv


# ─────────────────────── юнит-тесты drop_container_boxes ──────────────────

def test_container_dropped_inner_kept():
    """Широкий бокс, целиком накрывающий узкий, удаляется; внутренний
    остаётся (боевой паттерн: rfdetr «Деревни Билдоигде отъ Ивана Ри-»
    поверх surya «Деревни»)."""
    items = [
        {"bbox": [100, 100, 500, 160], "src": "surya"},    # узкий
        {"bbox": [90, 90, 700, 220], "src": "rfdetr"},     # контейнер
        {"bbox": [100, 300, 400, 360], "src": "surya"},    # сосед
    ]
    out, ndropped = drop_container_boxes(items)
    assert ndropped == 1
    assert len(out) == 2
    assert out[0] is items[0] and out[1] is items[2], \
        "должны остаться внутренний и сосед, контейнер удалён"


def test_mutual_nesting_keeps_earlier():
    """Почти совпадающие боксы (взаимное накрытие ≥ CONTAIN) — остаётся
    РАННИЙ (surya идёт в merge первым — приоритет доктрины «surya как
    есть»), поздний удаляется. Оба не удаляются (потеря текста)."""
    items = [
        {"bbox": [100, 100, 500, 160], "src": "surya"},
        {"bbox": [102, 101, 498, 161], "src": "rfdetr"},
    ]
    out, ndropped = drop_container_boxes(items)
    assert ndropped == 1
    assert out == [items[0]], "остаётся ранний (surya)"


def test_chain_outer_boxes_dropped():
    """Цепочка A ⊃ B ⊃ C: контейнеры A и B удаляются, C (самый
    прицельный) остаётся."""
    items = [
        {"bbox": [0, 0, 1000, 300], "src": "rfdetr"},     # A
        {"bbox": [10, 10, 800, 250], "src": "rfdetr"},    # B ⊂ A
        {"bbox": [20, 20, 500, 200], "src": "surya"},     # C ⊂ B
        {"bbox": [0, 400, 300, 500], "src": "surya"},     # сосед
    ]
    out, ndropped = drop_container_boxes(items)
    assert items[2] in out and items[3] in out
    assert items[0] not in out and items[1] not in out


def test_adjacent_table_rows_not_touched():
    """Соседние строки таблицы (вертикальное перекрытие, РАЗНЫЙ текст)
    не дедупятся — порог полного вложения 0.7 не срабатывает.
    Боевой пример 4-L: «Петръ Сергеевъ и законная жена его…» поверх
    «Феофанова, оба православнаго…» (IoU 0.37)."""
    items = [
        {"bbox": [100, 100, 900, 200], "src": "rfdetr"},   # строка 1
        {"bbox": [100, 160, 900, 260], "src": "rfdetr"},   # строка 2 (перекрытие по Y)
        {"bbox": [100, 220, 900, 320], "src": "rfdetr"},   # строка 3
    ]
    out, ndropped = drop_container_boxes(items)
    assert ndropped == 0 and len(out) == 3, \
        "соседние строки не являются вложенными — не трогаем"


def test_empty_and_single():
    out, ndropped = drop_container_boxes([])
    assert out == [] and ndropped == 0
    out, ndropped = drop_container_boxes([{"bbox": [0, 0, 10, 10]}])
    assert len(out) == 1 and ndropped == 0


# ─────────────── merge_boxes_surya_priority: двусторонность ───────────────

def test_merge_rejects_wide_rfdetr_containing_surya():
    """K-DUP-1 ядро: широкий rfdetr-бокс, накрывающий surya-строку,
    НЕ добавляется (прежде проходил — cover_frac(surya→rfdetr) не
    проверялся)."""
    surya = [[100, 100, 400, 140]]
    rfdetr = [[90, 90, 700, 220]]          # содержит surya целиком
    merged, n_added, _ = merge_boxes_surya_priority(surya, rfdetr, 2000)
    assert n_added == 0, "контейнер над surya должен быть отвергнут"
    assert merged == surya


def test_merge_still_adds_new_zone():
    """Регресс: rfdetr в МЁРТВОЙ зоне (пересечение с surya < порогов)
    по-прежнему добавляется — назначение union не сломано."""
    surya = [[100, 100, 400, 140]]
    rfdetr = [[100, 300, 400, 340]]        # новая зона ниже
    merged, n_added, _ = merge_boxes_surya_priority(surya, rfdetr, 2000)
    assert n_added == 1 and len(merged) == 2


def test_merge_rejects_rfdetr_inside_surya():
    """Регресс прежнего направления: rfdetr внутри surya — отвергнут
    (работало и до фикса)."""
    surya = [[100, 100, 700, 220]]
    rfdetr = [[150, 120, 300, 180]]
    merged, n_added, _ = merge_boxes_surya_priority(surya, rfdetr, 2000)
    assert n_added == 0


# ─────────────── боевые данные: карточки 0004-R / 0005-R ─────────────────

def test_battle_0004r_dedup_removes_all_containment_pairs():
    """51 бокс боевой 0004-R (9 containment-пар): после дедупа — 0 пар,
    известные контейнеры-дубли удалены, соседние строки целы."""
    items = [{"bbox": r["bbox"], "src": r["src"]} for r in PAGE_0004R]
    before = _containment_pairs(items)
    assert before >= 8, f"в фикстуре ожидались дубли: {before}"
    out, ndropped = drop_container_boxes(items)
    assert _containment_pairs(out) == 0
    assert ndropped >= 5
    # конкретный боевой случай: #16 (x233-701, rfdetr «Деревни Билдоигде…»)
    # содержит #17 (surya «Деревни») — контейнер удалён, внутренний жив
    boxes_left = [tuple(b["bbox"]) for b in out]
    assert (233, 998, 701, 1074) not in boxes_left, \
        "контейнер #16 должен быть удалён"
    assert (236, 1002, 324, 1037) in boxes_left, \
        "внутренний #17 («Деревни», surya) должен остаться"


def test_battle_0005r_dedup():
    items = [{"bbox": r["bbox"], "src": r["src"]} for r in PAGE_0005R]
    assert _containment_pairs(items) >= 8
    out, ndropped = drop_container_boxes(items)
    assert _containment_pairs(out) == 0
    assert ndropped >= 5


def test_battle_order_coherent_after_dedup():
    """После дедупа порядок group_lines_smart когерентен: 0 Y-инверсий
    на обеих боевых страницах (до фикса: 0004-R порядок в карточке
    содержал инверсии из-за высоких контейнеров в Y-полосах)."""
    for page in (PAGE_0004R, PAGE_0005R):
        items = [{"bbox": r["bbox"]} for r in page]
        W = max(b["bbox"][2] for b in items)
        deduped, _ = drop_container_boxes(items)
        groups, rep = group_lines_smart(
            [b["bbox"] for b in deduped], [0.0] * len(deduped), W, 30.0)
        order_boxes = [deduped[pi]["bbox"]
                       for g in groups for pi in g["parts"]]
        assert _y_inversions(order_boxes) == 0, \
            f"порядок после дедупа содержит инверсии: {page[0]['n']}"
        assert len(order_boxes) == len(deduped), "потеря строк при сортировке"
