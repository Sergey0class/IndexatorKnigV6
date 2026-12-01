# -*- coding: utf-8 -*-
"""Разбор ссылок FamilySearch (все актуальные форматы, ноябрь 2026).

1:1 с app/fs.py::parse_link (реэкспорт).

Форматы FamilySearch (собраны по живым ссылкам и материалам 2024–2026;
см. CHANGES_v4.md / лог app.log 2026-11-10):

РАБОЧИЕ (книга/фильм):
  1) старый просмотрщик, wc в query:
     https://www.familysearch.org/ark:/61903/3:1:3QS7-89Z9-X3BV?wc=QPXM-G5T%3A1047422401%2C1047506901&cc=1931806
  2) старый просмотрщик, owc (e-mail-ссылки и старые цитаты; значение —
     та же waypoint-цепочка, что и wc):
     https://www.familysearch.org/search/image/index?owc=MXVW-26D%3A987535601%2C987584001&cc=1931806
  3) новый просмотрщик (view=explore, wc/cc убраны):
     https://www.familysearch.org/ark:/61903/3:1:3QS7-99Z9-FSYT?view=explore&lang=en&groupId=M99K-6SW
     https://www.familysearch.org/ark:/61903/3:1:3QSQ-G99H-C725?cat=koha%3A1348159&view=explore&grid=on&lang=en&groupId=M9K8-ZYG
  4) формат цитаты нового просмотрщика (без groupId):
     https://www.familysearch.org/ark:/61903/3:1:3QHV-CQY9-5F56?view=explore
  5) образ из индексированной записи (query игнорируем, важен ark в пути):
     https://www.familysearch.org/ark:/61903/3:1:S3HY-6P8F-75?view=index&personArk=%2Fark%3A%2F61903%2F1%3A1%3AMHHW-1XY&action=view
  6) локализованные пути (/en/, /ru/, …):
     https://www.familysearch.org/en/search/image/index?owc=…
     https://www.familysearch.org/ru/ark:/61903/3:1:3QS7-99Z9-FSYT?view=explore&groupId=…
  7) голый wc (S2PW-166:1302314903,1302314904) или голый ark (3:1:3QS7-99Z9-FSYT)

Форматы 3–7 не содержат wc — контекст добывается бета-API
/platform/records/images/{ark} (мост «ark → wc/cc», см. FsClientImpl.resolve_ark).
Здесь только офлайн-разбор: ark (путь), owc/wc (query), groupId и cat.

НЕ-КНИГИ (внятные ошибки вместо «нет ни wc, ни ark»):
  - ark:/61903/1:1:…            — индексированная запись, не образ книги
  - /records/images[/search-results][?…] — «Explore Historical Images»:
    страница поиска групп образов (в т.ч. с imageGroupNumbers=…)
  - /search/catalog/…            — каталог
  - /search/collection/…         — страница коллекции
  - /search/full-text…           — полнотекстовый поиск
  - owc=<URL …/service/cds/recapi/collections/{cc}/waypoints> — верхний
    уровень коллекции (приходит из локализованных ссылок старого просмотрщика)
  - groupId без ark — идентификатора книги не хватает
"""
from __future__ import annotations

import re
import urllib.parse

ARK_RE = re.compile(r"3:1:[0-9A-Z-]+[0-9A-Z]")
# ark в пути ссылки просмотрщика; путь может быть с локалью: /en/ark:/…, /ru/ark:/…
ARK_URL_RE = re.compile(
    r"familysearch\.org(?:/[a-z]{2}(?:-[a-z]{2})?)?/ark:/\d+/"
    r"(3:1:[0-9A-Za-z-]+[0-9A-Za-z])",
    re.IGNORECASE)
# запись (не образ): ark:/61903/1:1:QKVN-99S7-9WV или голая 1:1:…
RECORD_ARK_URL_RE = re.compile(
    r"familysearch\.org(?:/[a-z]{2}(?:-[a-z]{2})?)?/ark:/\d+/"
    r"(1:1:[0-9A-Za-z-]+[0-9A-Za-z])",
    re.IGNORECASE)
RECORD_ARK_RE = re.compile(r"1:1:[0-9A-Z-]+[0-9A-Z]")

GROUPID_RE = re.compile(r"[?&]groupId=([A-Za-z0-9-]+)")
CAT_RE = re.compile(r"[?&]cat=([^&\s]+)")
WC_QUERY_RE = re.compile(r"[?&]wc=([^&\s]+)")
OWC_QUERY_RE = re.compile(r"[?&]owc=([^&\s]+)")
CC_QUERY_RE = re.compile(r"[?&]cc=(\d+)")
IGN_QUERY_RE = re.compile(r"[?&]imageGroupNumbers=([\d,\s%2C]+)", re.IGNORECASE)
BARE_WC_RE = re.compile(r"[A-Z0-9]+-\d+(?::[\d,]+)+")
# owc-URL верхнего уровня коллекции: …/service/cds/recapi/collections/{cc}/waypoints
CAPAPI_WC_RE = re.compile(r"collections/(\d+)/waypoints")


def _clean_wc_value(v: str) -> tuple[str, str]:
    """Раз-кодировать значение wc/owc и вытащить прилипший cc.

    Значение бывает однократно и двукратно URL-encoded, а прилипший
    «&cc=1931806» внутри — источник двойного кодирования."""
    w = urllib.parse.unquote(v)
    w = urllib.parse.unquote(w)
    cc = ""
    if "&cc=" in w:
        w, tail = w.split("&cc=", 1)
        cc = tail.strip()
    return w, cc


def parse_link(raw: str, default_cc: str = "2156334") -> dict:
    s = (raw or "").strip()
    if not s:
        return {"ok": False, "error": "пустая ссылка"}
    wc = cc = ""

    # --- 1) wc= (старый просмотрщик) ----------------------------------
    m = WC_QUERY_RE.search(s)
    if m:
        wc, cc_extra = _clean_wc_value(m.group(1))
        cc = cc_extra or cc

    # --- 2) owc= (старый просмотрщик: e-mail-ссылки, старые цитаты) ---
    if not wc:
        m = OWC_QUERY_RE.search(s)
        if m:
            owc, cc_extra = _clean_wc_value(m.group(1))
            cc = cc_extra or cc
            if owc.lower().startswith(("http://", "https://")):
                # URL-форма: верхний уровень коллекции, конкретной книги нет
                mc = CAPAPI_WC_RE.search(owc)
                coll = f" (коллекция {mc.group(1)})" if mc else ""
                return {"ok": False,
                        "error": "в ссылке (owc) указан верхний уровень "
                                 f"коллекции{coll} — конкретной книги там нет. "
                                 "Открой нужную книгу в просмотрщике "
                                 "FamilySearch и скопируй ссылку из адресной "
                                 "строки (ark вида 3:1:… или старую с wc=)."}
            wc = owc

    # --- голый wc ------------------------------------------------------
    if not wc and BARE_WC_RE.fullmatch(s):
        wc = s

    # --- cc из query (если ещё не нашли) -------------------------------
    m2 = CC_QUERY_RE.search(s)
    if m2 and not cc:
        cc = m2.group(1)

    # --- 3) НОВЫЙ ФОРМАТ: wc нет, но есть ark 3:1: ---------------------
    if not wc:
        mu = ARK_URL_RE.search(s)
        if mu:
            ark = mu.group(1)
        else:
            mb = ARK_RE.search(s)
            ark = mb.group(0) if mb else ""
        if ark:
            mg = GROUPID_RE.search(s)
            mc = CAT_RE.search(s)
            return {"ok": True, "wc": "", "cc": cc,
                    "ark": ark,
                    "group_id": mg.group(1) if mg else "",
                    "cat": urllib.parse.unquote(mc.group(1)) if mc else "",
                    "needs_resolve": True}

    # --- 4) не-книги: внятные ошибки ----------------------------------
    if not wc:
        low = s.lower()
        if RECORD_ARK_URL_RE.search(s) or RECORD_ARK_RE.search(s):
            return {"ok": False,
                    "error": "это ссылка на индексированную запись "
                             "(ark 1:1:…), а не на образ книги. Открой "
                             "найденную запись на FamilySearch, нажми на "
                             "изображение и скопируй ссылку на ОБРАЗ "
                             "(ark вида 3:1:…)."}
        if "familysearch.org/records/images" in low or \
                "familysearch.org/en/records/images" in low:
            mi = IGN_QUERY_RE.search(s)
            if mi:
                ign = urllib.parse.unquote(mi.group(1)).strip()
                return {"ok": False,
                        "error": f"это страница поиска групп образов "
                                 f"(Explore Historical Images, image group "
                                 f"{ign}) — сама книга ещё не открыта. Открой "
                                 f"эту группу в просмотрщике и скопируй "
                                 f"ссылку из адресной строки (ark вида "
                                 f"3:1:…)."}
            return {"ok": False,
                    "error": "это страница поиска групп образов "
                             "(Explore Historical Images) — конкретной книги "
                             "в ссылке нет. Открой нужную группу в "
                             "просмотрщике и скопируй ссылку из адресной "
                             "строки (ark вида 3:1:…)."}
        if "/search/catalog/" in low:
            return {"ok": False,
                    "error": "это ссылка на каталог FamilySearch — образов "
                             "для скачивания в ней нет. Найди нужную "
                             "метрическую книгу (Search → Images), открой её "
                             "в просмотрщике и скопируй ссылку вида "
                             "ark:/61903/3:1:…"}
        if "/search/collection/" in low:
            return {"ok": False,
                    "error": "это страница коллекции FamilySearch — выбери "
                             "в ней конкретную книгу/фильм и скопируй ссылку "
                             "просмотрщика (ark вида 3:1:… или старую с "
                             "wc=)."}
        if "/search/full-text" in low or "full-text" in low:
            return {"ok": False,
                    "error": "это полнотекстовый поиск FamilySearch — ссылка "
                             "не указывает на книгу. Открой найденный образ и "
                             "скопируй ссылку просмотрщика (ark вида 3:1:…)."}
        if GROUPID_RE.search(s):
            return {"ok": False,
                    "error": "в ссылке есть groupId, но нет ark — открой "
                             "конкретную книгу (образ) в просмотрщике "
                             "FamilySearch и скопируй ссылку вида "
                             "https://www.familysearch.org/ark:/61903/3:1:…"}
        if "/search/image" in low and "owc=" not in low:
            return {"ok": False,
                    "error": "это просмотрщик образов без контекста книги "
                             "(нет owc=/wc=). Открой конкретную книгу и "
                             "скопируй ссылку заново (ark вида 3:1:… или "
                             "owc=…)."}
        return {"ok": False,
                "error": "в ссылке нет ни wc= (старый формат), ни "
                         "ark:/61903/3:1:… (новый формат просмотрщика "
                         "FamilySearch) — нужна ссылка из просмотрщика на "
                         "конкретный фильм/том"}
    if ":" not in wc or not re.search(r"\d", wc):
        return {"ok": False, "error": f"странный wc: {wc[:60]}"}
    return {"ok": True, "wc": wc, "cc": cc or str(default_cc)}