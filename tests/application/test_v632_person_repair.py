# -*- coding: utf-8 -*-
"""v6.3.2 (Q-1): ремонт полей персон при ingest — реальные кейсы
полного прогона 2026-11-17 (см. fsbooks/domain/person_repair.py).

Правила: R1 relation-слова → relation; R2 «жена его Имя Отчество»
при пустом i → раскладка; R3 топонимы/титулы → чистка; R4 мусор.
"""
from __future__ import annotations

from fsbooks.domain.card import Person2, PersonV1
from fsbooks.domain.person_repair import repair_fields, repair_person


# ───────────────────────── R1: relation-слова ─────────────────────────

def test_r1_relation_word_in_i():
    # 79-R: i='дочь', o='Пелагея'
    f, i, o, rel, acts = repair_fields("дочь", "дочь", "Пелагея")
    assert i == "" and rel == "дочь"
    assert any(a.startswith("i:") for a in acts)


def test_r1_relation_in_o():
    # 41-L: o='дочь' — отчество не бывает «дочь»
    f, i, o, rel, acts = repair_fields("Иванъ", "Феодулова", "дочь")
    assert o == "" and "дочь" in rel


def test_r1_vdova_in_f():
    # 101-L: f='Вдова', i='Анна', o='Ивановна'
    f, i, o, rel, acts = repair_fields("Вдова", "Анна", "Ивановна")
    assert f == "" and i == "Анна" and o == "Ивановна"
    assert "вдова" in rel.lower()


def test_r1_zhena_ego_phrase():
    # 27-L: o='Жена его'
    f, i, o, rel, acts = repair_fields("Степанида", "Макарова", "Жена его")
    assert o == "" and "жена" in rel.lower() and "его" in rel.lower()


def test_r1_punctuation_tokens():
    # 105-R: f='дочь, девица' — токены с пунктуацией тоже снимаются
    f, i, o, rel, acts = repair_fields("дочь, девица", "Феодотушкина",
                                       "дочь, девица")
    assert f == "" and o == "" and i == "Феодотушкина"
    assert "дочь" in rel.lower() and "девица" in rel.lower()


def test_r1_not_touching_real_names():
    """«Егоров», «Дмитриева» и пр. не должны пострадать (сравнение
    по целым токенам, не по подстрокам)."""
    f, i, o, rel, acts = repair_fields("Егоровъ", "Дмитрий", "Ивановъ")
    assert (f, i, o) == ("Егоровъ", "Дмитрий", "Ивановъ")
    assert acts == []


# ───────────────────────── R2: имя+отчество из o ──────────────────────

def test_r2_split_name_patronymic():
    # 74-L: o='Законная жена его Ольга Иоаннова', i=''
    f, i, o, rel, acts = repair_fields("Христофоровъ", "",
                                       "Законная жена его Ольга Иоаннова")
    assert i == "Ольга" and o == "Иоаннова"
    assert "законная" in rel.lower() and "жена" in rel.lower()


def test_r2_single_word_stays_in_o():
    # o='законная жена его' + одно слово остатка — остаётся в o
    f, i, o, rel, acts = repair_fields("Мария", "Шихайлова", "законная жена")
    assert o == "" and i == "Шихайлова"
    assert "законная" in rel.lower()


def test_r2_no_split_when_i_filled():
    # i уже заполнен — остаток остаётся в o целиком
    f, i, o, rel, acts = repair_fields("Ивановъ", "Иустиния",
                                       "жена его Ольга")
    assert i == "Иустиния" and o == "Ольга"


# ───────────────────────── R3: топонимы и титулы ──────────────────────

def test_r3_toponym_in_o():
    # 13-L: o='деревни нижне никитиной ста крестьянин'
    f, i, o, rel, acts = repair_fields("Матрона", "Михалина",
                                       "деревни нижне никитиной ста крестьянин")
    assert o == "" and i == "Михалина"
    assert any("toponym" in a for a in acts)


def test_r3_toponym_in_f():
    # 89-L: f='Села Урганчи крестьянина'
    f, i, o, rel, acts = repair_fields("Села Урганчи крестьянина",
                                       "Димитриева", "Сергиевъ")
    assert f == "" and i == "Димитриева" and o == "Сергиевъ"


def test_r3_preposition_o():
    # 54-R: o='съ псаломщикомъ'
    f, i, o, rel, acts = repair_fields("Аркадиенъ", "", "съ псаломщикомъ")
    assert o == ""


def test_r3_title_prefix():
    f, i, o, rel, acts = repair_fields("Иванъ", "Сергеевъ",
                                       "запасный солдатъ")
    assert o == "" and i == "Сергеевъ"


# ───────────────────────── R4: мусор ──────────────────────────────────

def test_r4_junk_short_tokens():
    # 79-R: i='и'
    f, i, o, rel, acts = repair_fields("деревни Сосновки", "и",
                                       "деревни Сосновки")
    assert i == "" and f == "" and o == ""


# ───────────────────────── модели и идемпотентность ───────────────────

def test_repair_person_model():
    p = Person2(f="", i="", o="Законная жена его Ольга Иоаннова",
                relation="", role="жена", source_lines=[17])
    acts = repair_person(p)
    assert acts
    assert p.i == "Ольга" and p.o == "Иоаннова"
    assert "законная" in p.relation.lower()


def test_repair_person_v1_no_relation_field():
    p = PersonV1(f="Вдова", i="Анна", o="Ивановна")
    acts = repair_person(p)
    assert acts
    assert p.f == "" and p.i == "Анна"


def test_repair_idempotent():
    f, i, o, rel, acts = repair_fields("Христофоровъ", "",
                                       "Законная жена его Ольга Иоаннова")
    f2, i2, o2, rel2, acts2 = repair_fields(f, i, o, rel)
    assert (f2, i2, o2) == (f, i, o)
    assert acts2 == []
