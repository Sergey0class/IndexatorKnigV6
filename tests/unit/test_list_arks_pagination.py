# -*- coding: utf-8 -*-
"""list_arks: честная пагинация (баг «60/60 при 100+ образах», 2026-11-10).

«results» в self-ссылке waypoints-ответа — РАЗМЕР СТРАНИЦЫ (обычно 60),
а не общее число образов. Форма ответа снята с живого прогона 2026-11-10
(app.log: «list_arks: +60 (всего 60 из 60)» при книге, где образов 100+).
Сеть не трогаем: _wp_json/_wp_json_url подменяются monkeypatch'ем.
"""
from __future__ import annotations

import pytest

from fsbooks.infra.fs.client import FsClientImpl
from fsbooks.ports.fs import FSError


def _wp_page(arks: list[str], *, results: int = 60,
             next_href: str = "") -> dict:
    links: dict = {"self": {"href": "https://x/wp", "results": results}}
    if next_href:
        links["next"] = {"href": next_href}
    return {
        "links": links,
        "sourceDescriptions": [
            {"about": f"https://familysearch.org/ark:/61903/{a}",
             "resourceType": "http://gedcomx.org/DigitalArtifact"}
            for a in arks
        ],
    }


def _arks(n: int, first: int = 1) -> list[str]:
    return [f"3:1:3QS7-99Z9-F{first + i:04d}" for i in range(n)]


class WpMock:
    """Страницы по start=<int> и по готовым URL (rel=next)."""

    def __init__(self, pages_by_start: dict | None = None,
                 pages_by_url: dict | None = None):
        self.by_start = pages_by_start or {}
        self.by_url = pages_by_url or {}
        self.calls: list = []

    def wp(self, wc: str, cc: str, start: int = 0) -> dict:
        self.calls.append(("start", start))
        return self.by_start.get(start, _wp_page([]))

    def wp_url(self, url: str) -> dict:
        self.calls.append(("url", url))
        return self.by_url.get(url, _wp_page([]))


def _client(monkeypatch, mock: WpMock) -> FsClientImpl:
    c = FsClientImpl(cookie="", token="", timeout=5)
    monkeypatch.setattr(c, "_wp_json", mock.wp)
    monkeypatch.setattr(c, "_wp_json_url", mock.wp_url)
    return c


WC, CC = "QPG2-9ZH:1047421501", "1931806"


def test_pagination_beyond_page_size(monkeypatch):
    """results=60 — размер страницы: качаем и вторую (45 образов → 105)."""
    mock = WpMock(pages_by_start={
        0: _wp_page(_arks(60)),
        60: _wp_page(_arks(45, first=61)),
    })
    c = _client(monkeypatch, mock)
    arks = c.list_arks(WC, CC, pause=0)
    assert len(arks) == 105
    assert mock.calls == [("start", 0), ("start", 60), ("start", 105)]


def test_pagination_follows_next_link(monkeypatch):
    """Есть rel=next — идём по нему, а не по start."""
    mock = WpMock(
        pages_by_start={
            0: _wp_page(_arks(60),
                        next_href="https://www.familysearch.org/platform/"
                                  "records/waypoints/X?cc=1931806&start=60"),
        },
        pages_by_url={
            "https://www.familysearch.org/platform/records/waypoints/X"
            "?cc=1931806&start=60": _wp_page(_arks(30, first=61)),
        })
    c = _client(monkeypatch, mock)
    arks = c.list_arks(WC, CC, pause=0)
    assert len(arks) == 90
    assert ("url", "https://www.familysearch.org/platform/records/waypoints/"
                   "X?cc=1931806&start=60") in mock.calls


def test_pagination_relative_next_link(monkeypatch):
    """next-ссылка относительная — достраиваем от WP_API."""
    mock = WpMock(
        pages_by_start={
            0: _wp_page(_arks(60), next_href="/platform/records/waypoints/"
                                             "X?start=60"),
        },
        pages_by_url={
            "https://www.familysearch.org/platform/records/waypoints/"
            "X?start=60": _wp_page(_arks(10, first=61)),
        })
    c = _client(monkeypatch, mock)
    arks = c.list_arks(WC, CC, pause=0)
    assert len(arks) == 70


def test_pagination_stops_on_repeated_page(monkeypatch):
    """start не листается (возвращают ту же страницу) — не зацикливаемся."""
    mock = WpMock(pages_by_start={
        0: _wp_page(_arks(60)),
        # «вторая страница» — те же 60 арков
        60: _wp_page(_arks(60)),
    })
    c = _client(monkeypatch, mock)
    arks = c.list_arks(WC, CC, pause=0)
    assert len(arks) == 60
    assert len(mock.calls) == 2            # 0 и 60, дальше сами бросили


def test_pagination_next_loop_stops(monkeypatch):
    """Зацикленная next-ссылка — seen-фильтр останавливает."""
    url = "https://www.familysearch.org/platform/records/waypoints/X"
    mock = WpMock(
        pages_by_start={0: _wp_page(_arks(60), next_href=url)},
        pages_by_url={url: _wp_page(_arks(60), next_href=url)})
    c = _client(monkeypatch, mock)
    arks = c.list_arks(WC, CC, pause=0)
    assert len(arks) == 60
    assert len(mock.calls) == 2


def test_stop_event_raises(monkeypatch):
    mock = WpMock(pages_by_start={0: _wp_page(_arks(60))})
    c = _client(monkeypatch, mock)
    stopped = iter([False, True])
    with pytest.raises(FSError, match="остановлено"):
        c.list_arks(WC, CC, pause=0, stop=lambda: next(stopped))


def test_empty_film_raises(monkeypatch):
    mock = WpMock(pages_by_start={0: _wp_page([])})
    c = _client(monkeypatch, mock)
    with pytest.raises(FSError, match="ни одного образа"):
        c.list_arks(WC, CC, pause=0)