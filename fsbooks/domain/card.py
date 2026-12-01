"""Карточка индексации: единый объект для v1 / v2.1 / v3.

Решает CHAR-FIND-1..3 (см. TASKS_4):
  - isinstance-проверки структуры ВЫПОЛНЯЮТСЯ до извлечения данных;
  - пустой page_id не роняет парсер — добавляет диагностику в error;
  - extract_json — та же семантика, что app/indexer.py::parse_model_json.

Эвристика версий: schema_version, при отсутствии — наличие data.raw_lines.

Все модели permissive (extra="allow"): новые поля из ноутбука не ломают приём.
"""
from __future__ import annotations

import json
import re
from typing import Any

from pydantic import BaseModel, ConfigDict, Field


class BadJSON(ValueError):
    """В ответе модели нет JSON-объекта или он не парсится."""


class CardParseError(ValueError):
    """Карточка не соответствует схеме (не dict, битый JSON и т.п.)."""


# ─────────────────────────── Модели данных ────────────────────────────

class RawLine(BaseModel):
    """Строка HTR «как написано» + уверенности + bbox."""
    model_config = ConfigDict(extra="allow")
    n: int = 0
    text: str = ""
    text_b: str = ""                        # второе чтение (Reader B)
    conf: float | None = None
    conf_b: float | None = None
    disagreement: float | None = None
    bbox: list[float] | None = None         # абсолютные пиксели
    bbox_norm: list[float] | None = None    # [0..1]
    seg_source: str = ""                    # east | hpp | east+hpp
    flag: bool = False
    flag_reasons: list[str] = Field(default_factory=list)


class PersonV1(BaseModel):
    """Человек из v1-карточки (только Ф/И/О)."""
    model_config = ConfigDict(extra="allow")
    f: str = ""
    i: str = ""
    o: str = ""


class Person2(BaseModel):
    """Человек внутри записи v2.1/v3."""
    model_config = ConfigDict(extra="allow")
    f: str = ""
    i: str = ""
    o: str = ""
    age: int | None = None
    age_prev: int | None = None
    relation: str = ""
    role: str = ""
    source_lines: list[int] = Field(default_factory=list)
    notes: str = ""
    # POLICY-CHANGE-4: флаг вычисляет use-case; None = старая
    # эвристика репозитория ("not src"), True/False = явно.
    flag: bool | None = None


class Record(BaseModel):
    """Запись: семья/двор/событие."""
    model_config = ConfigDict(extra="allow")
    n: int = 0
    household_no: str = ""
    settlement: str = ""
    event_type: str = ""
    date: str = ""
    source_lines: list[int] = Field(default_factory=list)
    persons: list[Person2] = Field(default_factory=list)
    # POLICY-CHANGE-4: флаг вычисляет use-case (из line_decisions).
    flag: bool = False


class Meta(BaseModel):
    model_config = ConfigDict(extra="allow")
    mode: str = ""
    doc_type: str = ""
    unit: str = ""
    models: dict = Field(default_factory=dict)
    htr: dict = Field(default_factory=dict)
    vlm: dict = Field(default_factory=dict)
    page_quality: dict = Field(default_factory=dict)


class Review(BaseModel):
    model_config = ConfigDict(extra="allow")
    flagged_lines: list[int] = Field(default_factory=list)
    page_flag: bool = False
    reasons: dict[str, list[str]] = Field(default_factory=dict)
    vlm_notes: list[str] = Field(default_factory=list)


class CardData(BaseModel):
    """Содержимое карточки (унифицировано для v1/v2.1/v3)."""
    model_config = ConfigDict(extra="allow")
    transcription: str = ""
    persons: list[PersonV1] = Field(default_factory=list)
    settlements: list[str] = Field(default_factory=list)
    uezdy: list[str] = Field(default_factory=list)
    gubernii: list[str] = Field(default_factory=list)
    years: list[int] = Field(default_factory=list)
    raw_lines: list[RawLine] = Field(default_factory=list)
    records: list[Record] = Field(default_factory=list)
    meta: Meta = Field(default_factory=Meta)
    review: Review = Field(default_factory=Review)


class Card(BaseModel):
    """Результат parse_card: единый для всех версий."""
    model_config = ConfigDict(extra="allow")
    page_id: str = ""
    book: str = ""
    ok: bool = False
    error: str = ""
    ts: str = ""
    model: str = ""
    duration_s: float = 0.0
    schema_version: str = "1"
    image_sha256: str = ""                  # только v3
    data: CardData = Field(default_factory=CardData)
    raw: dict = Field(default_factory=dict, exclude=True)


# ──────────────────────────── Парсеры ─────────────────────────────────

def _str_list_safe(v: Any) -> list[str]:
    out: list[str] = []
    if isinstance(v, list):
        for x in v:
            if x is None:
                continue
            s = str(x).strip()
            if s:
                out.append(s)
    return out


def _int_list_safe(v: Any) -> list[int]:
    out: list[int] = []
    if isinstance(v, list):
        for x in v:
            if isinstance(x, bool):
                continue
            try:
                out.append(int(x))
            except (TypeError, ValueError):
                pass
    return out


def _data_dict(raw: dict) -> dict:
    d = raw.get("data")
    return d if isinstance(d, dict) else {}


def _base_card(raw: dict, schema_version: str, data: CardData) -> Card:
    return Card(
        page_id=str(raw.get("page_id") or "").strip(),
        book=str(raw.get("book") or ""),
        # FIX-10 (аудит 2026-11-07): раньше bool("false")/bool("0") -> True;
        # строки из чужих карточек не должны превращаться в ok=True
        ok=raw.get("ok") is True or raw.get("ok") == 1,
        error=str(raw.get("error") or ""),
        ts=str(raw.get("ts") or ""),
        model=str(raw.get("model") or ""),
        duration_s=float(raw.get("duration_s") or 0.0),
        schema_version=schema_version,
        image_sha256=str(raw.get("image_sha256") or ""),
        data=data,
        raw=raw,
    )


def parse_card_v1(raw: dict) -> Card:
    d = _data_dict(raw)
    data = CardData(
        transcription=str(d.get("transcription") or ""),
        persons=[PersonV1(**p) for p in (d.get("persons") or [])
                 if isinstance(p, dict)],
        settlements=_str_list_safe(d.get("settlements")),
        uezdy=_str_list_safe(d.get("uezdy")),
        gubernii=_str_list_safe(d.get("gubernii")),
        years=_int_list_safe(d.get("years")),
    )
    return _base_card(raw, "1", data)


def parse_card_v21(raw: dict) -> Card:
    d = _data_dict(raw)
    raw_lines = [RawLine(**ln) for ln in (d.get("raw_lines") or [])
                 if isinstance(ln, dict)]
    records = [Record(**r) for r in (d.get("records") or [])
               if isinstance(r, dict)]
    meta_raw = d.get("meta") if isinstance(d.get("meta"), dict) else {}
    review_raw = d.get("review") if isinstance(d.get("review"), dict) else {}
    data = CardData(
        transcription=str(d.get("transcription") or ""),
        persons=[PersonV1(**p) for p in (d.get("persons") or [])
                 if isinstance(p, dict)],
        settlements=_str_list_safe(d.get("settlements")),
        uezdy=_str_list_safe(d.get("uezdy")),
        gubernii=_str_list_safe(d.get("gubernii")),
        years=_int_list_safe(d.get("years")),
        raw_lines=raw_lines,
        records=records,
        meta=Meta(**meta_raw),
        review=Review(**review_raw),
    )
    return _base_card(raw, "2.1", data)


def parse_card_v3(raw: dict) -> Card:
    card = parse_card_v21(raw)
    return card.model_copy(update={
        "schema_version": "3",
        "image_sha256": str(raw.get("image_sha256") or ""),
    })


def parse_card(raw: Any) -> Card:
    """Единая точка: dict -> Card по schema_version (эвристика raw_lines)."""
    if not isinstance(raw, dict):
        raise CardParseError(
            f"карточка должна быть dict, получено {type(raw).__name__}")

    version = str(raw.get("schema_version") or "").strip()
    if version == "3":
        card = parse_card_v3(raw)
    elif version == "2.1":
        card = parse_card_v21(raw)
    elif version == "1":
        card = parse_card_v1(raw)
    else:
        d = _data_dict(raw)
        if isinstance(d.get("raw_lines"), list):
            card = parse_card_v21(raw)
        else:
            card = parse_card_v1(raw)

    if not card.page_id and not card.error:
        card = card.model_copy(update={
            "error": "нет page_id (поле пустое или отсутствует)",
        })
    return card


# ──────────────────────── extract_json (from v1) ──────────────────────

def extract_json(text: str) -> dict:
    """Достать JSON-объект из ответа модели v1 (fences / chatter вокруг).

    Поведение 1:1 с app/indexer.py::parse_model_json (characterization
    tests/unit/test_parse_model_json.py). Ранний отказ при отсутствии '{'
    сохраняется (CHAR-FIND-2).
    """
    t = (text or "").strip()
    t = re.sub(r"^```(?:json)?\s*", "", t)
    t = re.sub(r"\s*```$", "", t)
    start, end = t.find("{"), t.rfind("}")
    if start < 0 or end <= start:
        raise BadJSON("в ответе нет JSON-объекта")
    try:
        data = json.loads(t[start:end + 1])
    except Exception as e:
        raise BadJSON(f"JSON не парсится: {e}") from e
    if not isinstance(data, dict):
        raise BadJSON("JSON не объект")  # pragma: no cover  # CHAR-FIND-2: dead (extract {..} -> dict)
    return data