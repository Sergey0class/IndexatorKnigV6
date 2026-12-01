# -*- coding: utf-8 -*-
"""v6.3.2 (Q-1): консервативный ремонт полей персон при ingest.

Полный прогон 2026-11-17 (245 стр., 8609 строк) показал системные
ошибки VLM в полях ф/и/о — они ломали поиск по именам:

  • relation-слова в имени/отчестве/фамилии: i='дочь', o='дочь',
    f='Вдова', o='законная жена его' (16+52+10 случаев);
  • «Законная жена его Ольга Иоаннова» целиком в o при пустом i
    (74-L) — имя и отчество застряли в чужом поле;
  • топонимы и титулы в ф/и/о: o='деревни нижне никитиной ста
    крестьянин' (13-L), f='Села Урганчи крестьянина' (89-L),
    o='съ псаломщикомъ' (54-R) — 48 случаев.

Правила КОНСЕРВАТИВНЫЕ: чистим только уверенные патологи, ничего
не придумываем (не генерим имён, не двигаем слова между полями,
кроме разобранного шаблона «relation-фраза + имя + отчество»).
Карточки на диске НЕ меняются — ремонт только в строках БД;
исходник всегда можно посмотреть в index/*.json.

Вызывается из ingest_card (свежая индексация) И rebuild_db
(перезаливка существующего индекса без перегона Kaggle).
"""
from __future__ import annotations

import re

# Слова-отношения/титулы, которые НЕ бывают именем/отчеством/фамилией.
# Сравнение — по нижнему регистру без пунктуации, ПО ЦЕЛЫМ токенам
# («Егоров» не пострадает — сравнение не по подстроке).
_REL_TOKENS = frozenset({
    "жена", "муж", "мать", "дочь", "сын", "девица", "младенец",
    "дитя", "вдова", "вдовец", "солдатка", "приемыш", "отец",
    "законная", "законный", "законное", "его", "ея", "их", "и",
    "восприемник", "восприемница", "венчающийся", "венчаются",
    "умерший", "умершая", "причастник", "священник", "диакон",
    "дьячок", "псаломщик", "пономарь", "причетник",
})

# Поля, начинающиеся с топонима/титула, — не имена. Префиксы по
# РЕАЛЬНЫМ данным прогона (см. модуль docstring).
_TOPONYM_RE = re.compile(
    r"^(деревн[ияе]|село|села|селаг|починок|починка|мызы|мыза|"
    r"сельц[ао]|погост|выселк|займищ|урочищ)", re.IGNORECASE)
_TITLE_RE = re.compile(
    r"^(запасн|отставн|церковн|псаломщик|причетник|дьячок|священник|"
    r"диакон|крестьянин|крестьянк)", re.IGNORECASE)
# o, начинающийся с предлога («съ псаломщикомъ») — мусор.
_PREPOSITION_RE = re.compile(r"^(съ|со|от|для|из)\s", re.IGNORECASE)
# Слишком короткие служебные остатки в i/o (не имена).
_JUNK_EXACT = frozenset({"на", "и", "его", "ея", "их", "что"})


def _tok(t: str) -> str:
    """Токен к нижнему регистру без пунктуации для сравнения."""
    return re.sub(r"[.,;:!?\"'«»()]+", "", t).strip().lower()


def repair_fields(f: str, i: str, o: str,
                  relation: str = "") -> tuple[str, str, str, str, list[str]]:
    """Починить ф/и/о одного человека. Возвращает (f, i, o, relation,
    actions) — cleaned-значения и список выполненных действий
    (для телеметрии/тестов). Исходные значения не меняются.

    Правила (каждое — по фактическим ошибкам прогона 2026-11-17):
      R1 relation-токены С НАЧАЛА f/i/o → relation (пустые остатки
         остаются пустыми): i='дочь' → relation='дочь', i='';
      R2 o = relation-фраза + ИМЯ + ОТЧЕСТВО при пустом i →
         первый остаток в i, второй в o: o='Законная жена его Ольга
         Иоаннова' → relation='законная жена его', i='Ольга',
         o='Иоаннова';
      R3 f/i/o начинается с топонима/титула/предлога → поле чистим
         (селение уже лежит в settlements): o='деревни нижне
         никитиной ста крестьянин' → o='';
      R4 одиночные служебные остатки (i='на') → чистим.
    """
    actions: list[str] = []
    out = [str(f or "").strip(), str(i or "").strip(), str(o or "").strip()]
    rel_parts = [x for x in str(relation or "").split() if x]

    def _rel_strip(idx: int, name: str) -> None:
        """R1: снять relation-токены с начала поля в relation."""
        val = out[idx]
        if not val:
            return
        words = val.split()
        k = 0
        while k < len(words) and _tok(words[k]) in _REL_TOKENS:
            k += 1
        if k:
            rel_parts.extend(words[:k])
            rest = " ".join(words[k:]).strip()
            actions.append(f"{name}:{val[:30]}→rel")
            out[idx] = rest
            # R2: «жена его Ольга Иоаннова» при пустом i — имя+отчество
            if idx == 2 and rest and k >= 1:
                rw = rest.split()
                if len(rw) >= 2 and not out[1]:
                    out[1], out[2] = rw[0], " ".join(rw[1:])
                    actions.append(f"o-split:{out[1][:20]}|{out[2][:20]}")

    _rel_strip(0, "f")
    _rel_strip(1, "i")
    _rel_strip(2, "o")

    # R3: топоним/титул/предлог в начале поля — это не имя
    for idx, name in ((0, "f"), (1, "i"), (2, "o")):
        val = out[idx]
        if not val:
            continue
        if (_TOPONYM_RE.match(val) or _TITLE_RE.match(val)
                or (idx == 2 and _PREPOSITION_RE.match(val))):
            actions.append(f"{name}-toponym:{val[:30]}")
            out[idx] = ""

    # R4: одиночные служебные остатки
    for idx, name in ((0, "f"), (1, "i"), (2, "o")):
        if _tok(out[idx]) in _JUNK_EXACT:
            actions.append(f"{name}-junk:{out[idx]}")
            out[idx] = ""

    # relation без дублей, в разумном регистре
    seen: set[str] = set()
    rel_words: list[str] = []
    for w in rel_parts:
        k = _tok(w)
        if k and k not in seen:
            seen.add(k)
            rel_words.append(w)
    return out[0], out[1], out[2], " ".join(rel_words), actions


def repair_person(p) -> list[str]:
    """Применить repair_fields к объекту персоны (PersonV1/Person2 —
    у обоих есть f/i/o; у Person2 ещё relation). Мутирует поля,
    возвращает actions (пустой = чистить было нечего)."""
    actions = repair_fields(p.f, p.i, p.o, getattr(p, "relation", ""))
    f, i, o, rel, acts = actions
    if acts:
        p.f, p.i, p.o = f, i, o
        if hasattr(p, "relation"):
            p.relation = rel
    return acts
