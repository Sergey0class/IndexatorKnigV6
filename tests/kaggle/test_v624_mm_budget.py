# -*- coding: utf-8 -*-
"""v6.2.4 (K-MM-001): видео-бюджет vLLM душил KV-кэш на T4.

Прогон 2026-11-14/15 (T4 ×2, Qwen3-VL-4B, vLLM 0.11.1): движок поднялся
с limit_mm_per_prompt={"image": 1} — модальность video НЕ указана, и
vLLM выставил ей дефолтный лимит 999 (config/multimodal.py: «Defaults
to 999 for each modality»), после чего застолбил под дамми-видео бюджет
encoder-кэша 151 250 ток. (~4 ГБ из 14,5 ГБ): KV-кэш 4 144 токена,
контекст 4096, параллелизм 1 («Maximum concurrency … 1.01x»). Следствие:
«ответ VLM обрезан/битый … кусок разбит на 2 части» на 13 из 16
контентных страниц и 147 с/стр на этапе VLM (93% времени книги).

Фикс v6.2.4:
  1) kwargs движка: {"image": 1, "video": 0} — видео исключается из
     расчёта бюджета (multimodal/registry.py:172-175: в dummy-
     профилирование идут только модальности с limit > 0);
  2) FP16_LADDER: у 4B первой ступенью снова 8192 (освободившиеся ~4 ГБ
     уходят в KV ≈ 22–25k токенов), 4096 — запасная ступень;
  3) vllm_ok.json: метка kv="mm-v2" — записи ДО фикса несут контекст
     4096 и по правилам лестницы встают ПЕРВЫМИ, молча возвращая
     обрезку на существующем /kaggle/working.

Сверено с исходниками wheel vllm==0.11.1: BaseDummyOptions.count =
Field(999, ge=0) — ноль допустим.
"""
from fsbooks_kaggle.services import structurer


def test_llm_kwargs_disables_video_budget(monkeypatch):
    """Базовый вариант kwargs обязан выключать видео-модальность.

    {"image": 1} без video = видео с дефолтным лимитом 999 в
    профилировании = 151 250 ток. бюджета под несуществующие видео.
    """
    monkeypatch.delenv("FSBOOKS_ASSETS", raising=False)
    structurer.V = {"max_num_seqs": 2}
    variants = structurer._llm_kwargs(
        "Qwen/Qwen3-VL-4B-Instruct", None, 8192, 0.9)
    assert variants
    assert variants[0]["limit_mm_per_prompt"] == {"image": 1, "video": 0}
    # запасные варианты (совместимость vLLM) ключ снимают ЦЕЛИКОМ,
    # а не возвращают видео-бюджет
    for kw in variants[1:]:
        assert "limit_mm_per_prompt" not in kw


def test_fp16_ladder_4b_8192_first():
    """У 4B первая ступень контекста — 8192, запасная — 4096."""
    lens = dict(structurer.FP16_LADDER)
    assert lens["Qwen/Qwen3-VL-4B-Instruct"] == (8192, 4096)
    assert lens["Qwen/Qwen3-VL-4B-Instruct"][0] == 8192


def test_build_candidates_sm75_4b_ladder():
    """Лестница на T4: 4B@8192 первой пробой, 4B@4096 — запасной."""
    out = structurer.build_candidates(
        "Qwen/Qwen3-VL-4B-Instruct", [], 8192, 75, None)
    assert [c[2] for c in out][:2] == [8192, 4096]
    assert all(c[0] == "Qwen/Qwen3-VL-4B-Instruct" for c in out[:2])


def test_ok_cache_entry_valid_requires_marker():
    """Кэш vllm_ok.json действителен только с меткой kv="mm-v2"."""
    # запись в формате v6.2.3 (без метки) — задушенный контекст 4096
    stale = {"model": "Qwen/Qwen3-VL-4B-Instruct", "quant": "auto",
             "max_len": 4096, "cap": 75, "label": "кэш: fp16"}
    assert structurer._ok_cache_entry_valid(stale) is False
    # запись v6.2.4 — поднята с video:0
    fresh = dict(stale, max_len=8192, kv="mm-v2")
    assert structurer._ok_cache_entry_valid(fresh) is True
    # мусор не валит проверку
    assert structurer._ok_cache_entry_valid(None) is False
    assert structurer._ok_cache_entry_valid("oops") is False
    assert structurer._ok_cache_entry_valid({}) is False


def test_build_candidates_marked_cache_still_first():
    """Помеченная запись кэша по-прежнему занимает первое место
    (положительный путь переиспользования не сломан фиксом)."""
    cached = {"model": "Qwen/Qwen3-VL-4B-Instruct", "quant": "auto",
              "max_len": 8192, "cap": 75, "label": "кэш: fp16",
              "kv": "mm-v2"}
    out = structurer.build_candidates(
        "Qwen/Qwen3-VL-4B-Instruct", [], 8192, 75, cached)
    assert out[0][0] == cached["model"]
    assert out[0][2] == 8192
