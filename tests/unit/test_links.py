"""Characterization: app/fs.py::parse_link."""
from __future__ import annotations

import pytest

from app.fs import parse_link


@pytest.mark.char
def test_parse_full_viewer_url():
    url = ("https://www.familysearch.org/ark:/61903/3:1:3QS7-89Z9-X3BV"
           "?wc=QPXM-G5T%3A1047422401%2C1047506901&cc=1931806")
    r = parse_link(url)
    assert r["ok"] is True
    assert r["wc"] == "QPXM-G5T:1047422401,1047506901"
    assert r["cc"] == "1931806"


@pytest.mark.char
def test_parse_full_url_without_cc_uses_default():
    url = "https://www.familysearch.org/ark:/x?wc=AB12-3%3A1%2C2"
    r = parse_link(url, default_cc="9999")
    assert r["ok"] is True
    assert r["wc"] == "AB12-3:1,2"
    assert r["cc"] == "9999"


@pytest.mark.char
def test_parse_bare_wc():
    r = parse_link("S2PW-166:1302314903,1302314904")
    assert r["ok"] is True
    assert r["wc"] == "S2PW-166:1302314903,1302314904"


@pytest.mark.char
def test_parse_double_encoded_wc():
    url = "https://www.familysearch.org/ark:/x?wc=AB12-3%253A1%252C2%26cc%3D777"
    r = parse_link(url)
    assert r["ok"] is True
    assert r["cc"] == "777"


@pytest.mark.char
def test_parse_garbage_returns_error():
    assert parse_link("") == {"ok": False, "error": "пустая ссылка"}
    assert parse_link("просто текст").get("ok") is False
    assert "wc" in parse_link("https://example.com/no-wc").get("error", "").lower()


# ───────── новый формат FamilySearch (ноябрь 2026, view=explore) ────────

@pytest.mark.char
def test_parse_new_explore_url():
    """Новый просмотрщик: wc/cc убрали, есть ark в пути и groupId."""
    url = ("https://www.familysearch.org/ark:/61903/3:1:3QS7-99Z9-FSYT"
           "?view=explore&lang=en&groupId=M99K-6SW")
    r = parse_link(url)
    assert r["ok"] is True
    assert r["ark"] == "3:1:3QS7-99Z9-FSYT"
    assert r["group_id"] == "M99K-6SW"
    assert r["wc"] == ""
    assert r["cc"] == ""
    assert r["needs_resolve"] is True


@pytest.mark.char
def test_parse_new_koha_url():
    """Ссылка из каталога (cat=koha) — тоже ark, контекст даст бета-API."""
    url = ("https://www.familysearch.org/ark:/61903/3:1:3QSQ-G99H-C725"
           "?cat=koha%3A1348159&view=explore&grid=on&lang=en&groupId=M9K8-ZYG")
    r = parse_link(url)
    assert r["ok"] is True
    assert r["ark"] == "3:1:3QSQ-G99H-C725"
    assert r["group_id"] == "M9K8-ZYG"
    assert r["cat"] == "koha:1348159"
    assert r["needs_resolve"] is True


@pytest.mark.char
def test_parse_new_url_keeps_cc():
    """Новый формат с cc в query (переходные ссылки) — cc сохраняем."""
    url = "https://www.familysearch.org/ark:/61903/3:1:3QS7-892C-8G4B?i=140&cc=1865481"
    r = parse_link(url)
    assert r["ok"] is True
    assert r["needs_resolve"] is True
    assert r["cc"] == "1865481"
    assert r["ark"] == "3:1:3QS7-892C-8G4B"


@pytest.mark.char
def test_parse_groupid_without_ark_hints_to_open_book():
    r = parse_link("https://www.familysearch.org/search/images?groupId=M99K-6SW")
    assert r["ok"] is False
    assert "ark" in r["error"]


@pytest.mark.char
def test_parse_bare_ark():
    r = parse_link("3:1:3QS7-99Z9-FSYT")
    assert r["ok"] is True
    assert r["ark"] == "3:1:3QS7-99Z9-FSYT"
    assert r["needs_resolve"] is True


@pytest.mark.char
def test_old_format_still_wins_over_ark():
    """Старая ссылка с wc (иногда в ней есть и ark в пути) — wc важнее."""
    url = ("https://www.familysearch.org/ark:/61903/3:1:3QS7-89Z9-X3BV"
           "?wc=QPXM-G5T%3A1047422401%2C1047506901&cc=1931806")
    r = parse_link(url)
    assert r["ok"] is True
    assert r["wc"] == "QPXM-G5T:1047422401,1047506901"
    assert r["cc"] == "1931806"
    assert not r.get("needs_resolve")

# ─── форматы FamilySearch, discovered 2026-11-11 (проблема №1) ──────────

@pytest.mark.char
def test_parse_owc_old_viewer():
    """Старый просмотрщик /search/image/index?owc=… (e-mail-ссылки, цитаты):
    owc — та же waypoint-цепочка, что и wc."""
    url = ("https://www.familysearch.org/search/image/index"
           "?owc=MXVW-26D%3A987535601%2C987584001%2C987584021&cc=1931806")
    r = parse_link(url)
    assert r["ok"] is True
    assert r["wc"] == "MXVW-26D:987535601,987584001,987584021"
    assert r["cc"] == "1931806"


@pytest.mark.char
def test_parse_owc_collection_url_level():
    """owc-URL верхнего уровня коллекции (recapi/collections/{cc}/waypoints):
    конкретной книги нет — внятная ошибка."""
    url = ("https://www.familysearch.org/en/search/image/index"
           "?owc=https%3A%2F%2Fwww.familysearch.org%2Fservice%2Fcds%2Frecapi"
           "%2Fcollections%2F1475971%2Fwaypoints")
    r = parse_link(url)
    assert r["ok"] is False
    assert "коллекции" in r["error"]
    assert "1475971" in r["error"]


@pytest.mark.char
def test_parse_localized_ark_url():
    """Локализованный путь просмотрщика (/ru/ark:/…)."""
    url = ("https://www.familysearch.org/ru/ark:/61903/3:1:3QS7-99Z9-FSYT"
           "?view=explore&lang=ru&groupId=M99K-6SW")
    r = parse_link(url)
    assert r["ok"] is True
    assert r["ark"] == "3:1:3QS7-99Z9-FSYT"
    assert r["group_id"] == "M99K-6SW"
    assert r["needs_resolve"] is True


@pytest.mark.char
def test_parse_citation_format_without_groupid():
    """Формат цитаты нового просмотрщика: ark + view=explore, без groupId."""
    url = "https://www.familysearch.org/ark:/61903/3:1:3QHV-CQY9-5F56?view=explore"
    r = parse_link(url)
    assert r["ok"] is True
    assert r["ark"] == "3:1:3QHV-CQY9-5F56"
    assert r["group_id"] == ""
    assert r["needs_resolve"] is True


@pytest.mark.char
def test_parse_person_ark_record_link():
    """Образ из индексированной записи: personArk (1:1:) в query не мешает
    образу (3:1:) в пути."""
    url = ("https://www.familysearch.org/ark:/61903/3:1:S3HY-6P8F-75"
           "?view=index&personArk=%2Fark%3A%2F61903%2F1%3A1%3AMHHW-1XY"
           "&action=view")
    r = parse_link(url)
    assert r["ok"] is True
    assert r["ark"] == "3:1:S3HY-6P8F-75"
    assert r["needs_resolve"] is True


@pytest.mark.char
def test_parse_indexed_record_link_error():
    """Индексированная запись (1:1:) — не образ книги: конкретная ошибка."""
    url = "https://www.familysearch.org/ark:/61903/1:1:QKVN-99S7-9WV"
    r = parse_link(url)
    assert r["ok"] is False
    assert "запис" in r["error"]


@pytest.mark.char
def test_parse_images_search_results_error():
    """Explore Historical Images — страница поиска групп, не книга."""
    url = ("https://www.familysearch.org/records/images/beta/search-results"
           "?place=392663&lifeEvent=127179&page=1")
    r = parse_link(url)
    assert r["ok"] is False
    assert "поиска групп" in r["error"]


@pytest.mark.char
def test_parse_images_search_results_with_ign_error():
    """Поиск групп с imageGroupNumbers — подсказываем открыть группу."""
    url = ("https://www.familysearch.org/en/records/images/search-results"
           "?imageGroupNumbers=007150907")
    r = parse_link(url)
    assert r["ok"] is False
    assert "007150907" in r["error"]
    assert "3:1:" in r["error"]


@pytest.mark.char
def test_parse_catalog_link_error():
    """Ссылка на каталог — не книга."""
    r = parse_link("https://www.familysearch.org/search/catalog/2156334")
    assert r["ok"] is False
    assert "каталог" in r["error"]


@pytest.mark.char
def test_parse_collection_link_error():
    """Страница коллекции — не книга."""
    r = parse_link("https://www.familysearch.org/search/collection/1438024")
    assert r["ok"] is False
    assert "коллекции" in r["error"]


@pytest.mark.char
def test_parse_full_text_link_error():
    """Полнотекстовый поиск — не книга."""
    r = parse_link("https://www.familysearch.org/search/full-text?q=Ivanov")
    assert r["ok"] is False
    assert "полнотекст" in r["error"]


@pytest.mark.char
def test_parse_bare_image_viewer_without_owc_error():
    """Пустой просмотрщик /search/image/index без owc — внятная ошибка."""
    r = parse_link("https://www.familysearch.org/search/image/index?mode=g")
    assert r["ok"] is False
    assert "owc" in r["error"]