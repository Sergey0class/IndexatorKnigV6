# -*- coding: utf-8 -*-
"""Problem 1 (итерация 4, 2026-11-11): режим group — grid/koha/olib-книги.

Живые кейсы (счётчики сайта → RMS-группы, оркестрация /records/images/
orchestration/, bearer = значение куки p0-…):
  • grid-фильм 005474232 (967 образов) = 11 групп [789,19,12,10,…],
    сумма 967; ссылки M99F-376/377/37F → 19 / 789 / 10;
  • olib-фильмы 005832076/77/78 → ровно одна группа 618/600/629;
  • koha-фильм 005477728 → 50 групп; поиск по imageArk даёт группу сида;
  • search(imageArk=сид) возвращает РОВНО группу сида с imageApids —
    упорядоченным списком apid-ов всей книги.
У этих книг нет вейпоинт-контекста в images-API (self пуст и по ark,
и по apid) — поэтому после waypoint-путей включается RMS-группа,
а при её отказе — режим «весь фильм».
ВАЖНО: на старых waypoint-фильмах группы RMS бывают неточны
(007441021: 230 при книге 232) — порядок путей это учитывает.
"""
from __future__ import annotations

import pytest

import fsbooks.infra.fs.client as cl
from fsbooks.infra.fs.client import FsClientImpl
from fsbooks.ports.fs import FSError, SeriesBan

FILM_APID = "TH-1961-28122-275-40"
FILM_DGS = "005474232"
TOTAL = 967
L4_ARK = "3:1:3QS7-8994-DWZ2"
L4_APID = "TH-1961-28122-5720-92"


def _apid(idx: int) -> str:
    return f"TH-G-{idx:05d}"


def _group(lo: int, n: int, gid: str = "M99F-376") -> dict:
    return {"id": gid, "title": "Метрическая книга (группа)",
            "imageGroupNumber": FILM_DGS, "childCount": n,
            "imageApids": [_apid(lo + i) for i in range(n)]}


class GridClient(FsClientImpl):
    """Фейк без сети: фильм 005474232, группа [lo..lo+n-1], без вейпоинтов."""

    def __init__(self, lo: int, n: int, groups: list[dict] | None = None):
        super().__init__(cookie="p0-test", token="", timeout=5)
        self.lo, self.n = lo, n
        self.groups = groups if groups is not None else [_group(lo, n)]
        self.search_inputs: list[dict] = []

    def image_context(self, ident, cc=""):
        if ident == L4_ARK:
            return {"ok": False, "wc": "", "cc": "", "offset": None,
                    "results": None, "apid": L4_APID, "book_title": ""}
        if str(ident).startswith("TH-"):
            return {"ok": False, "wc": "", "cc": "", "offset": None,
                    "results": None, "apid": str(ident), "book_title": ""}
        raise AssertionError(f"unexpected ident {ident}")

    def parents(self, apid):
        if apid == L4_APID:
            return FILM_APID, self.lo + 10
        return FILM_APID, int(str(apid).split("-")[-1])

    def film_children(self, film_apid):
        assert film_apid == FILM_APID
        return TOTAL, {i: _apid(i) for i in range(1, TOTAL + 1)}

    def _film_dgs(self, film_apid):
        return FILM_DGS

    def _orch_search(self, search_input):
        self.search_inputs.append(search_input)
        if "imageArk" in search_input:
            return list(self.groups)     # поиск по арку — группы фильма
        return list(self.groups)


class NoGroupClient(GridClient):
    def _orch_search(self, search_input):
        raise FSError("оркестрация групп не ответила: HTTP 403 "
                      "(www.familysearch.)")


# ── list_book_images: режим group ─────────────────────────────────────────

def test_group_mode_l4():
    """L4: группа [790..808] = 19 образов — как счётчик сайта."""
    c = GridClient(lo=790, n=19)
    info = c.list_book_images("", "2072090", ark=L4_ARK, pause=0,
                              group_id="M99F-376")
    assert info["mode"] == "group"
    assert info["total"] == 19
    assert info["group_id"] == "M99F-376"
    assert info["image_group_number"] == FILM_DGS
    assert info["film"]["dgs"] == FILM_DGS
    assert (info["film"]["lo"], info["film"]["hi"]) == (790, 808)
    assert info["film"]["images"] == TOTAL
    e = info["entries"]
    assert [x["n"] for x in e] == list(range(1, 20))
    assert e[0]["apid"] == _apid(790) and e[-1]["apid"] == _apid(808)
    assert e[0]["film_index"] == 790 and e[-1]["film_index"] == 808
    # один запрос оркестрации, ноль дополнительных images-API по образам
    assert len(c.search_inputs) == 1
    assert c.search_inputs[0] == {"imageArk": L4_ARK}


def test_group_mode_l5_and_l6():
    """L5: [1..789]=789; L6: [821..830]=10 — как счётчики сайта."""
    c = GridClient(lo=1, n=789, groups=[_group(1, 789, "M99F-377")])
    info = c.list_book_images("", "2072090", ark=L4_ARK, pause=0,
                              group_id="M99F-377")
    assert info["mode"] == "group" and info["total"] == 789
    assert (info["film"]["lo"], info["film"]["hi"]) == (1, 789)

    c6 = GridClient(lo=821, n=10, groups=[_group(821, 10, "M99F-37F")])
    info6 = c6.list_book_images("", "2072090", ark=L4_ARK, pause=0,
                                group_id="M99F-37F")
    assert info6["mode"] == "group" and info6["total"] == 10
    assert (info6["film"]["lo"], info6["film"]["hi"]) == (821, 830)


def test_group_selection_by_group_id_among_many():
    """Несколько групп на фильме: выбор по group_id из ссылки."""
    groups = [_group(1, 789, "M99F-377"), _group(790, 19, "M99F-376"),
              _group(821, 10, "M99F-37F")]
    c = GridClient(lo=790, n=19, groups=groups)
    info = c.list_book_images("", "2072090", ark=L4_ARK, pause=0,
                              group_id="M99F-37F")
    assert info["total"] == 10
    assert (info["film"]["lo"], info["film"]["hi"]) == (821, 830)


def test_group_fallback_to_film_mode():
    """Оркестрация отказала → книга = весь фильм (режим film, koha-путь)."""
    c = NoGroupClient(lo=790, n=19)
    info = c.list_book_images("", "2072090", ark=L4_ARK, pause=0)
    assert info["mode"] == "film"
    assert info["total"] == TOTAL
    assert info["entries"][0]["film_index"] == 1


def test_koha_cat_disables_group_mode():
    """cat=koha: просмотрщик FS считает ВЕСЬ фильм (живая проверка:
    749 = размер фильма при 50 RMS-группах) — группа не включается."""
    c = GridClient(lo=1, n=24)             # RMS дал бы группу [1..24]
    info = c.list_book_images("", "1931806", ark=L4_ARK, pause=0,
                              cat="koha:1348159")
    assert info["mode"] == "film" and info["total"] == TOTAL
    assert c.search_inputs == []           # RMS не вызывался


def test_group_no_cookie_skips_rms():
    """Без куки RMS не вызывается — сразу film-режим (анонимный путь)."""
    c = GridClient(lo=790, n=19)
    c.cookie, c.token = "", ""
    info = c.list_book_images("", "2072090", ark=L4_ARK, pause=0)
    assert info["mode"] == "film" and info["total"] == TOTAL
    assert c.search_inputs == []


def test_group_series_ban_reraises():
    """Бан серии из оркестрации наружу — верхний слой сделает паузу."""
    class BanClient(GridClient):
        def _orch_search(self, search_input):
            raise SeriesBan("403 — бан серии")
    c = BanClient(lo=790, n=19)
    with pytest.raises(SeriesBan):
        c.list_book_images("", "2072090", ark=L4_ARK, pause=0)


def test_waypoint_ctx_still_wins_over_rms():
    """Waypoint-контекст (пусть и по apid-у) приоритетнее RMS-группы:
    на старых фильмах группы бывают неточны (230 ≠ 232)."""
    c = GridClient(lo=447, n=232)
    WP = "S2PQ-W36:1302314903,1302318301,1302985602"

    def ctx_wp(ident, cc=""):
        if ident == L4_ARK:
            return {"ok": False, "wc": "", "cc": "", "apid": L4_APID}
        # по apid-у сида и по образам книги — вейпоинт; вне — другая книга
        idx = int(str(ident).replace("TH-G-", "").replace("-", "")[-5:]) \
            if str(ident).startswith("TH-G-") else 457
        if str(ident) == L4_APID or 447 <= idx <= 678:
            return {"ok": True, "wc": WP, "cc": "2156334",
                    "offset": min(max(idx - 447 + 1, 1), 232), "results": 232,
                    "apid": str(ident), "book_title": "1815 г. д. 3"}
        return {"ok": False, "wc": "", "cc": "", "apid": str(ident)}

    def parents_wp(apid):
        if apid == L4_APID:
            return FILM_APID, 457
        return FILM_APID, int(str(apid).split("-")[-1])

    c.image_context = ctx_wp
    c.parents = parents_wp
    info = c.list_book_images("", "2156334", ark=L4_ARK, pause=0)
    assert info["mode"] == "waypoint" and info["total"] == 232
    assert c.search_inputs == []            # RMS не понадобился


# ── resolve_ark: режим group ─────────────────────────────────────────────

def test_resolve_ark_group_mode(monkeypatch):
    """Нет вейпоинт-контекста → RMS-группа по арку → mode=group."""
    c = GridClient(lo=790, n=19)

    def fake_request(method, url, **kw):
        class R:
            status_code = 200
            def json(self):
                if method == "GET":
                    # images-API: без контекста, но с DAS-узлом
                    return {"links": {
                        "image-node": {"href": cl.DAS_API + L4_APID}}}
                # оркестрация
                assert kw.get("json_data", {}).get("variables") == {
                    "s": {"imageArk": L4_ARK}}
                return {"data": {"search": {"groups": [
                    {"id": "M99F-376", "title": "книга",
                     "imageGroupNumber": FILM_DGS, "childCount": 19,
                     "imageApids": [_apid(790 + i) for i in range(19)]}]}}}
        return R()

    monkeypatch.setattr(cl, "_request", fake_request)
    r = c.resolve_ark(L4_ARK, "")
    assert r["ok"] and r["mode"] == "group"
    assert r["group_id"] == "M99F-376"
    assert r["group_total"] == 19
    assert r["image_group_number"] == FILM_DGS


# ── rms_group_by_ark: формы запросов и разбор ─────────────────────────────

def test_rms_group_by_ark_selection(monkeypatch):
    """Выбор группы: по group_id, по содержанию apid, единственная."""
    calls: list[dict] = []

    def fake_request(method, url, **kw):
        class R:
            status_code = 200
            def json(self):
                si = kw["json_data"]["variables"]["s"]
                calls.append(si)
                if "imageArk" in si:
                    return {"data": {"search": {"groups": [
                        {"id": "M99F-999", "childCount": 5, "title": "чужая",
                         "imageGroupNumber": "X", "imageApids": ["TH-A"]},
                        {"id": "M99F-376", "childCount": 2, "title": "наша",
                         "imageGroupNumber": FILM_DGS,
                         "imageApids": ["TH-B1", "TH-B2"]}]}}}
                return {"data": {"search": {"groups": []}}}
        return R()

    monkeypatch.setattr(cl, "_request", fake_request)
    c = FsClientImpl(cookie="p0-x", token="", timeout=5)
    g = c.rms_group_by_ark(L4_ARK, group_id="M99F-376")
    assert g["ok"] and g["group_id"] == "M99F-376"
    assert g["apids"] == ["TH-B1", "TH-B2"] and g["total"] == 2
    assert g["title"] == "наша"
    # выбор по apid без group_id
    g2 = c.rms_group_by_ark(L4_ARK, apid="TH-A")
    assert g2["ok"] and g2["group_id"] == "M99F-999"


def test_rms_group_requires_cookie():
    c = FsClientImpl(cookie="", token="b0-x", timeout=5)
    with pytest.raises(FSError, match="кука fssessionid"):
        c.rms_group_by_ark(L4_ARK)


def test_rms_group_host_rotation_on_403(monkeypatch):
    """www 403 (Incapsula) → повтор на www-ru."""
    urls: list[str] = []

    def fake_request(method, url, **kw):
        urls.append(url)
        if "www-ru" not in url:
            class R403:
                status_code = 403
                text = "blocked"
            return R403()

        class R200:
            status_code = 200
            def json(self):
                return {"data": {"search": {"groups": [
                    {"id": "M99F-376", "childCount": 1, "title": "",
                     "imageGroupNumber": "D", "imageApids": ["TH-X"]}]}}}
        return R200()

    monkeypatch.setattr(cl, "_request", fake_request)
    c = FsClientImpl(cookie="p0-x", token="", timeout=5)
    g = c.rms_group_by_ark(L4_ARK)
    assert g["ok"] and g["apids"] == ["TH-X"]
    assert any("www-ru" in u for u in urls)


def test_rms_group_empty_apids_is_error(monkeypatch):
    class R:
        status_code = 200
        def json(self):
            return {"data": {"search": {"groups": [
                {"id": "M99F-1", "childCount": 3, "title": "",
                 "imageGroupNumber": "D", "imageApids": None}]}}}

    monkeypatch.setattr(cl, "_request",
                        lambda *a, **kw: R())
    c = FsClientImpl(cookie="p0-x", token="", timeout=5)
    g = c.rms_group_by_ark(L4_ARK)
    assert not g["ok"] and "imageApids" in g["error"]