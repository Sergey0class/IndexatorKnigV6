# -*- coding: utf-8 -*-
"""Сборка карточки v3 из draft (reader) + struct (VLM).

1:1 из kaggle_htr_v2_1_fix2.ipynb (ячейка 8, `assemble`). Чистые функции,
без FastAPI. Тесты — tests/kaggle/test_assemble.py.
"""
from __future__ import annotations

import re
import time
from datetime import datetime

YEAR_RE = re.compile(r"\b(1[6-9]\d{2}|20[0-4]\d)\b")

# K-BUG-009: добавлены формы «деревень/сельцо/селище/местечко/займище/починка/выселок»
SETTLE_RE = re.compile(
    r"(?:деревн[аяиюе]|деревень|сел[оа]|сельц[оа]|селищ[еа]|починок|починка|"
    r"починку|выселки|выселок|слобод[аы]|пригород|погост|зимовье|деревушка|"
    r"урочище|местечк[оа]|займищ[еа])\s+"
    r"[А-ЯЁѢІѲа-яёѣіѳ][А-ЯЁѢІѲа-яёѣіѳ\- ]{2,}",
    re.IGNORECASE)


def safe_name(pid: str) -> str:
    """Безопасное имя файла карточки (без слэшей/пробелов)."""
    s = re.sub(r"[^A-Za-z0-9._-]", "_", str(pid or "").strip()) or "page"
    return s[:120]


# v6.1 (P0-3, аудит A3): «голый дефолт» бекенда — unit=запись, fields
# [f,i,o,settlement], БЕЗ инструкции — это отсутствие профиля, а не
# осознанный выбор: такой override НЕ должен вытирать специализированный
# профиль шлюза (исповедка/метрика/ревизия с их инструкциями для VLM).
# Обогащённый override (своя instruction ИЛИ fields ≠ дефолтных) —
# по-прежнему побеждает.
_BARE_DEFAULT_FIELDS = ["f", "i", "o", "settlement"]


def profile_for(doc_type: str, override: dict,
                profiles: dict | None = None) -> dict:
    """Профиль: обогащённый override (от клиента) > profiles[doc_type] >
    profiles['default']. Голый дефолт не вытирает встроенный профиль
    (P0-3: раньше [f,i,o,settlement] без инструкции с бекенда убивал
    профиль исповедки на шлюзе — инструкция до VLM не доходила)."""
    prof = profiles or {}
    built_in = prof.get(doc_type or "") or prof.get("default") or {}
    if override:
        has_instruction = bool(override.get("instruction"))
        fields = override.get("fields")
        enriched = has_instruction or (
            fields and list(fields) != _BARE_DEFAULT_FIELDS)
        if enriched:
            out = dict(override)
            if not out.get("unit") and built_in.get("unit"):
                out["unit"] = built_in["unit"]
            return out
    return built_in


def assemble(item: dict, draft: dict, struct: dict | None, mode: str,
             t0: float, *, profiles: dict | None = None) -> dict:
    """Собрать карточку v3 (совместима с v2.1)."""
    lines = draft.get("lines") or []
    transcription = "\n".join(str(l.get("text", "")) for l in lines)

    records: list[dict] = []
    vlm_notes: list[str] = []
    vlm_ok = False
    if mode == "htr+vlm":
        if struct and struct.get("ok"):
            records = struct.get("records") or []
            vlm_notes = list(struct.get("vlm_notes") or [])
            vlm_ok = True
        else:
            vlm_notes = [
                "VLM недоступен: " + str((struct or {}).get("error", ""))[:200]]

    # v1-совместимые списки (K-BUG-008: без дедупликации по (f,i,o))
    persons: list[dict] = []
    for r in records:
        for p in r.get("persons") or []:
            key = (str(p.get("f") or ""), str(p.get("i") or ""),
                   str(p.get("o") or ""))
            if any(key):
                persons.append({"f": key[0], "i": key[1], "o": key[2]})

    settlements: list[str] = []
    for r in records:
        s = str(r.get("settlement") or "").strip()
        if s and s not in settlements:
            settlements.append(s)
    if not settlements:  # честный HTR-источник, без VLM
        for l in lines:
            for m in SETTLE_RE.finditer(str(l.get("text", ""))):
                s = m.group(0).strip()
                if s not in settlements:
                    settlements.append(s)

    years = sorted({int(m.group(1)) for l in lines
                    for m in YEAR_RE.finditer(str(l.get("text", "")))})

    flagged = [l["n"] for l in lines if l.get("flag")]
    reasons = {str(l["n"]): l.get("flag_reasons", [])
               for l in lines if l.get("flag")}
    page_flag = bool(lines) and len(flagged) >= max(2, len(lines) // 2)

    dm = draft.get("meta", {}) or {}
    sm = (struct or {}).get("meta", {}) or {}
    profile = profile_for(item.get("doc_type", ""),
                          item.get("profile", {}), profiles)
    return {
        "page_id": item.get("page_id", ""),
        "book": item.get("book", ""),
        "ok": True, "error": "",
        "ts": datetime.now().isoformat(timespec="seconds"),
        "model": "hybrid-4",
        "schema_version": "3",
        "duration_s": round(time.time() - t0, 1),
        "data": {
            "transcription": transcription,
            "raw_lines": lines,
            "records": records,
            "persons": persons,
            "settlements": settlements,
            "years": years,
            "meta": {
                "mode": mode,
                "doc_type": item.get("doc_type", ""),
                "unit": profile.get("unit", ""),
                "models": {
                    "reader_a": dm.get("reader_a"),
                    "reader_b": dm.get("reader_b"),
                    "segmenter": dm.get("seg_source"),
                    "structurer": (sm.get("model")
                                    or (None if mode == "htr" else "недоступен")),
                },
                "htr": {"n_lines": dm.get("n_lines"),
                        "avg_conf": dm.get("avg_conf"),
                        "avg_disagreement": dm.get("avg_disagreement"),
                        "elapsed_s": dm.get("elapsed_s")},
                "vlm": {"ok": vlm_ok, "n_records": len(records),
                        "elapsed_s": sm.get("elapsed_s"),
                        # v6.2.6 (K-OBS): очередь vs генерация —
                        # elapsed_s в v6.2.5 включал ОЖИДАНИЕ в
                        # диспетчере (до 90 с), из-за чего «время VLM»
                        # было неотличимо от простоя
                        "wait_s": sm.get("wait_s"),
                        "gen_s": sm.get("gen_s")},
                "page_quality": (draft.get("page", {}) or {}).get("quality", {}),
            },
            "review": {
                "flagged_lines": flagged,
                "page_flag": page_flag,
                "reasons": reasons,
                "vlm_notes": vlm_notes,
            },
        },
    }