# -*- coding: utf-8 -*-
"""v6.3.3 (FIX-C): groupId из ссылки просмотрщика — приоритет при резолве.

Инцидент 2026-11-20 (журнал багов, п.1): ссылка
…/ark:/61903/3:1:3QS7-99Z9-XZJZ?groupId=M99K-XZX указывает на
книгу-контейнер «Ф. 4, о. 1 доп., д. 24» (688 образов), но resolve_ark
игнорировал groupId и резолвил по вейпоинту самого арка — годовой раздел
QPDP-G6Q [1..68]. Пользователь просил всю книгу/диапазон — получал
«только сначала и 68 страниц».

Здесь: резолв с group_id → RMS-группа (mode=group); группа не нашлась →
прозрачный откат на вейпоинт арка (как прежде, с предупреждением в лог).
"""
from __future__ import annotations

import pytest

from fsbooks.infra.fs.client import FsClientImpl
from tests.unit.test_fs_resolve_ark import LIVE_JSON, WC, FakeResp


def _patch_request(monkeypatch, resp):
    monkeypatch.setattr(
        "fsbooks.infra.fs.client._request",
        lambda method, url, **kw: resp)


@pytest.fixture()
def rms_client(monkeypatch):
    """Клиент с кукой и подменённой RMS-оркестрацией (без сети)."""
    _patch_request(monkeypatch, FakeResp(js=LIVE_JSON))
    c = FsClientImpl(cookie="fssessionid=COOKIE", token="", timeout=5)
    return c


def test_group_id_selects_rms_group(rms_client, monkeypatch):
    """groupId из ссылки найден в RMS → mode=group, книга = группа
    (те самые 688 образов), а не раздел арка [1..68]."""
    calls: list[dict] = []

    def fake_rms(ark, group_id="", apid=""):
        calls.append({"ark": ark, "group_id": group_id, "apid": apid})
        return {"ok": True, "group_id": "M99K-XZX", "apids": ["A1", "A2"],
                "total": 688, "image_group_number": "007437584",
                "title": "Ф. 4, о. 1 доп., д. 24 (Ефановка)"}

    monkeypatch.setattr(rms_client, "rms_group_by_ark", fake_rms)
    r = rms_client.resolve_ark("3:1:3QS7-99Z9-XZJZ", "1931806",
                               group_id="M99K-XZX")
    assert r["ok"] is True
    assert r["mode"] == "group", r
    assert r["group_id"] == "M99K-XZX"
    assert r["group_total"] == 688
    assert r["requested_group_id"] == "M99K-XZX"
    assert r["wc"] == ""                      # вейпоинт арка не используется
    # RMS искался с group_id из ссылки
    assert calls and calls[0]["group_id"] == "M99K-XZX"


def test_group_id_not_found_falls_back_to_waypoint(rms_client, monkeypatch):
    """RMS не знает такую группу ( waypoint-узел или опечатка) → прежний
    путь: вейпоинт арка, ok=True, wc на месте — скачивание не ломается."""
    def fake_rms(ark, group_id="", apid=""):
        # по apid нашлась ДРУГАЯ группа (годовой раздел) — расходимся
        # с запрошенной: использовать нельзя (RMS бывает неточен)
        return {"ok": True, "group_id": "QPDP-G6Q", "apids": ["A1"],
                "total": 68, "image_group_number": "007437584",
                "title": "1871 г."}

    monkeypatch.setattr(rms_client, "rms_group_by_ark", fake_rms)
    r = rms_client.resolve_ark("3:1:3QS7-99Z9-XZJZ", "1931806",
                               group_id="M99K-XZX")
    assert r["ok"] is True
    assert r["mode"] == "waypoint", r
    assert r["wc"] == WC                     # раздел арка, как прежде


def test_group_id_rms_error_falls_back(rms_client, monkeypatch):
    """RMS упал (сеть/бан без SeriesBan) → тихий откат на вейпоинт."""
    def boom(*a, **kw):
        raise OSError("orch down")

    monkeypatch.setattr(rms_client, "rms_group_by_ark", boom)
    r = rms_client.resolve_ark("3:1:3QS7-99Z9-XZJZ", "1931806",
                               group_id="M99K-XZX")
    assert r["ok"] is True
    assert r["mode"] == "waypoint"


def test_no_group_id_no_rms_call(rms_client, monkeypatch):
    """Без groupId (старые ссылки/цитаты) RMS не дёргается вовсе."""
    calls: list = []

    def fake_rms(*a, **kw):
        calls.append(1)
        return {}

    monkeypatch.setattr(rms_client, "rms_group_by_ark", fake_rms)
    r = rms_client.resolve_ark("3:1:3QS7-99Z9-FSYT", "1931806")
    assert r["ok"] is True
    assert r["mode"] == "waypoint"
    assert calls == []


def test_no_cookie_group_branch_skipped(monkeypatch):
    """Без куки RMS-оркестрация недоступна — группа не спрашивается,
    вейпоинт как прежде (анонимный резолв продолжает работать)."""
    _patch_request(monkeypatch, FakeResp(js=LIVE_JSON))
    c = FsClientImpl(cookie="", token="", timeout=5)
    calls: list = []

    def fake_rms(*a, **kw):
        calls.append(1)
        return {}

    monkeypatch.setattr(c, "rms_group_by_ark", fake_rms)
    r = c.resolve_ark("3:1:3QS7-99Z9-XZJZ", "1931806",
                      group_id="M99K-XZX")
    assert r["ok"] is True
    assert r["mode"] == "waypoint"
    assert calls == []


def test_koha_group_branch_skipped(rms_client, monkeypatch):
    """koha-ссылки: группа = весь фильм, RMS-группа не включается."""
    calls: list = []

    def fake_rms(*a, **kw):
        calls.append(1)
        return {}

    monkeypatch.setattr(rms_client, "rms_group_by_ark", fake_rms)
    # koha-ответ: без вейпоинт-контекста (упадёт ниже в film-режим —
    # но без обращения к RMS; здесь проверяем только сам фильтр)
    try:
        rms_client.resolve_ark("3:1:3QSQ-G99H-C725", "1931806",
                               cat="koha:1348159", group_id="M9K8-ZYG")
    except Exception:
        pass                                 # film-режим требует DAS-моки
    assert calls == [], "koha не должен звать RMS по group_id"
