# -*- coding: utf-8 -*-
"""Problem 1 (итерация 3, 2026-11-11): полный список образов книги.

Живая разведка по трём книгам пользователя (все числа сверены с сайтом):
  • Казань «1908 г. д. 1384» (ark 3:1:3QS7-99Z9-FSYT): фильм 007438182
    (859 образов), книга = [737..859] = 123 образа = счётчик сайта.
    Книга разбита на ТРИ партии арков с РАЗНЫМИ ветками дерева
    (QPG2-9ZH/9C3/9KY, разные церкви-родители …7638301/…7607201/…7639801)
    и окнами [737..796] / [795..838] / [839..876→859].
  • linkB «1815 г. д. 3» (ark 3:1:3QS7-99ZS-DVXL, cc 2156334): фильм
    007441021 (909 образов), книга = [447..678] = 232 = сайт. ЛОВУШКА:
    образы #6–#446 — «двойники»: ЛИСТ вейпоинта тот же (1302985602),
    но ВТОРОЙ компонент цепочки другой (…1302349986,… / …1302319701,…).
  • koha-книги (cat=koha): вейпоинтов нет → книга = весь фильм
    (005477728, 749 образов), скачивание по apid без бета-токена.
Модель: книга = слияние окон соседних партий с одинаковым book_key()
(первые два вейпоинта + лист); см. fsbooks/infra/fs/client.py::book_key.
"""
from __future__ import annotations

import pytest

from fsbooks.infra.fs.client import (
    FsClientImpl,
    anchored_window,
    apid_from_image_json,
    book_key,
    parse_children_xml,
    parse_parents_xml,
)
from fsbooks.infra.fs.links import parse_link
from fsbooks.ports.fs import FSError

CC = "1931806"
WP_BOOK = "1590452303"                    # вейпоинт книги д.1384
WC_A = f"QPG2-9ZH:1047421501,1047529201,1047638301,{WP_BOOK}"
WC_B = f"QPG2-9C3:1047421501,1047529201,1047607201,{WP_BOOK}"
WC_C = f"QPG2-9KY:1047421501,1047529201,1047639801,{WP_BOOK}"
WC_PREV = "QPG2-98D:1047421501,1047529201,1047601013,1590452201"  # другая книга

FSYT = "3:1:3QS7-99Z9-FSYT"              # №760 фильма — сид из ссылки
FSYT_APID = "TH-1951-36045-2636-96"
FILM_APID = "TH-1951-36044-19013-83"
TOTAL = 859


def _apid(idx: int) -> str:
    return f"TH-FILM-{idx:05d}"


def _img_json(wc: str, offset: int, results: int, apid: str) -> dict:
    return {"ok": bool(wc), "wc": wc, "cc": CC if wc else "",
            "offset": offset, "results": results, "apid": apid,
            "book_title": "1908 г. … д. 1384" if wc else ""}


class KazanClient(FsClientImpl):
    """Фейк без сети: контексты по apid-ам фильма 007438182 (см. разведку)."""

    def __init__(self):
        super().__init__(cookie="", token="", timeout=5)
        self.ctx_calls: list[str] = []

    def image_context(self, ident, cc=""):
        self.ctx_calls.append(ident)
        if ident in (FSYT, "3:1:3QS7-99Z9-F39Q"):
            # сиды: арк из ссылки (№760, offset 24) и первый арк партии A
            # из старого манифеста (№737, offset 1)
            off = 24 if ident == FSYT else 1
            return _img_json(WC_A, off, 60, FSYT_APID if ident == FSYT
                             else _apid(737))
        if not str(ident).startswith("TH-FILM-"):
            raise AssertionError(f"unexpected ident {ident}")
        idx = int(str(ident).split("-")[-1])
        if idx == 736:
            return _img_json(WC_PREV, 117, 117, _apid(idx))    # другая книга
        if 737 <= idx <= 796:
            return _img_json(WC_A, idx - 737 + 1, 60, _apid(idx))
        if 797 <= idx <= 838:
            # партия B покрывает [795..838], но 795–796 отвечают контекстом
            # A (как в реале); для 797 offset = 3 (живые данные)
            return _img_json(WC_B, idx - 795 + 1, 44, _apid(idx))
        if 839 <= idx <= 859:
            return _img_json(WC_C, idx - 839 + 1, 38, _apid(idx))
        return _img_json(WC_PREV, idx - 860 + 1, 999, _apid(idx))

    def parents(self, apid):
        if apid == FSYT_APID:
            return FILM_APID, 760
        if apid == _apid(737):
            return FILM_APID, 737
        assert apid.startswith("TH-FILM-"), apid
        return FILM_APID, int(apid.split("-")[-1])

    def film_children(self, film_apid):
        assert film_apid == FILM_APID
        return TOTAL, {i: _apid(i) for i in range(1, TOTAL + 1)}

    def _film_dgs(self, film_apid):
        return "007438182"


# ─────────────────── сценарий Казани: 3 партии → 123 ─────────────────────

def test_kazan_full_book_123_images():
    c = KazanClient()
    info = c.list_book_images("", CC, ark=FSYT, pause=0)
    assert info["mode"] == "waypoint"
    assert info["total"] == 123                       # как в просмотрщике
    assert info["film"] == {"dgs": "007438182", "lo": 737, "hi": 859,
                            "images": TOTAL}
    entries = info["entries"]
    assert entries[0] == {"n": 1, "apid": _apid(737), "film_index": 737}
    assert entries[59]["film_index"] == 796           # конец партии A
    assert entries[60]["film_index"] == 797           # начало партии B
    assert entries[-1] == {"n": 123, "apid": _apid(859), "film_index": 859}
    # две партии сверх окна сида найдены поглощением окон: пробы только
    # по соседям-границам (#736 — чужая книга снизу, #797 и #839 — свои
    # партии) плюс выборочный контроль непрерывности
    probed = {i for i in c.ctx_calls if i != FSYT}
    assert _apid(736) in probed                       # низ: другая книга
    assert _apid(797) in probed and _apid(839) in probed
    assert len(probed) <= 15, sorted(probed)


def test_kazan_seed_from_first_ark_of_batch():
    """Тот же результат, если сид — первый арк старого манифеста (без ark
    в манифесте): границы книги те же [737..859]."""
    c = KazanClient()
    info = c.list_book_images("", CC, ark="3:1:3QS7-99Z9-F39Q", pause=0)
    assert info["total"] == 123
    assert info["film"]["lo"] == 737 and info["film"]["hi"] == 859


# ─────────────────── linkB: «двойники» снизу, книга [447..678] ────────────

LINKB_WP = "S2PQ-W36:1302314903,1302318301,1302985602"        # книга
LINKB_TWIN1 = "S2PQ-W3F:1302314903,1302349986,1302985602"    # двойник #6
LINKB_TWIN2 = "S2PQ-W3F:1302314903,1302319701,1302985602"    # двойник #446
LINKB_NEXT = "S2PQ-W36:1302314903,1302325301,1302986302"     # «1816 г.»


class LinkBClient(FsClientImpl):
    """Живая структура фильма 007441021 (909 образов, разведка 2026-11-11):
      [1..5]    — лидеры фильма, контекста нет;
      [6..170]  — «двойник» с цепочкой …1302349986 (лист тот же!);
      [171..446] — «двойник» с цепочкой …1302319701 (лист тот же!);
      [447..678] — КНИГА «1815 г. д. 3» (полная цепочка = LINKB_WP);
      [679..699] — разделители/пусто (контекста нет);
      [700..909] — следующая книга («1816 г.», другая цепочка).
    """

    def __init__(self):
        super().__init__(cookie="", token="", timeout=5)
        self.ctx_calls: list[str] = []

    def image_context(self, ident, cc=""):
        self.ctx_calls.append(str(ident))
        s = str(ident)
        if s == "3:1:3QS7-99ZS-DVXL":
            return _img_json(LINKB_WP, 1, 232, "TH-B-00447")
        assert s.startswith("TH-B-0"), s
        idx = int(s.split("-")[-1])
        if 447 <= idx <= 678:
            return _img_json(LINKB_WP, idx - 447 + 1, 232, s)
        if 171 <= idx <= 446:
            # окно мусорное (не заякорено) — алгоритм не должен ему верить
            return _img_json(LINKB_TWIN2, idx - 171 + 1, 276, s)
        if 6 <= idx <= 170:
            return _img_json(LINKB_TWIN1, idx + 224, 394, s)
        if 700 <= idx <= 909:
            return _img_json(LINKB_NEXT, idx - 700 + 1, 2066, s)
        return {"ok": False, "wc": "", "cc": "", "apid": s,
                "book_title": ""}

    def parents(self, apid):
        assert str(apid).startswith("TH-B-0"), apid
        return "TH-BFILM", int(str(apid).split("-")[-1])

    def film_children(self, film_apid):
        return 909, {i: f"TH-B-{i:05d}" for i in range(1, 910)}

    def _film_dgs(self, film_apid):
        return "007441021"


def test_linkb_book_232_not_twins():
    """Книга «1815 г. д. 3» = [447..678] = 232 образа, как на сайте.
    «Двойники» снизу (#6–#446) при ТОМ ЖЕ листе вейпоинта отличаются
    ВТОРЫМ компонентом цепочки — book_key() их отсекает (баг итерации
    2 давал 673). Сверху книгу замыкает разделитель #679 без контекста.
    """
    c = LinkBClient()
    info = c.list_book_images("", "2156334", ark="3:1:3QS7-99ZS-DVXL",
                              pause=0)
    assert info["mode"] == "waypoint"
    assert info["total"] == 232
    assert info["film"]["lo"] == 447 and info["film"]["hi"] == 678
    assert info["film"]["dgs"] == "007441021"
    assert info["entries"][0]["film_index"] == 447
    assert info["entries"][-1] == {"n": 232, "apid": "TH-B-00678",
                                   "film_index": 678}
    # двойник-сосед и разделитель опрошены ровно по одному разу
    probed = set(c.ctx_calls)
    assert "TH-B-00446" in probed                    # сосед-двойник снизу
    assert "TH-B-00679" in probed                    # разделитель сверху
    assert len(c.ctx_calls) <= 15, c.ctx_calls


def test_linkb_seed_from_wc_listing():
    """Старый формат ссылки (wc= без ark): сид — первый арк листинга
    вейпоинта (у linkB листинг полон: 232 арка, первый = DVXL)."""
    c = LinkBClient()
    c.list_arks = lambda wc, cc, pause=1.5, stop=None: ["3:1:3QS7-99ZS-DVXL"]
    info = c.list_book_images(LINKB_WP, "2156334", ark="", pause=0)
    assert info["total"] == 232
    assert info["film"]["lo"] == 447 and info["film"]["hi"] == 678


# ─────────────────── koha: film-режим, весь фильм ────────────────────────

class KohaFilmClient(FsClientImpl):
    def __init__(self):
        super().__init__(cookie="", token="", timeout=5)

    def image_context(self, ident, cc=""):
        return {"ok": False, "wc": "", "cc": "", "apid": "TH-K-0001",
                "book_title": ""}                      # контекста нет

    def parents(self, apid):
        return "TH-KFILM", 1

    def film_children(self, film_apid):
        return 749, {i: f"TH-K-{i:05d}" for i in range(1, 750)}

    def _film_dgs(self, film_apid):
        return "005477728"


def test_koha_film_mode_whole_film():
    c = KohaFilmClient()
    info = c.list_book_images("", "", ark="3:1:3QS7-L99H-4QPZ", pause=0)
    assert info["mode"] == "film"
    assert info["total"] == 749
    assert info["film"]["dgs"] == "005477728"
    assert info["entries"][0] == {"n": 1, "apid": "TH-K-00001",
                                  "film_index": 1}
    assert info["entries"][-1]["n"] == 749


# ─────────────────── сбои непрерывности → линейный пересканир ───────────────

class HoleClient(FsClientImpl):
    """Патология: у партии окна [10..20] и [14..22] (перекрытие), но
    внутри живут «дыры» — #16 и #20 с чужим контекстом. Спот-проверка
    ловит дыру, включается линейный скан вокруг сида → непрерывный
    отрезок [17..19]."""

    WC = "WCX:A,B"
    def __init__(self):
        super().__init__(cookie="", token="", timeout=5)
        self.ctx_calls = 0

    def image_context(self, ident, cc=""):
        self.ctx_calls += 1
        s = str(ident)
        if s == "SEED":                      # #18, партия [14..22]
            return _img_json(self.WC, 5, 9, "TH-H-00018")
        idx = int(s.split("-")[-1])
        if 10 <= idx <= 20 and idx not in (16, 20):
            return _img_json(self.WC, idx - 9, 11, s)   # партия [10..20]
        if 14 <= idx <= 22:
            return _img_json("WCX:A,D", idx - 13, 9, s)  # партия [14..22]
        return _img_json("WCY:OTHER", 1, 1, s)

    def parents(self, apid):
        return "TH-HFILM", (18 if str(apid) == "TH-H-00018"
                             else int(str(apid).split("-")[-1]))

    def film_children(self, film_apid):
        return 30, {i: f"TH-H-{i:05d}" for i in range(1, 31)}

    def _film_dgs(self, film_apid):
        return "000000001"


def test_noncontiguous_falls_back_to_linear_scan():
    c = HoleClient()
    info = c.list_book_images("", "cc", ark="SEED", pause=0)
    # вокруг сида #18 непрерывный кусок книги = [17..19] (дыры #16 и #20)
    assert info["total"] == 3
    assert info["film"]["lo"] == 17 and info["film"]["hi"] == 19
    assert info["entries"][0]["film_index"] == 17
    assert info["entries"][-1]["film_index"] == 19
    # и расширение, и споты, и линейный скан действительно были
    assert c.ctx_calls > 5, c.ctx_calls


def test_stop_flag_interrupts_probing():
    c = LinkBClient()
    stop = {"n": 0}

    def maybe_stop():
        stop["n"] += 1
        return stop["n"] > 3                 # быстро «жмём стоп»

    with pytest.raises(FSError, match="остановлено"):
        c.list_book_images("", "2156334", ark="3:1:3QS7-99ZS-DVXL",
                           stop=maybe_stop, pause=0)


# ─────────────────── DAS-парсеры (живые формы ответов) ───────────────────

def test_parse_parents_xml_live():
    xml = ('<parentsData xmlns="http://digitalarchive.familysearch.org/v1">'
           '<parents parentApid="TH-1951-36044-19013-83" nameSpace="dgs" '
           'childName="007438182_00760"/></parentsData>')
    assert parse_parents_xml(xml) == ("TH-1951-36044-19013-83", 760)


def test_parse_children_xml_live():
    xml = ('<childrenData xmlns="http://digitalarchive.familysearch.org/v1" '
           'position="859" baseUrl="https://x">'
           '<children name="007438182_00001" apid="TH-1" order="1"/>'
           '<children name="007438182_00002" apid="TH-2" order="2"/>'
           '<templates name="dz-image" template="https://x/{id}"/>'
           '</childrenData>')
    total, kids = parse_children_xml(xml)
    assert total == 2
    assert kids == {1: "TH-1", 2: "TH-2"}


def test_apid_from_image_json():
    js = {"links": {"image-node": {"href": "https://sg30p0.familysearch.org"
                                    "/service/records/storage/dascloud/das"
                                    "/v2/TH-1951-36045-2636-96"}}}
    assert apid_from_image_json(js) == "TH-1951-36045-2636-96"
    assert apid_from_image_json({"links": {}}) == ""


# ──────────── форматы ссылок пользователя (2026-11-11) ──────────────────

LINK_A = ("https://www.familysearch.org/ark:/61903/3:1:3QS7-L99H-4QPZ"
          "?cat=koha%3A1348159&view=explore&grid=on&lang=ru&groupId=M9K8-67X")
LINK_B = ("https://www-ru.familysearch.org/ark:/61903/3:1:3QS7-99ZS-DVXL"
          "?wc=S2PQ-W36%3A1302314903%2C1302318301%2C1302985602%26cc%3D2156334"
          "&cc=2156334&lang=ru&i=0&groupId=2156334")


def test_link_a_koha_explore_grid():
    r = parse_link(LINK_A)
    assert r["ok"] is True
    assert r["ark"] == "3:1:3QS7-L99H-4QPZ"
    assert r["group_id"] == "M9K8-67X"
    assert r["cat"] == "koha:1348159"
    assert r["needs_resolve"] is True


def test_link_b_www_ru_composite_wc():
    r = parse_link(LINK_B)
    assert r["ok"] is True
    assert r["wc"] == "S2PQ-W36:1302314903,1302318301,1302985602"
    assert r["cc"] == "2156334"


def test_no_seed_raises():
    c = FsClientImpl(cookie="", token="", timeout=5)
    with pytest.raises(FSError, match="нет ни ark, ни wc"):
        c.list_book_images("", "", ark="", arks=None)


# ─────────────────── book_key / anchored_window (живые данные) ────────────

def test_book_key_kazan_batches_same_book():
    """Три партии д.1384 (QPG2-9ZH/9C3/9KY, разные церкви-родители) —
    один ключ: первые два вейпоинта и лист совпадают."""
    a = book_key("QPG2-9ZH:1047421501,1047529201,1047638301,1590452303")
    b = book_key("QPG2-9C3:1047421501,1047529201,1047607201,1590452303")
    c = book_key("QPG2-9KY:1047421501,1047529201,1047639801,1590452303")
    assert a == b == c == ("1047421501", "1047529201", "1590452303")


def test_book_key_linkb_twins_other_book():
    """«Двойники» linkB: лист тот же, второй компонент другой — ЧУЖАЯ
    книга; сосед снизу (двойник) и «1816 г.» не сливаются с книгой."""
    book = book_key("S2PQ-W36:1302314903,1302318301,1302985602")
    twin2 = book_key("S2PQ-W3F:1302314903,1302319701,1302985602")
    twin1 = book_key("S2PQ-W3F:1302314903,1302349986,1302985602")
    next_book = book_key("S2PQ-W36:1302314903,1302325301,1302986302")
    assert book == ("1302314903", "1302318301", "1302985602")
    assert twin2 != book and twin1 != book and next_book != book


def test_book_key_degenerate():
    assert book_key("") is None
    assert book_key("текст без двоеточия") is None
    assert book_key("CODE:") is None
    assert book_key("CODE:LEAF") == ("LEAF", "", "LEAF")


def test_anchored_window_live_values():
    # казанский сид: off=24, res=60, #760 → [737..796]
    assert anchored_window({"offset": 24, "results": 60}, 760) == (737, 796)
    # партия B: off=3, res=44, #797 → [795..838]
    assert anchored_window({"offset": 3, "results": 44}, 797) == (795, 838)
    # партия C выходит за конец фильма: конец 876 (клип делает вызывающий)
    assert anchored_window({"offset": 1, "results": 38}, 839) == (839, 876)
    # мусорное окно двойника #6: off=230, res=394 → [-223..170] клипится
    assert anchored_window({"offset": 230, "results": 394}, 6) == (1, 170)
    # окно, не содержащее образ — мусор (start > idx)
    assert anchored_window({"offset": 100, "results": 5}, 10) is None
    # нет offset/results — нет окна
    assert anchored_window({}, 100) is None
    assert anchored_window({"offset": None, "results": None}, 100) is None