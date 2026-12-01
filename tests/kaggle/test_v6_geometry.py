# -*- coding: utf-8 -*-
"""v6.1 P1: синтетические тесты геометрической цепочки reader_kansa.

Проверяются чистые функции (без GPU/детекторов):
  • rot_points — пиксельная сверка знака/направления с PIL.Image.rotate
    (урок фикса №17: координаты обязаны принадлежать своему кадру);
  • estimate_skew — знак угла и выпрямление (P1-2);
  • film_band_trim — тримминг чёрных полос микрофильма и откаты (P1-1);
  • crop_line_quad — отсутствие утечки соседних строк при наклоне (B2);
  • group_lines_smart — порядок чтения таблиц с компенсацией угла (B3),
    колонки и склейка фрагментов (P1-5);
  • disagreement_norm — норм-расхождение и guard len>=4 (P2-1).

Вдохновлено симуляциями внешнего аудита (gen29) и их независимой
репродукцией; здесь те же сценарии, но против боевого кода v6.1.
"""
from __future__ import annotations

import math

import pytest

pytest.importorskip("PIL")
pytest.importorskip("numpy")   # геометрия ридера — numpy есть только в Kaggle-стеке

from PIL import Image, ImageDraw  # noqa: E402

from fsbooks_kaggle.services import reader_kansa as rk  # noqa: E402


def _page_with_bars(w=900, h=1200, n=25, color=(30, 30, 30),
                    bg=(245, 242, 235)) -> Image.Image:
    img = Image.new("RGB", (w, h), bg)
    d = ImageDraw.Draw(img)
    for i in range(n):
        y = 80 + i * ((h - 160) // max(1, n))
        d.rectangle([60, y, w - 60, y + 10], fill=color)
    return img


def _ink_bbox(img: Image.Image) -> tuple[float, float]:
    import numpy as np
    a = np.asarray(img.convert("L"))
    ys, xs = np.nonzero(a < 128)
    return float(xs.mean()), float(ys.mean())


# ─────────────────────────── rot_points (урок №17) ───────────────────────────

@pytest.mark.parametrize("theta", [2.0, -1.5, 3.0])
def test_rot_points_matches_pil_forward(theta):
    """Прямое отображение rot_points(+θ) == фактическому повороту PIL."""
    img = Image.new("RGB", (1200, 1600), (255, 255, 255))
    d = ImageDraw.Draw(img)
    p1 = (830, 615)
    d.rectangle([p1[0] - 4, p1[1] - 4, p1[0] + 4, p1[1] + 4],
                fill=(0, 0, 0))
    rotated = img.rotate(theta, resample=Image.NEAREST,
                         fillcolor=(255, 255, 255))
    p2 = _ink_bbox(rotated)
    fwd = rk.rot_points([p1], theta, img.width / 2.0, img.height / 2.0)[0]
    assert abs(fwd[0] - p2[0]) <= 1.0 and abs(fwd[1] - p2[1]) <= 1.0


@pytest.mark.parametrize("theta", [2.0, -1.5, 3.0])
def test_rot_points_inverse_roundtrip(theta):
    """Обратное отображение (кадр детекции → полный кадр): rot_points(−θ)
    возвращает точку в исходный кадр с субпиксельной точностью."""
    img = Image.new("RGB", (1200, 1600), (255, 255, 255))
    d = ImageDraw.Draw(img)
    p1 = (830, 615)
    d.rectangle([p1[0] - 4, p1[1] - 4, p1[0] + 4, p1[1] + 4],
                fill=(0, 0, 0))
    rotated = img.rotate(theta, resample=Image.NEAREST,
                         fillcolor=(255, 255, 255))
    p2 = _ink_bbox(rotated)
    back = rk.rot_points([p2], -theta,
                         rotated.width / 2.0, rotated.height / 2.0)[0]
    assert abs(back[0] - p1[0]) <= 1.0 and abs(back[1] - p1[1]) <= 1.0


# ─────────────────────────── estimate_skew (P1-2) ───────────────────────────

@pytest.mark.parametrize("pil_deg", [-2.0, -1.0, 1.5, 2.5])
def test_estimate_skew_sign_and_deskew(pil_deg):
    """PIL rotate(−a) наклоняет строки вниз-вправо → оценка +a;
    поворот на оценку выпрямляет (остаток ≈ 0)."""
    img = _page_with_bars()
    tilted = img.rotate(pil_deg, resample=Image.BICUBIC,
                        fillcolor=(245, 242, 235))
    est = rk.estimate_skew(tilted)
    assert est == pytest.approx(-pil_deg, abs=0.3)
    fixed = tilted.rotate(est, resample=Image.BICUBIC,
                          fillcolor=(245, 242, 235))
    assert rk.estimate_skew(fixed) == pytest.approx(0.0, abs=0.3)


def test_estimate_skew_flat_page_near_zero():
    assert abs(rk.estimate_skew(_page_with_bars())) < 0.5


def test_estimate_skew_empty_page():
    img = Image.new("RGB", (800, 1000), (250, 250, 250))
    assert rk.estimate_skew(img) == 0.0


# ─────────────────────────── film_band_trim (P1-1) ───────────────────────────

def _film_page(band_frac=0.12, w=1000, h=1400) -> Image.Image:
    img = _page_with_bars(w=w, h=h)
    d = ImageDraw.Draw(img)
    bw = int(w * band_frac)
    d.rectangle([0, 0, bw, h], fill=(5, 5, 5))
    d.rectangle([w - bw, 0, w, h], fill=(5, 5, 5))
    return img


def test_film_band_trim_cuts_bands():
    img = _film_page(band_frac=0.12)
    box = rk.film_band_trim(img)
    assert box is not None
    l, t, r, b = box
    assert l <= 0.12 * img.width + 6 and l >= 0.10 * img.width
    assert r >= 0.88 * img.width - 6
    assert (r - l) <= img.width * 0.81      # не больше лимита


def test_film_band_trim_clean_page_none():
    assert rk.film_band_trim(_page_with_bars()) is None


def test_film_band_trim_dark_page_none():
    """Тёмная страница (бумага < 100) — откат, не тримим."""
    img = Image.new("RGB", (800, 1000), (40, 40, 40))
    assert rk.film_band_trim(img) is None


def test_film_band_trim_oversized_bands_none():
    """Полосы > 20% с каждой стороны — подозрительно, откат."""
    assert rk.film_band_trim(_film_page(band_frac=0.18)) is None


# ─────────────────────────── crop_line_quad (P1-3, B2) ──────────────────────

def _tilted_two_lines(deg=3.0, w=1000, h=400, gap=44):
    """Страница с ДВУМЯ строками (текст-полосы), наклонённая на deg
    против часовой (строки уходят вниз вправо на +deg)."""
    img = Image.new("RGB", (w, h), (250, 250, 250))
    d = ImageDraw.Draw(img)
    y1c, y2c = h // 2 - gap, h // 2 + gap
    d.rectangle([100, y1c - 8, w - 100, y1c + 8], fill=(20, 20, 20))
    d.rectangle([100, y2c - 8, w - 100, y2c + 8], fill=(20, 20, 20))
    return img.rotate(-deg, resample=Image.BICUBIC,
                      fillcolor=(250, 250, 250)), (y1c, y2c)


def _quad_for_line(img, deg, yc, w, h):
    """Квад наклонённой строки (её центр y=yc в неповернутом кадре)."""
    t = math.tan(math.radians(deg))
    half = 10.0
    xs = (110.0, w - 110.0)
    top = [(x, yc - half + t * (x - w / 2)) for x in xs]
    bot = [(x, yc + half + t * (x - w / 2)) for x in xs]
    return [top[0], top[1], bot[1], bot[0]]


def test_crop_line_quad_no_neighbor_leakage():
    """B2: при наклоне 3° осевой кроп цепляет соседнюю строку,
    квадо-кроп с маской — нет."""
    deg = 3.0
    img, (y1c, y2c) = _tilted_two_lines(deg=deg)
    w, h = img.size
    quad = _quad_for_line(img, deg, y1c, w, h)
    crop = rk.crop_line_quad(img, [quad], 0.10, 0.02)
    assert crop is not None

    import numpy as np
    a = np.asarray(crop.convert("L"))
    H = a.shape[0]
    # чернила в верхних/нижних 25% кропа = утечка соседа
    dark_top = int((a[: H // 4] < 100).sum())
    dark_bot = int((a[3 * H // 4:] < 100).sum())
    # осевой кроп той же строки — для сравнения
    axis = rk.crop_lines(img, [[110, y1c - 12, w - 110, y1c + 12]],
                         1.0, 1.0, 0.10, 0.02)[0]
    aa = np.asarray(axis.convert("L"))
    AH = aa.shape[0]
    axis_dark_top = int((aa[: AH // 4] < 100).sum())
    axis_dark_bot = int((aa[3 * AH // 4:] < 100).sum())
    assert dark_top + dark_bot < 50           # маска почти без утечки
    assert axis_dark_top + axis_dark_bot > dark_top + dark_bot + 200


def test_crop_line_quad_returns_crop_for_straight_line():
    img, (y1c, _y2c) = _tilted_two_lines(deg=0.0)
    w, h = img.size
    quad = _quad_for_line(img, 0.0, y1c, w, h)
    crop = rk.crop_line_quad(img, [quad], 0.10, 0.02)
    assert crop is not None and crop.size[0] > 100


def test_crop_line_quad_degenerate_none():
    quad = [(0.0, 0.0), (2.0, 0.0), (2.0, 1.0), (0.0, 1.0)]
    img = Image.new("RGB", (100, 100), (255, 255, 255))
    assert rk.crop_line_quad(img, [quad], 0.1, 0.02) is None


# ─────────────────────────── group_lines_smart (P1-5, B3) ────────────────────

def _table_boxes(n_rows=15, n_cols=3, w=1700, row_h=44, col_w=None,
                 tilt_deg=-1.8, med_h=30.0):
    """Таблица n_rows×n_cols с наклоном tilt_deg: боксы ячеек.
    Зазоры между колонками ~100px — больше боевого порога v5
    _split_by_columns max(40, 4.5%·W, 2·med_h) = 76.5px при W=1700."""
    import math
    t = math.tan(math.radians(tilt_deg))
    if col_w is None:
        col_w = [(0.02, 0.30), (0.36, 0.64), (0.70, 0.98)]
    boxes, texts = [], []
    for r in range(n_rows):
        yc = 60.0 + r * row_h
        for ci, (fx, tx) in enumerate(col_w):
            x1, x2 = fx * w, tx * w
            y1 = yc - med_h / 2 + t * ((x1 + x2) / 2 - w / 2)
            y2 = y1 + med_h
            boxes.append([x1, y1, x2, y2])
            texts.append(f"r{r}c{ci}")
    return boxes, texts


def test_group_lines_smart_restores_table_order():
    """B3 (E2E аудита): сортировка (y1,x1) рвёт 15/15 строк таблицы
    с наклоном −1,8°; Y-полосы с компенсацией угла восстанавливают
    порядок «строка за строкой, слева направо»."""
    boxes, texts = _table_boxes()
    # старый порядок
    plain = sorted(range(len(boxes)),
                   key=lambda i: (boxes[i][1], boxes[i][0]))
    plain_seq = [texts[i] for i in plain]
    row0_plain = [s for s in plain_seq if s.startswith("r0")]
    assert row0_plain != ["r0c0", "r0c1", "r0c2"]   # старый порядок рвёт
    # умный порядок (углы ~ tilt у всех строк)
    angles = [-1.8] * len(boxes)
    groups, rep = rk.group_lines_smart(boxes, angles, 1700.0, 30.0)
    seq = []
    for g in groups:
        for pi in g["parts"]:
            seq.append(texts[pi])
    assert len(seq) == len(boxes)
    expected = [f"r{r}c{c}" for r in range(15) for c in range(3)]
    assert seq == expected                          # восстановлен полностью
    assert rep["bands"] == 15
    assert rep["columns_max"] >= 2


def test_group_lines_smart_columns_not_merged():
    """Колонки (большой разрыв) не склеиваются, фрагменты одной
    колонки (малый зазор) — склеиваются при merge_gap_k=0.9."""
    # одна полоса: два фрагмента одной строки с зазором 15px (склейка)
    # и колонка через разрыв 300px (НЕ склейка)
    boxes = [
        [100, 100, 300, 130],     # фрагмент 1
        [315, 102, 500, 132],     # фрагмент 2 (зазор 15 → merge)
        [800, 101, 1200, 131],    # колонка 2 (разрыв 300 → отдельно)
    ]
    groups, rep = rk.group_lines_smart(boxes, [0.0] * 3, 1200.0, 30.0)
    assert len(groups) == 2                       # 1 склейка + 1 колонка
    assert rep["merged"] == 1
    assert groups[0]["parts"] == [0, 1]
    assert groups[1]["parts"] == [2]
    assert rep["columns_max"] == 2


def test_group_lines_smart_merge_disabled():
    """merge_gap_k=None (прод-дефолт v6.1): склейки нет вообще —
    состав строк не меняется (гейт (а) на дампах это закрепляет)."""
    boxes = [
        [100, 100, 300, 130],
        [315, 102, 500, 132],
        [800, 101, 1200, 131],
    ]
    groups, rep = rk.group_lines_smart(boxes, [0.0] * 3, 1200.0, 30.0,
                                       merge_gap_k=None)
    assert rep["merged"] == 0
    assert len(groups) == 3


def test_group_lines_smart_few_lines_plain():
    groups, rep = rk.group_lines_smart(
        [[0, 0, 10, 10], [0, 20, 10, 30]], [0.0, 0.0], 100.0, 30.0)
    assert rep["order"] == "plain"
    assert [g["parts"] for g in groups] == [[0], [1]]


def test_group_lines_smart_empty():
    groups, rep = rk.group_lines_smart([], [], 100.0, 30.0)
    assert groups == [] and rep["bands"] == 0


# ─────────────────────────── disagreement_norm (P2-1, B4) ────────────────────

def test_disagreement_norm_archaic_zero():
    assert rk.disagreement_norm("45 летъ", "45 лѣтъ") == pytest.approx(0.0)


def test_disagreement_norm_short_guard():
    """Guard len>=4: короткие пары не сравниваются (None)."""
    assert rk.disagreement_norm("20", "N") is None
    assert rk.disagreement_norm("из", "nan") is None


def test_disagreement_norm_real_divergence_still_flagged():
    d = rk.disagreement_norm("Михаилъ", "Апхаилъ")
    assert d is not None and d > 0.30


def test_disagreement_norm_son_jakov_reduced():
    """'сын Яков'/'сынъ Іаковъ': 0.364 (сырой) → ≤ 0.25 (норм)."""
    raw = rk.disagreement("сын Яков", "сынъ Іаковъ")
    norm = rk.disagreement_norm("сын Яков", "сынъ Іаковъ")
    assert norm is not None and norm < raw
    assert norm <= 0.25
