# -*- coding: utf-8 -*-
"""v6.2.0 (аудит 2026-11-15): K-CTX-001 — переполнение контекста VLM.

Боевой архив (index.zip, 69 карточек): 30 страниц (43%) с vlm.ok=False —
все с одной причиной (vlm.log ×30, reader/vlm):
    ValueError: The decoder prompt (length 4097..4745) is longer than
    the maximum model length of 4096.
Qwen3-VL-4B на T4 поднимается с max_model_len=4096; промпт = картинка
(~2000 vision-токенов при 1536px) + строки страницы + инструкции. У
плотных страниц сумма превышает 4096 — vLLM отклоняет ЗАПРОС ЦЕЛИКОМ,
страница остаётся без записей (VLM недоступен → persons/search страдают).

Существующее чанкование (>65 строк) не лечит: страницы по 26–60 строк
текста тоже переполняли контекст.

Фикс: переполнение ловится и страница РЕЖЕТСЯ на части (кроп картинки
уменьшает и vision-токены, и текст), каждая часть — отдельный запрос
VLM; записи сливаются с дедупом по source_lines и сквозной
 перенумерацией (логика BUG-01). Если резать больше некуда — честный
ok=False с причиной.
"""
from __future__ import annotations

import base64
from io import BytesIO

import pytest
from PIL import Image


@pytest.fixture()
def st(monkeypatch):
    from fsbooks_kaggle.services import structurer
    monkeypatch.delenv("VLM_DISABLE", raising=False)
    structurer.STATE.ok = True
    structurer.STATE.ready = True
    structurer.STATE.error = ""
    structurer.STATE.model = "Qwen/Qwen3-VL-4B-Instruct"
    structurer.STATE.max_len = 4096
    return structurer


def _img_b64(w=800, h=1200) -> str:
    buf = BytesIO()
    Image.new("RGB", (w, h), (250, 250, 250)).save(buf, "JPEG", quality=85)
    return base64.b64encode(buf.getvalue()).decode()


def _lines(n: int) -> list[dict]:
    out = []
    for i in range(1, n + 1):
        out.append({
            "n": i, "text": f"строка номер {i} Савельевъ Иванъ",
            "conf": 0.9, "conf_b": 0.9, "disagreement": 0.0,
            "bbox_norm": [0.1, (i - 1) / n, 0.9, i / n],
            "flag": False, "flag_reasons": [],
        })
    return out


_CTX_ERR = ("ValueError: The decoder prompt (length 4165) is longer than "
            "the maximum model length of 4096. Make sure that "
            "`max_model_len` is no smaller than the number of text tokens "
            "plus multimodal tokens.")


# ─────────────────── распознавание ошибки контекста ──────────────────────

def test_is_ctx_overflow_matches_vllm_error(st):
    """Паттерн ловит живую ошибку vLLM (по тексту vlm.log) и не ловит
    посторонние ValueError."""
    assert st._is_ctx_overflow(ValueError(_CTX_ERR))
    assert st._is_ctx_overflow(ValueError(
        "The decoder prompt (length 4745) is longer than the maximum "
        "model length of 4096"))
    assert not st._is_ctx_overflow(ValueError("records — не список"))
    assert not st._is_ctx_overflow(RuntimeError(_CTX_ERR))


def test_chat_converts_ctx_overflow(st, monkeypatch):
    """_chat конвертирует ValueError vLLM в _CtxOverflow (маркер для
    чанкования); прочие ValueError проходят как были."""
    class _Boom:
        def chat(self, *a, **kw):
            raise ValueError(_CTX_ERR)

    monkeypatch.setattr(st, "LLM", _Boom())
    with pytest.raises(st._CtxOverflow):
        st._chat([{"role": "user", "content": "x"}], None)

    class _Boom2:
        def chat(self, *a, **kw):
            raise ValueError("другая ошибка")

    monkeypatch.setattr(st, "LLM", _Boom2())
    with pytest.raises(ValueError) as ei:
        st._chat([{"role": "user", "content": "x"}], None)
    assert not isinstance(ei.value, st._CtxOverflow)


# ─────────────────── адаптивное чанкование по переполнению ────────────────

def _records_json(lines_chunk: list[dict]) -> dict:
    """«Ответ VLM» на кусок страницы: одна запись на каждые 2 строки."""
    recs = []
    for i in range(0, len(lines_chunk), 2):
        pair = lines_chunk[i:i + 2]
        recs.append({
            "n": len(recs) + 1,
            "source_lines": [ln["n"] for ln in pair],
            "persons": [{"f": "Савельевъ", "i": "Иванъ",
                         "source_lines": [pair[0]["n"]]}],
        })
    return {"records": recs}


def test_structure_recovers_from_ctx_overflow(st, monkeypatch):
    """ВОСПРОИЗВЕДЕНИЕ+ФИКС: страница 40 строк; «движок» отклоняет
    запрос целиком (переполнение), но принимает половинки. До фикса —
    ok=False/записей нет; после — записи всей страницы, перенумерованы,
    пометка о разбиении в vlm_notes.

    v6.2.2 (K-BAT-1): половины сплита идут БАТЧЕМ (_generate_batch),
    а не по одному — мок.batch возвращает заглушки-генерации (их
    забирает fake _generate_records с pregen и игнорирует).
    """
    calls: list[int] = []

    def fake_generate_records(doc_type, profile, lines, image_b64,
                              pregen=None):
        calls.append(len(lines))
        if len(lines) > 25:                       # целиком — не влезает
            raise ValueError(_CTX_ERR)
        return _records_json(lines), "guided_decoding", ""

    batch_sizes: list[int] = []

    def fake_batch(reqs):
        batch_sizes.append(len(reqs))
        return [("", None, "stop", 800)] * len(reqs)

    monkeypatch.setattr(st, "_generate_records", fake_generate_records)
    monkeypatch.setattr(st, "_generate_batch", fake_batch)
    body = st.StructureIn(image_b64=_img_b64(), doc_type="исповедка",
                          profile={"unit": "семья", "fields": ["f", "i"]},
                          lines=_lines(40), mode="htr+vlm")
    out = st._structure_locked(body, 0.0)
    assert out["ok"] is True, out
    # первый запрос ушёл ЦЕЛОЙ страницей (40 строк) и был отклонён —
    # с этого и начинается «восстановление из переполнения»; затем куски
    # влезли (половинки ≤ 25). Прим.: исходный ассерт max(calls) <= 25
    # противоречил собственному док-ству теста («полный запрос отклонён»):
    # отклонённый полный запрос — это тоже вызов, 40 строк.
    assert calls[0] == 40, "первый запрос должен пойти целой страницей"
    assert max(calls[1:]) <= 25 and len(calls) >= 3, calls
    # v6.2.2: обе половины ушли ОДНИМ батчем (не двумя вызовами)
    assert batch_sizes == [2], batch_sizes
    # все 40 строк покрыты записями (каждая 2-я → 20 записей)
    assert len(out["records"]) == 20, len(out["records"])
    # сквозная перенумерация 1..N (BUG-01: дубли rec_n недопустимы)
    assert [r["n"] for r in out["records"]] == list(range(1, 21))
    # каждая запись ссылается на свои строки глобальной нумерации
    seen = sorted(n for r in out["records"] for n in r["source_lines"])
    assert seen == list(range(1, 41))
    # vlm_notes объясняют, что страница разбита из-за контекста
    assert any("переполнение контекста" in n or "разбит" in n
               for n in out["vlm_notes"]), out["vlm_notes"]


def test_structure_gives_up_when_split_exhausted(st, monkeypatch):
    """Переполнение не лечится резанием (даже 10 строк не лезут):
    честный ok=False с причиной — но НЕ «structure failed» впустую."""
    monkeypatch.setattr(st, "_generate_records",
                        lambda *a, **kw: (_ for _ in ()).throw(
                            ValueError(_CTX_ERR)))
    monkeypatch.setattr(st, "_generate_batch",
                        lambda reqs: [("", None, "stop", 800)] * len(reqs))
    body = st.StructureIn(image_b64=_img_b64(), doc_type="исповедка",
                          profile={}, lines=_lines(40), mode="htr+vlm")
    out = st._structure_locked(body, 0.0)
    assert out["ok"] is False
    assert "контекст" in out["error"], out["error"]
    assert out["records"] == []


def test_big_page_chunking_still_uses_crop(st, monkeypatch):
    """Регресс существующего пути: >65 строк — чанки по-прежнему,
    кроп картинки вызывается (v6.1 P2-5 не сломан адаптивом).

    Сравниваем РАЗМЕРЫ декодированных кропов: первые байты JPEG
    (заголовок JFIF) у двух кропов с одинаковым качеством идентичны —
    b64-префиксы [:16] совпадали бы всегда, вопреки намерению проверки.
    """
    crops: list[tuple[int, int]] = []

    def fake_generate_records(doc_type, profile, lines, image_b64):
        img = Image.open(BytesIO(base64.b64decode(image_b64)))
        crops.append(img.size)
        return _records_json(lines), "guided_decoding", ""

    monkeypatch.setattr(st, "_generate_records", fake_generate_records)
    lines = _lines(80)
    body = st.StructureIn(image_b64=_img_b64(), doc_type="исповедка",
                          profile={}, lines=lines, mode="htr+vlm")
    out = st._structure_locked(body, 0.0)
    assert out["ok"] is True
    assert len(crops) == 2, "плотная страница не разбита на 2 чанка"
    assert crops[0] != crops[1], \
        f"чанки должны идти с разными кропами (высоты): {crops}"


# ─────────────── шлюз: карточка при недоступном VLM (сеть) ────────────────

def test_assemble_notes_ctx_overflow():
    """Совместимость с шлюзом: ok=False от /structure (в т.ч. контекст) —
    карточка собирается, vlm_notes объясняют, записи пусты (как сегодня)."""
    from fsbooks_kaggle.gateway.assemble import assemble

    draft = {"lines": _lines(10), "meta": {}}
    struct = {"ok": False, "error": _CTX_ERR[:200], "records": [],
              "vlm_notes": []}
    item = {"page_id": "5", "book": "B", "doc_type": "исповедка",
            "profile": {}}
    card = assemble(item, draft, struct, "htr+vlm", 0.0, profiles={})
    assert card["ok"] is True            # HTR-часть страницы жива
    assert card["data"]["records"] == []
    assert card["data"]["meta"]["vlm"]["ok"] is False
    assert "VLM недоступен" in card["data"]["review"]["vlm_notes"][0]
