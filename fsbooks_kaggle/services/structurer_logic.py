# -*- coding: utf-8 -*-
"""Чистые функции структурировщика: extract_json, validate_records,
build_prompt. 1:1 из kaggle_htr_v2_1_fix2.ipynb (ячейка 6).

extract_json/BadJSON встроены копией из fsbooks/domain/model_json.py
(горячий фикс 4.0.1, инцидент 2026-11-09: на Kaggle в /kaggle/working/pkg
лежит только fsbooks_kaggle, абсолютный импорт бекендового fsbooks ронял
VLM-сервис на старте с ModuleNotFoundError). Паритет копии с бекендом
фиксирует тест test_structurer_logic.py::test_extract_json_parity.

Хотфикс 4.0.6 (аудит совета сторонней ИИ 2026-11-10): build_prompt теперь
возвращает НАСТОЯЩУЮ JSON Schema, а не пример-словарь. До 4.0.6 пример
{"records": [...]} уходил в GuidedDecodingParams(json=...) и xgrammar
(пин vLLM 0.11.1 — xgrammar 0.1.25) молча компилировал его в грамматику
«любой валидный JSON»: ключи-имена полей для JSON Schema — неизвестные
keywords и просто игнорируются (проверено живым вызовом
xgrammar.Grammar.from_json_schema: root ::= number|string|...|object).
Ни TypeError, ни отказа не было — но и ограничения структуры тоже.
Схема покрывает поля ВСЕХ профилей (исповедка/метрика/ревизия/default):
event_type/date — в записи, role — в человеке; additionalProperties: False
запрещает выдуманные поля. Пример-словарь остаётся в тексте промта —
модели нужен образец формата.
"""
from __future__ import annotations

import copy
import json
import re


class BadJSON(ValueError):
    """Модель ответила не-JSON."""


def extract_json(text: str) -> dict:
    """Извлечение JSON-объекта из ответа модели. 1:1 с бекендом.

    CHAR-FIND-2: extract_json на не-JSON-объекте ([1,2]) срабатывает РАННИМ
    «нет JSON-объекта» (isinstance(data, dict) — dead code после успешного
    json.loads, помечен pragma).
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
        raise BadJSON("JSON не объект")  # pragma: no cover  # CHAR-FIND-2
    return data


# ─────────────── 5.2.0: ремонт обрезанного JSON (Problem 3) ───────────────
# Живой прогон 2026-11-10 (Kazan, vlm.log): плотные страницы разворотов →
# ответ VLM резался на лимите токенов посреди записи («Expecting ','
# delimiter … char 3064») → BadJSON → слепой повтор при temperature=0
# возвращал ТОТ ЖЕ обрезок (8 повторов, ~10 мин GPU-времени впустую).
# Спасатель: доехать до последней ЦЕЛОЙ записи, закрыть скобки, распарсить.

def _scan_cut_points(s: str) -> list[tuple[int, str]]:
    """Позиции, где обрезка + достройка скобок даёт валидный JSON.

    Сканируем с трекингом стека контейнеров (строки и \\-escape уважаем);
    кандидат — сразу после каждой ЗАКРЫВАЮЩЕЙ скобки: закрыв всё, что
    осталось в стеке, получаем сбалансированный префикс. Порядок —
    слева направо; вызывающий код берёт с конца (самый длинный префикс).
    """
    cuts: list[tuple[int, str]] = []
    stack: list[str] = []
    in_str = False
    esc = False
    for i, ch in enumerate(s):
        if in_str:
            if esc:
                esc = False
            elif ch == "\\":
                esc = True
            elif ch == '"':
                in_str = False
            continue
        if ch == '"':
            in_str = True
        elif ch in "{[":
            stack.append("}" if ch == "{" else "]")
        elif ch in "}]":
            if not stack:            # закрытие вне всех контейнеров — дальше мусор
                break
            stack.pop()
            cuts.append((i + 1, "".join(reversed(stack))))
            if not stack:            # весь объект закрылся — глубже не нужно
                break
    return cuts


def salvage_json(text: str) -> dict | None:
    """Ремонт обрезанного JSON-ответа VLM. None — спасти нечего.

    Возвращает dict (возможно, с неполным records) либо None. Ссылки и
    схему записей проверит validate_records — мусор он отфильтрует сам.
    """
    t = (text or "").strip()
    t = re.sub(r"^```(?:json)?\s*", "", t)
    t = re.sub(r"\s*```$", "", t)
    start = t.find("{")
    if start < 0:
        return None
    s = t[start:]
    for pos, closers in reversed(_scan_cut_points(s)):
        try:
            data = json.loads(s[:pos] + closers)
        except Exception:
            continue
        if isinstance(data, dict):
            return data
    return None


def _valid_refs(v, n_lines: int) -> list[int]:
    """Ссылки на строки: сортированный список целых в 1..n_lines."""
    if not isinstance(v, list):
        return []
    return sorted({int(x) for x in v
                   if isinstance(x, (int, float)) and not isinstance(x, bool)
                   and 1 <= int(x) <= n_lines})


# ── v6.1 (P2-9): доменные проверки — ФЛАГИ, не автоправки ──

# 4-значные «годы» 1500–2199: опечатки (2101) и номера страниц,
# прочитанные как годы, обязаны ПОПАДАТЬ в проверку, а не молча
# выпадать из паттерна — вне 1500–1950 будет флаг
_YEAR_RE = re.compile(r"\b(1[5-9]\d{2}|2[01]\d{2})\b")
_KIN_NO_SURNAME = re.compile(
    r"сын|дочь|дщерь|жена|муж|внук|внучка|девица|приёмыш", re.IGNORECASE)


def _domain_notes(records: list[dict]) -> list[str]:
    """P2-9 (v6.1): подсказки-флаги для проверки глазами — ничего не
    правим автоматически:

      • Δвозраста: age−age_prev у людей с двумя возрастами на странице
        должно быть примерно одинаковым (между ревизиями прошёл один
        и тот же срок; исповедки — год); выбросы ±2 от доминирующей
        Δ — вероятная путаница столбцов возрастов;
      • фамилия по родству: «сын его»/«жена» без фамилии — скорее
        всего фамилия как у главы записи (подсказка, НЕ подстановка);
      • дата записи с годом вне 1500..1950 — проверить (типичная
        ошибка — номер двора/страницы прочитан как год).
    """
    notes: list[str] = []
    deltas: list[tuple[int, int, str]] = []   # (Δ, rec_n, кто)
    for rec in records:
        heads_f = [p["f"] for p in rec.get("persons", []) if p["f"]]
        for p in rec.get("persons", []):
            if (p.get("age") is not None and p.get("age_prev") is not None
                    and 0 <= float(p["age"]) <= 120
                    and 0 <= float(p["age_prev"]) <= 120):
                deltas.append((int(p["age"]) - int(p["age_prev"]),
                               rec["n"],
                               " ".join(x for x in (p["f"], p["i"], p["o"])
                                         if x) or "без имени"))
            if (not p.get("f") and heads_f
                    and _KIN_NO_SURNAME.search(p.get("relation") or "")):
                notes.append(
                    f"запись #{rec['n']}: «{p.get('relation')}» "
                    f"({p.get('i') or 'без имени'}) без фамилии — вероятно, "
                    f"как у главы записи ({heads_f[0]})")
        date = str(rec.get("date") or "")
        if date:
            years = [int(y) for y in _YEAR_RE.findall(date)]
            for y in years:
                if not (1500 <= y <= 1950):
                    notes.append(
                        f"запись #{rec['n']}: год {y} в дате «{date[:40]}» "
                        f"вне 1500–1950 — проверить")
    if len(deltas) >= 2:
        counts: dict[int, int] = {}
        for d, _n, _w in deltas:
            counts[d] = counts.get(d, 0) + 1
        dominant = max(counts, key=lambda k: counts[k])
        if len(counts) > 1:
            for d, rec_n, who in deltas:
                if abs(d - dominant) > 2:
                    notes.append(
                        f"запись #{rec_n}: Δвозраста {d} у «{who}» "
                        f"расходится с типичной для страницы {dominant} "
                        f"— возможно, перепутаны столбцы возрастов")
    return notes



def validate_records(data: dict, n_lines: int,
                      book_year: int | None = None) -> tuple[list[dict], list[str]]:
    """Проверка схемы и ссылок (K-QUALITY-002). Гарантии на выходе:

      • каждая запись имеет НЕПУСТЫЕ корректные source_lines — если VLM не
        дал своих, они собираются из ссылок людей (с пометкой в notes);
      • все ссылки строго в 1..n_lines;
      • человек без корректных ссылок сохраняется, но попадает в vlm_notes;
      • K-QUALITY-009: предупреждения о странных возрастах — не правим,
        только note;
      • v6.2.6 (K-VAL-001..004, разбор прогона v6.2.5): четыре новых
        НЕправящих валидатора — усечение notes-простыней, подозрительные
        даты («15.22.» без месяца), год вне года книги (книга 1908,
        а в записях 1895/1915/1846), мега-запись (склейка колонок
        таблицы в одну запись — карточка 0023-R: 23 строки, 1 запись).
        Всё это — ФЛАГИ в vlm_notes для проверки глазами, данные
        не выбрасываются и не правятся.
    """
    notes: list[str] = []
    recs = data.get("records")
    if not isinstance(recs, list):
        raise ValueError("records — не список")
    out: list[dict] = []
    for i, r in enumerate(recs, 1):
        if not isinstance(r, dict):
            notes.append(f"запись #{i} не объект — отброшена")
            continue
        rec = {"n": len(out) + 1}
        for k in ("household_no", "settlement", "notes",
                  "event_type", "date"):
            if k in r and r[k] is not None:
                rec[k] = str(r[k])
        had_sl = isinstance(r.get("source_lines"), list)
        src = _valid_refs(r.get("source_lines"), n_lines)
        if had_sl and not src:
            notes.append(f"запись #{i}: source_lines вне диапазона — отброшены")

        persons: list[dict] = []
        person_refs: set[int] = set()
        for p in r.get("persons") or []:
            if not isinstance(p, dict):
                continue
            f_, i_, o_ = (str(p.get("f") or ""), str(p.get("i") or ""),
                          str(p.get("o") or ""))
            if (not any((f_, i_, o_))
                    and p.get("age") is None and p.get("age_prev") is None):
                continue
            psl = _valid_refs(p.get("source_lines"), n_lines)
            if isinstance(p.get("source_lines"), list) and not psl:
                notes.append(
                    f"человек в записи #{i}: source_lines вне диапазона")
            if not psl:
                who = " ".join(x for x in (f_, i_, o_) if x) or "без имени"
                notes.append(
                    f"запись #{i}: человек «{who}» без ссылок на строки — "
                    f"проверить глазами")
            person_refs.update(psl)

            # v6.1.1 (BUG-05, аудит 2026-11-14): isinstance(val, (int, float))
            # пропускал bool (True → возраст 1 в Person2) и нецелые float
            # (12.5, NaN → ValidationError на ВСЕЙ странице при ингесте).
            # Теперь: bool — сброс; нецелое/неконечное — сброс с пометкой в
            # notes (рецензент видит исходное число); 12.0 → 12.
            def _int_age(val):
                if isinstance(val, bool) or not isinstance(val, (int, float)):
                    return None
                if isinstance(val, float):
                    import math
                    if not math.isfinite(val) or not val.is_integer():
                        notes.append(
                            f"человек в записи #{i}: нецелый возраст {val!r} "
                            "сброшен — проверить")
                        return None
                    return int(val)
                return val

            age_v = _int_age(p.get("age"))
            age_p = _int_age(p.get("age_prev"))
            if age_v is not None and not (0 <= float(age_v) <= 120):
                notes.append(
                    f"человек в записи #{i}: возраст {age_v} вне 0..120 — "
                    f"проверить")
            if (age_v is not None and age_p is not None
                    and float(age_p) > float(age_v)):
                notes.append(
                    f"человек в записи #{i}: age_prev {age_p} > age {age_v} — "
                    f"возможно, перепутаны столбцы возрастов")

            persons.append({
                "f": f_, "i": i_, "o": o_,
                "age": age_v,
                "age_prev": age_p,
                "relation": str(p.get("relation") or ""),
                "role": str(p.get("role") or ""),
                "notes": str(p.get("notes") or ""),
                "source_lines": psl,
            })

        if not src and person_refs:
            src = sorted(person_refs)
            notes.append(
                f"запись #{i}: source_lines собраны из ссылок людей")
        if not src:
            notes.append(
                f"запись #{i} без корректных ссылок на строки — отброшена")
            continue
        rec["source_lines"] = src
        rec["persons"] = persons
        out.append(rec)

        # ── v6.2.6 (K-VAL-001): notes-простыни → усечение + флаг ──
        # Прогон v6.2.5: notes персон до ~500 символов сомнительного
        # содержания («…скорее всего, ошибка распознавания, но по скану
        # видно…») — это и шум для рецензента, и лишние токены генерации
        # (правило «≤ 12 слов» теперь и в промпте — здесь страховка).
        for p in persons:
            pn = p.get("notes") or ""
            if len(pn) > _NOTES_HARD_CAP:
                p["notes"] = pn[:_NOTES_HARD_CAP - 1].rstrip() + "…"
                notes.append(
                    f"запись #{i}: notes человека усечены "
                    f"({len(pn)} симв → {_NOTES_HARD_CAP}) — проверить")

        # ── v6.2.6 (K-VAL-002): подозрительная дата записи ──
        # «15.22.» / «210» — ни месяца словами, ни года: вероятная
        # обрезка/перемешивание колонок при чтении (0022-L: все 4 даты)
        date = str(rec.get("date") or "").strip()
        if date and not _YEAR_RE.search(date) \
                and not re.search(r"[а-яёѣіѳА-ЯЁѢІѲ]{3,}", date):
            notes.append(
                f"запись #{i}: дата «{date[:24]}» без месяца/года — "
                f"похоже на обрезку при чтении, проверить по скану")

        # ── v6.2.6 (K-VAL-003): год в дате вне года книги ──
        # Книга «…1908», а в записях 1895/1897/1915/1846 (прогон
        # v6.2.5: 0021-R/0022-R/0023-R/0024-L) — путаница колонок или
        # мусорная страница; флаг, если год книги известен.
        if book_year:
            for y in (int(v) for v in _YEAR_RE.findall(date)):
                if abs(y - int(book_year)) > 2:
                    notes.append(
                        f"запись #{i}: год {y} в дате «{date[:24]}» "
                        f"расходится с годом книги {book_year} — "
                        f"проверить по скану")

        # ── v6.2.6 (K-VAL-004): мега-запись — склейка колонок ──
        # 0023-R: шапка таблицы → 23 строки в ОДНОЙ записи с 4 чужими
        # семьями. Порог консервативный: ≥12 строк И ≥5 человек.
        if len(rec["source_lines"]) >= 12 and len(persons) >= 5:
            notes.append(
                f"запись #{i}: {len(rec['source_lines'])} строк и "
                f"{len(persons)} человек в одной записи — похоже на "
                f"склейку нескольких записей (колонки таблицы?); "
                f"проверить группировку по скану")

    # v6.1 (P2-9): доменные флаги (Δвозраста/фамилия по родству/годы)
    notes.extend(_domain_notes(out))
    return out, notes


# v6.2.6 (K-VAL-001): жёсткий потолок notes в СИМВОЛАХ после генерации.
# Правило промпта — «≤ 12 слов»; потолок здесь — страховка от простыней.
_NOTES_HARD_CAP = 140


# JSON Schema ответа для guided decoding (хотфикс 4.0.6). Покрывает поля
# всех профилей config.PROFILES; ничего не выбрасывает из validate_records.
_LINE_REFS = {"type": "array", "items": {"type": "integer"},
              "description": "номера строк 1..N"}
_PERSON_SCHEMA = {
    "type": "object",
    "properties": {
        "f": {"type": "string"}, "i": {"type": "string"},
        "o": {"type": "string"},
        "age": {"type": ["integer", "null"]},
        "age_prev": {"type": ["integer", "null"]},
        "relation": {"type": "string"}, "role": {"type": "string"},
        "notes": {"type": "string"},
        "source_lines": _LINE_REFS,
    },
    "additionalProperties": False,
}
_RECORD_SCHEMA = {
    "type": "object",
    "properties": {
        "n": {"type": "integer"},
        "household_no": {"type": ["string", "null"]},
        "settlement": {"type": ["string", "null"]},
        "event_type": {"type": "string"},
        "date": {"type": "string"},
        "notes": {"type": "string"},
        "persons": {"type": "array", "items": _PERSON_SCHEMA},
        "source_lines": _LINE_REFS,
    },
    "required": ["n"],
    "additionalProperties": False,
}
ANSWER_SCHEMA: dict = {
    "type": "object",
    "properties": {
        "records": {"type": "array", "items": _RECORD_SCHEMA},
    },
    "required": ["records"],
    "additionalProperties": False,
}


def _example_records(fields: list[str]) -> list[dict]:
    """Пример-словарь для промта: ДВЕ записи из полей ПРОФИЛЯ.

    5.2.0 (Problem 3, живой прогон): пример из ОДНОЙ записи якорил модель —
    она возвращала одну гигантскую запись на всю страницу (source_lines
    [1..31], «возраст» 5884 из номера года), а поля чужого профиля (age в
    метрике) провоцировали выдумки. Теперь: две записи (разные
    source_lines) — кардинальность примера задаёт кардинальность ответа;
    в person — только поля профиля.
    """
    fset = set(fields or [])
    person: dict = {"f": "", "i": "", "o": ""}
    if "age" in fset:
        person["age"] = None
    if "age_prev" in fset:
        person["age_prev"] = None
    if "relation" in fset:
        person["relation"] = ""
    if "role" in fset:
        person["role"] = ""
    person["notes"] = ""
    person["source_lines"] = [1]
    rec: dict = {"n": 1}
    if "household_no" in fset:
        rec["household_no"] = None
    if "settlement" in fset:
        rec["settlement"] = ""
    if "event_type" in fset:
        rec["event_type"] = ""
    if "date" in fset:
        rec["date"] = ""
    rec["persons"] = [dict(person)]
    rec["source_lines"] = [1]
    rec2 = copy.deepcopy(rec)
    rec2["n"] = 2
    rec2["source_lines"] = [2, 3]
    rec2["persons"][0]["source_lines"] = [2]
    return [rec, rec2]


_LINE_SOFT_CAP = 240   # штампы/титулы дают строки в сотни символов

# v6.1 (P2-4): порог «большого» горизонтального разрыва в норм-координатах
# (адаптивное определение колонок — без шаблонов, только геометрия строки)
_COL_GAP_NORM = 0.08


def _detect_columns(lines: list[dict]) -> int:
    """P2-4/P1-5: сколько колонок на странице — по большим разрывам
    между строками одной Y-полосы (адаптивно, per-page; БЕЗ шаблонов
    таблиц — формы книг разных лет разные). Возвращает максимум по
    полосам; 1 = одноколоночная страница (координаты в промпт не
    включаем — токены дороже пользы)."""
    rows = []
    for ln in lines:
        bb = ln.get("bbox_norm")
        if (isinstance(bb, (list, tuple)) and len(bb) == 4
                and all(isinstance(v, (int, float)) for v in bb)):
            rows.append((float(bb[0]), float(bb[1]),
                         float(bb[2]), float(bb[3])))
    if len(rows) < 4:
        return 1
    rows.sort(key=lambda r: (r[1] + r[3]) / 2)
    bands: list[list[tuple]] = []
    for r in rows:
        yc = (r[1] + r[3]) / 2
        if bands and abs(yc - (bands[-1][-1][1] + bands[-1][-1][3]) / 2) \
                <= max(0.02, (r[3] - r[1]) * 0.55):
            bands[-1].append(r)
        else:
            bands.append([r])
    max_cols = 1
    for band in bands:
        if len(band) < 2:
            continue
        band = sorted(band, key=lambda r: r[0])
        cols = 1
        for a, b in zip(band, band[1:]):
            if b[0] - a[2] > _COL_GAP_NORM:
                cols += 1
        max_cols = max(max_cols, cols)
    return max_cols


def _coords_tag(ln: dict) -> str:
    """P2-4: компактные координаты строки — только для многоколоночных
    страниц: `15 [x .71–.76 y .34]` (доли ширины/высоты страницы)."""
    bb = ln.get("bbox_norm")
    if not (isinstance(bb, (list, tuple)) and len(bb) == 4):
        return ""
    try:
        x1, y1, x2, y2 = (float(v) for v in bb)
    except (TypeError, ValueError):
        return ""
    yc = (y1 + y2) / 2
    return (f" [x .{round(x1 * 100):02d}–.{round(x2 * 100):02d}"
            f" y .{round(yc * 100):02d}]")


def _line_label(ln: dict, with_coords: bool) -> str:
    """P2-2/P2-3: строка для промпта.

    Уверенные — как есть; флаговые — с (?) и вторым мнением читателей
    `[kansa 0.48 | trocr 0.87: «Иоаннъ Петровъ»]`, чтобы Qwen3-VL
    выбирал осознанно, сверяясь со сканом (B6 аудита: раньше VLM не
    видел ни уверенности, ни альтернативы)."""
    n = ln.get("n")
    text = str(ln.get("text", ""))
    if len(text) > _LINE_SOFT_CAP:
        text = text[:_LINE_SOFT_CAP] + "…"
    mark = " (?)" if ln.get("flag") else ""
    second = ""
    tb = str(ln.get("text_b") or "").strip()
    if ln.get("flag") and tb:
        ck = ln.get("conf_k")
        cb = ln.get("conf_b")
        ck_s = f"{ck:.2f}" if isinstance(ck, (int, float)) else "?"
        cb_s = f"{cb:.2f}" if isinstance(cb, (int, float)) else "?"
        tb_cut = tb[:60] + ("…" if len(tb) > 60 else "")
        second = f" [kansa {ck_s} | trocr {cb_s}: «{tb_cut}»]"
    coords = _coords_tag(ln) if with_coords else ""
    return f"{n}:{coords} {text}{mark}{second}"


def build_prompt(doc_type: str, profile: dict, lines: list[dict],
                  page_note: str = "") -> tuple[str, dict]:
    """Собрать промт и JSON Schema ответа для Qwen.

    Промт содержит ПРИМЕР-словарь из ДВУХ записей с полями профиля
    (5.2.0), а вторым элементом возвращается JSON Schema ANSWER_SCHEMA
    для structured outputs (4.0.6).

    v6.1 (P2-2/P2-3): снято противоречие «ошибки есть»/«не исправляй» —
    явные правила по уровням уверенности: уверенные строки как есть,
    флаговые — сверять со сканом и вторым мнением, орфография — как в
    kansa-строке (скан — арбитр), выдумывать запрещено. На страницах с
    ≥2 колонками строки снабжаются координатами (P2-4) — VLM видит,
    какие фрагменты идут в одну строку таблицы.
    """
    prof = profile or {}
    instruction = prof.get("instruction") or ""
    fields = prof.get("fields") or []
    unit = prof.get("unit") or "запись"
    n_columns = _detect_columns(lines)
    with_coords = n_columns >= 2
    lines_txt = [_line_label(ln, with_coords) for ln in lines]
    example = {"records": _example_records(fields)}
    schema = copy.deepcopy(ANSWER_SCHEMA)
    cols_note = ("\n(страница многоколоночная: в квадратных скобках у строк —\n"
                 "их положение на скане [x … y …], доли ширины/высоты; "
                 "фрагменты одной строки таблицы\nимеют близкие y — "
                 "объединяй их в одну запись)" if with_coords else "")
    prompt = f"""Ты — аккуратный ассистент по разбору исторических русских документов
(XVIII–XX вв., дореволюционная орфография). Перед тобой СКАН страницы и СТРОКИ,
уже распознанные HTR-моделью. Часть строк распознана с ошибками.

ТИП ДОКУМЕНТА: {doc_type or "неизвестен"}
ЕДИНИЦА ЗАПИСИ: {unit}

ИНСТРУКЦИЯ ПО РАЗБОРУ:
{instruction}

ПРАВИЛА ГРУППИРОВКИ (важно):
1. На странице обычно НЕСКОЛЬКО записей. Каждое событие/семья/двор —
   ОТДЕЛЬНАЯ запись. НЕ объединяй разные записи в одну и не собирай все
   строки страницы в одну запись.
2. Строки-заголовки (штампы микрофильма, титулы, номера страниц, пометы
   архивов) в записи НЕ входят — просто пропусти их.
3. Если страница — титул, бланк, обложка или служебная страница без
   записей — верни {{"records": []}}.

ПРАВИЛА ЧТЕНИЯ СТРОК (v6.1):
1. Строки БЕЗ пометок распознаны уверенно — бери текст как есть.
2. Строка с (?) — низкая уверенность HTR; если рядом есть второе мнение
   в скобках [kansa … | trocr …], сверяй СО СКАНОМ и выбирай, что
   написано. Явные сбои распознавания («4б» вместо цифры «46», «Крсстянин»
   вместо «Крестьянин») исправляй, только если однозначно видно на скане;
   сомневаешься — возьми вариант kansa и отметь сомнение в notes.
3. Орфографию не модернизируй и не архаизируй: пиши как в строке
   (kansa-вариант); скан — арбитр при споре читателей.
4. Ничего не выдумывай: не видно/не читается — null или "".

ДИСЦИПЛИНА ВЫВОДА (v6.2.6 — экономим токены, не теряя данных):
1. notes — НЕ ДЛИННЕЕ 12 СЛОВ, только суть и номер строки.
   Образец: «строка 17: фамилия нечитаема». Запрещены рассуждения
   («скорее всего, ошибка распознавания, но по скану видно…») —
   длинные notes обрезаются валидатором, труд впустую.
2. source_lines ЧЕЛОВЕКА — только строки, где стоят ЕГО имя/данные,
   НЕ все строки записи (у отца и матери — разные строки).
3. date переписывай точно как в строке (обрезана — так и пиши,
   не додумывай месяц).

СТРОКИ СТРАНИЦЫ (нумерация авторитетна):
{chr(10).join(lines_txt) or "(строк нет)"}
{page_note}{cols_note}

ЗАДАЧИ
1. Сгруппируй строки в записи ({unit}). НЕ объединяй чужие семьи/события:
   если в одну запись попадает больше 12 строк и 5 человек — это
   почти наверняка склейка, раздели.
2. Для каждой записи заполни поля по типу документа. Значения бери ТОЧНО из
   строк. Возраст/годы — числами (null, если не читается).
3. Каждый человек — отдельный элемент persons с source_lines (номера строк,
   откуда взяты его данные). Запись целиком — source_lines всех её строк.
4. Сомнительные места отмечай в notes записи/человека — коротко, см.
   «ДИСЦИПЛИНУ ВЫВОДА».

ОТВЕТ: строго ОДИН JSON-объект без markdown и пояснений, вида:
{json.dumps(example, ensure_ascii=False)}
(набор полей persons соответствует типу документа: {", ".join(fields) or "f,i,o"}).
Если на странице нет записей (бланк/титул) — {{"records": []}}."""
    return prompt, schema

# ─────────── v6.2.6 (K-OUT-004): компактный контракт «refs» ───────────
#
# РАЗБОР ПРИЧИН СКОРОСТИ (прогон v6.2.5): T4 + Qwen3-VL-4B fp16 ≈ 20–30
# ток/с декода; полный контракт просит ~1400–2000 токенов на страницу
# (≈70 с чистой генерации). Батчинг пар (K-BAT-4) делит это примерно
# надвое, но второй множитель — сам размер ответа.
#
# refs-контракт: модель НЕ выписывает длинные массивы source_lines и
# не пишет notes-рассуждения; имена остаются инлайн (это ценность),
# возрасты/родства приносятся в жертву скорости (hydrated как null/""),
# ссылки — одним числом. Ожидание ~2× короче ответа. ЭКСПЕРИМЕНТ:
# дефолт — «full»; refs включается cfg vlm.out_style="refs" ПОСЛЕ
# A/B-проверки приёмкой (deploy/acceptance.py --style refs) на живых
# страницах: скорость против совпадения записей с «full».

_REFS_PERSON_SCHEMA = {
    "type": "object",
    "properties": {
        "role": {"type": "string"},
        "f": {"type": "string"}, "i": {"type": "string"},
        "o": {"type": "string"},
        "ref": {"type": "integer",
                "description": "номер строки с именем этого человека"},
    },
    "additionalProperties": False,
}
_REFS_RECORD_SCHEMA = {
    "type": "object",
    "properties": {
        "n": {"type": "integer"},
        "type": {"type": "string"},
        "date": {"type": "string"},
        "settlement": {"type": "string"},
        "lines": {"type": "string",
                  "description": "строки записи: «14-20» или «14,15,20»"},
        "persons": {"type": "array", "items": _REFS_PERSON_SCHEMA},
    },
    "required": ["n"],
    "additionalProperties": False,
}
REFS_ANSWER_SCHEMA: dict = {
    "type": "object",
    "properties": {
        "records": {"type": "array", "items": _REFS_RECORD_SCHEMA},
    },
    "required": ["records"],
    "additionalProperties": False,
}


def build_refs_prompt(doc_type: str, profile: dict, lines: list[dict],
                      page_note: str = "") -> tuple[str, dict]:
    """Компактный промпт (style=refs): тот же вход, ответ в разы короче.

    Возвращает (prompt, REFS_ANSWER_SCHEMA). Гидрация ответа —
    hydrate_refs(): refs-записи → полная форма записей (совместима
    с validate_records и карточками v2.1)."""
    prof = profile or {}
    instruction = prof.get("instruction") or ""
    unit = prof.get("unit") or "запись"
    n_columns = _detect_columns(lines)
    with_coords = n_columns >= 2
    lines_txt = [_line_label(ln, with_coords) for ln in lines]
    cols_note = ("\n(страница многоколоночная: фрагменты одной строки "
                 "таблицы имеют близкие y — объединяй их в одну запись)"
                 if with_coords else "")
    prompt = f"""Ты — аккуратный ассистент по разбору исторических русских документов
(дореволюционная орфография). Перед тобой СКАН и строки, уже распознанные
HTR-моделью (часть — с ошибками).

ТИП ДОКУМЕНТА: {doc_type or "неизвестен"}
ЕДИНИЦА ЗАПИСИ: {unit}
ИНСТРУКЦИЯ: {instruction}

Правила: одна семья/событие = ОДНА запись; чужих не склеивай (>12 строк
и 5 человек в записи — почти наверняка склейка, раздели); имена как
написано; нечитаемо — пустая строка; ничего не выдумывай; заголовки/
штампы в записи не входят; бланк/титул — {{"records": []}}.

СТРОКИ (нумерация авторитетна):
{chr(10).join(lines_txt) or "(строк нет)"}
{page_note}{cols_note}

ОТВЕТ — строго ОДИН JSON-объект БЕЗ markdown:
{{"records": [{{"n": 1, "type": "рождение", "date": "как в строке",
"settlement": "коротко", "lines": "14-20",
"persons": [{{"role": "отец", "f": "", "i": "", "o": "", "ref": 17}}]}}]}}
lines — строки записи («14-20» или «14,15,20»); ref — строка с именем
человека; notes НЕ писать."""
    return prompt, REFS_ANSWER_SCHEMA


def hydrate_refs(data: dict, n_lines: int) -> dict:
    """Refs-ответ → полная форма записей (для validate_records).

    • lines «14-20» / «14,15,20» → source_lines [14..20];
    • ref → source_lines человека;
    • type → event_type; возрасты/родства → null/"" (их в refs-контракте
      нет — это осознанная жертва скорости, см. K-OUT-004);
    • битые ссылки молча выбрасываются — validate_records докричится
      заметками, если после этого запись осталась без строк."""
    def _parse_lines(v) -> list[int]:
        out: set[int] = set()
        s = str(v or "").strip()
        for part in re.split(r"[,;]", s):
            part = part.strip()
            m = re.fullmatch(r"(\d+)\s*[-–]\s*(\d+)", part)
            if m:
                a, b = int(m.group(1)), int(m.group(2))
                if a <= b and b - a <= 200:
                    out.update(range(a, b + 1))
            elif part.isdigit():
                out.add(int(part))
        return sorted(x for x in out if 1 <= x <= n_lines)

    records = []
    for r in (data.get("records") or []):
        if not isinstance(r, dict):
            continue
        persons = []
        for p in r.get("persons") or []:
            if not isinstance(p, dict):
                continue
            ref = p.get("ref")
            persons.append({
                "f": str(p.get("f") or ""), "i": str(p.get("i") or ""),
                "o": str(p.get("o") or ""),
                "age": None, "age_prev": None,
                "relation": "", "role": str(p.get("role") or ""),
                "notes": "",
                "source_lines": ([int(ref)]
                                 if isinstance(ref, int) else []),
            })
        records.append({
            "n": r.get("n"),
            "event_type": str(r.get("type") or ""),
            "date": str(r.get("date") or ""),
            "settlement": str(r.get("settlement") or ""),
            "notes": "",
            "source_lines": _parse_lines(r.get("lines")),
            "persons": persons,
        })
    return {"records": records}