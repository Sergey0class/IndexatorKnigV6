# -*- coding: utf-8 -*-
"""Мост «новая ссылка FamilySearch → wc/cc» (ноябрь 2026).

Два уровня:
  1) context_from_image_json — чистый парсинг ответа бета-API
     (формы ответа сняты с живого ответа 2026-11-10 по ark 3:1:3QS7-99Z9-FSYT,
     collection 1931806 «Россия, Татарстанские метрические книги»);
  2) FsClientImpl.resolve_ark — HTTP-обвязка (без сети: _request подменяется).
"""
from __future__ import annotations

import pytest

from fsbooks.infra.fs.client import FsClientImpl, context_from_image_json


# Живой ответ (бета-JSON, links — dict по rel; именно так его читает
# рабочий image_href) → ожидаемый wc/cc.
SELF_HREF = ("https://www.familysearch.org/ark:/61903/3:1:3QS7-99Z9-FSYT"
             "?cc=1931806"
             "&wc=QPG2-9ZH%3A1047421501%2C1047529201%2C1047638301%2C1590452303")
LIVE_JSON = {
    "description": "sd_c_1931806",
    "links": {
        "self": {"href": SELF_HREF, "offset": 24, "results": 60},
        "next": {"href": "https://www.familysearch.org/ark:/61903/3:1:3QS7-89Z9-FS1V?cc=1931806"},
        "image-stream-image-dist": {
            "href": "https://beta.familysearch.org/service/records/storage/"
                    "dascloud/das/v2/TH-1951-36045-2636-96/dist.jpg"},
    },
    "sourceDescriptions": [
        {"id": "sd_c_1931806",
         "about": "https://familysearch.org/ark:/61903/3:1:3QS7-99Z9-FSYT?cc=1931806&wc=QPG2-9ZH%3A1047421501%2C1047529201%2C1047638301%2C1590452303",
         "resourceType": "http://gedcomx.org/DigitalArtifact"},
        {"id": "src_2",
         "about": "https://beta.familysearch.org/platform/records/waypoints/QPG2-9ZH:1047421501,1047529201,1047638301,1590452303?cc=1931806",
         "resourceType": "http://gedcomx.org/Collection",
         "titles": [{"lang": "en_US",
                     "value": "1908 г. Рождения, бракосочетания, смерти (Ф. 4, о. 176, д. 1384)"}]},
    ],
}
WC = "QPG2-9ZH:1047421501,1047529201,1047638301,1590452303"


# ───────────────────────── парсинг ответа ──────────────────────────────

@pytest.mark.char
def test_live_response_dict_links():
    r = context_from_image_json(LIVE_JSON, "3:1:3QS7-99Z9-FSYT")
    assert r["ok"] is True
    assert r["wc"] == WC
    assert r["cc"] == "1931806"
    assert r["offset"] == 24
    assert r["results"] == 60
    assert r["book_title"] == "1908 г. Рождения, бракосочетания, смерти (Ф. 4, о. 176, д. 1384)"


@pytest.mark.char
def test_gedcomx_list_links():
    """Стандартный gedcomx: links — список {rel, href, offset, results}."""
    js = dict(LIVE_JSON)
    js["links"] = [
        {"rel": "self", "href": SELF_HREF, "offset": 24, "results": 60},
        {"rel": "next", "href": "https://x/next"},
    ]
    r = context_from_image_json(js, "3:1:3QS7-99Z9-FSYT")
    assert r["ok"] is True
    assert r["wc"] == WC
    assert r["cc"] == "1931806"


@pytest.mark.char
def test_wc_from_source_descriptions_when_self_bare():
    """self без wc (koha-подобный ответ), но в about описания wc есть."""
    js = dict(LIVE_JSON)
    js["links"] = {"self": {"href": "https://www.familysearch.org/ark:/61903/3:1:3QS7-99Z9-FSYT?cc=1931806"}}
    r = context_from_image_json(js, "3:1:3QS7-99Z9-FSYT")
    assert r["ok"] is True
    assert r["wc"] == WC


@pytest.mark.char
def test_cc_fallbacks():
    """cc нет в self — берём из корневого описания sd_c_1931806."""
    js = dict(LIVE_JSON)
    js["links"] = {"self": {
        "href": "https://www.familysearch.org/ark:/61903/3:1:3QS7-99Z9-FSYT"
                "?wc=QPG2-9ZH%3A1047421501%2C1047529201"}}
    r = context_from_image_json(js, "3:1:3QS7-99Z9-FSYT")
    assert r["ok"] is True
    assert r["wc"] == "QPG2-9ZH:1047421501,1047529201"
    assert r["cc"] == "1931806"

    # и вариант без sd_c_: cc из ссылки на коллекцию в descriptor.resource
    js2 = dict(js)
    js2["description"] = "sd_da_1"
    js2["sourceDescriptions"] = [
        {"resourceType": "http://gedcomx.org/Collection",
         "titles": [{"value": "книга"}],
         "descriptor": {"resource": "/platform/records/collections/1931806"
                                    "?arkName=3:1:3QS7-99Z9-FSYT"}},
    ]
    r2 = context_from_image_json(js2, "3:1:3QS7-99Z9-FSYT")
    assert r2["ok"] is True
    assert r2["cc"] == "1931806"


@pytest.mark.char
def test_koha_catalog_image_without_context():
    """Библиотечная книга из каталога: образ есть, контекста wc нет
    (резолвится дальше в film-режим через DAS — см. test_resolve_ark_film)."""
    koha = {
        "description": "sd_da_1",
        "links": {
            "self": {"href": "https://familysearch.org/ark:/61903/3:1:3QSQ-G99H-C725"},
            "image-stream-image-dist": {
                "href": "https://beta.familysearch.org/service/records/storage/"
                        "dascloud/das/v2/TH-1942-28149-5124-64/dist.jpg"},
        },
        "sourceDescriptions": [
            {"about": "https://familysearch.org/ark:/61903/3:1:3QSQ-G99H-C725",
             "resourceType": "http://gedcomx.org/DigitalArtifact"},
        ],
    }
    r = context_from_image_json(koha, "3:1:3QSQ-G99H-C725")
    assert r["ok"] is False
    assert "без контекста" in r["error"]


# ───────────────────────── resolve_ark (HTTP-обвязка) ──────────────────

class FakeResp:
    def __init__(self, status_code=200, js=None, text=""):
        self.status_code = status_code
        self._js = js
        self.text = text

    def json(self):
        if self._js is None:
            raise ValueError("no json")
        return self._js


def _patch_request(monkeypatch, resp, capture=None):
    def fake(method, url, **kw):
        if capture is not None:
            capture.append((method, url, kw))
        return resp
    monkeypatch.setattr("fsbooks.infra.fs.client._request", fake)


def test_resolve_ark_ok(monkeypatch):
    cap: list = []
    _patch_request(monkeypatch, FakeResp(js=LIVE_JSON), cap)
    c = FsClientImpl(cookie="", token="", timeout=5)
    r = c.resolve_ark("3:1:3QS7-99Z9-FSYT")
    assert r["ok"] is True
    assert r["wc"] == WC
    assert r["cc"] == "1931806"
    method, url, kw = cap[0]
    assert method == "GET"
    assert url.endswith("/images/3:1:3QS7-99Z9-FSYT")
    assert kw["headers"]["Accept"] == "application/json"
    assert "Authorization" not in kw["headers"]          # анонимно
    assert kw.get("params") is None                      # cc_hint пуст


def test_resolve_ark_with_token_and_hint(monkeypatch):
    cap: list = []
    _patch_request(monkeypatch, FakeResp(js=LIVE_JSON), cap)
    c = FsClientImpl(cookie="", token="TOK", timeout=5)
    r = c.resolve_ark("3:1:3QS7-99Z9-FSYT", cc_hint="1931806")
    assert r["ok"] is True
    assert cap[0][2]["headers"]["Authorization"] == "Bearer TOK"
    assert cap[0][2]["params"] == {"cc": "1931806"}


def test_resolve_ark_series_ban(monkeypatch):
    """errorCode 15 (Incapsula) → SeriesBan → внятная ошибка, не трейс."""
    _patch_request(monkeypatch, FakeResp(
        status_code=403, js={"errorCode": "15", "description": "blocked"}))
    c = FsClientImpl(cookie="", token="", timeout=5)
    r = c.resolve_ark("3:1:3QS7-99Z9-FSYT")
    assert r["ok"] is False
    assert "бан" in r["error"]


def test_resolve_ark_network_error(monkeypatch):
    def boom(*a, **kw):
        raise OSError("conn reset")
    monkeypatch.setattr("fsbooks.infra.fs.client._request", boom)
    c = FsClientImpl(cookie="", token="", timeout=5)
    r = c.resolve_ark("3:1:3QS7-99Z9-FSYT")
    assert r["ok"] is False
    assert "не ответил" in r["error"]


# ─────────── KOHA (cat=koha:…): film-режим, книга = весь фильм ──────────

KOHA_JSON = {
    "description": "sd_da_1",
    "links": {
        "self": {},
        "image-node": {
            "href": "https://sg30p0.familysearch.org/service/records/storage/"
                    "dascloud/das/v2/TH-1971-28147-4300-73"},
        "image-stream-image-dist": {
            "href": "https://sg30p0.familysearch.org/service/records/storage/"
                    "dascloud/das/v2/TH-1971-28147-4300-73/dist.jpg"},
    },
    "sourceDescriptions": [
        {"about": "https://familysearch.org/ark:/61903/3:1:3QS7-L99H-4QPZ",
         "resourceType": "http://gedcomx.org/DigitalArtifact"},
    ],
}

PARENTS_XML = ('<parentsData xmlns="http://digitalarchive.familysearch.org/v1">'
               '<parents parentApid="TH-1961-28147-1223-84" nameSpace="dgs" '
               'childName="005477728_00001"/></parentsData>')


def test_resolve_ark_film_mode_for_koha(monkeypatch):
    """koha-ссылка: wc нет ни в ark-, ни в apid-контексте → книга = весь
    фильм (mode=film, film_dgs из DAS parents+name)."""
    def fake(method, url, **kw):
        if "/images/" in url:
            return FakeResp(js=KOHA_JSON)          # и ark, и apid — одинаковые
        if url.endswith("/parents"):
            return FakeResp(status_code=200, text=PARENTS_XML)
        if url.endswith("/name"):
            return FakeResp(status_code=200, text="dgs:005477728")
        raise AssertionError(f"unexpected url {url}")
    monkeypatch.setattr("fsbooks.infra.fs.client._request", fake)
    c = FsClientImpl(cookie="", token="", timeout=5)
    r = c.resolve_ark("3:1:3QS7-L99H-4QPZ")
    assert r["ok"] is True
    assert r["mode"] == "film"
    assert r["wc"] == ""
    assert r["apid"] == "TH-1971-28147-4300-73"
    assert r["film_dgs"] == "005477728"
    assert r["film_index"] == 1