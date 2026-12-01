"""FsClientImpl — реализация FSClientProtocol. 1:1 с app/fs.py::FSClient."""
from __future__ import annotations

import logging
import re
import time
import urllib.parse
from collections.abc import Callable

from fsbooks.ports.fs import (
    CookieExpired,
    FSError,
    SeriesBan,
    TokenExpired,
)

from .auth import BETA_USER_URL
from .http import _request
from .links import ARK_RE


# ---------------------------------------------------------------------------
# Новый формат ссылок (ноябрь 2026): мост «ark → wc/cc».
# Бета-API /platform/records/images/{ark} отвечает БЕЗ авторизации и в
# self-ссылке образа отдаёт полный контекст: wc=ГРУППА:цифры,…&cc=…
# (проверено на живом ответе 2026-11-10: ark 3:1:3QS7-99Z9-FSYT →
#  wc=QPG2-9ZH:1047421501,1047529201,1047638301,1590452303, cc=1931806,
#  offset=24, results=60, «Россия, Татарстанские метрические книги, 1721-1939»).
def _links_by_rel(js: dict) -> dict:
    """links бывает dict{rel: {...}} (бета-JSON) или list[{rel, href}] (gedcomx)."""
    links = js.get("links")
    if isinstance(links, dict):
        return links
    if isinstance(links, list):
        return {ln.get("rel"): ln for ln in links if isinstance(ln, dict)}
    return {}


def _urls_from_description(d: dict) -> list[str]:
    """about + все identifiers[...] из sourceDescription."""
    out = [d.get("about", "") or ""]
    ids = d.get("identifiers")
    if isinstance(ids, dict):
        for v in ids.values():
            if isinstance(v, str):
                out.append(v)
            elif isinstance(v, list):
                out += [x for x in v if isinstance(x, str)]
    return [u for u in out if u]


def context_from_image_json(js: dict, ark: str) -> dict:
    """Извлечь wc/cc/название книги из ответа бета-API images/{ark}."""
    links = _links_by_rel(js)
    self_l = links.get("self") or {}
    href = self_l.get("href", "") or ""

    wc = cc = ""
    m = re.search(r"[?&]wc=([^&\s]+)", href)
    if m:
        wc = urllib.parse.unquote(m.group(1))
        wc = urllib.parse.unquote(wc)
        if "&cc=" in wc:            # страховка, как в parse_link
            wc, tail = wc.split("&cc=", 1)
            cc = tail.strip()
    m2 = re.search(r"[?&]cc=(\d+)", href)
    if m2 and not cc:
        cc = m2.group(1)

    book_title = ""
    if not wc:
        # запасной путь: about/identifiers описаний источника
        for d in js.get("sourceDescriptions") or []:
            for u in _urls_from_description(d):
                mw = re.search(r"[?&]wc=([^&\s]+)", u)
                if mw:
                    wc = urllib.parse.unquote(mw.group(1))
                    wc = urllib.parse.unquote(wc)
                    mc = re.search(r"[?&]cc=(\d+)", u)
                    if mc and not cc:
                        cc = mc.group(1)
                    break
            if wc:
                break

    # cc из корневого описания (sd_c_1931806) или ссылки на коллекцию
    if not cc:
        mc = re.search(r"sd_c_(\d+)", str(js.get("description", "")))
        if mc:
            cc = mc.group(1)
    if not cc:
        for d in js.get("sourceDescriptions") or []:
            desc = d.get("descriptor")
            res = (desc or {}).get("resource", "") if isinstance(desc, dict) else ""
            mc = re.search(r"collections/(\d+)", str(res))
            if mc:
                cc = mc.group(1)
                break

    # название книги — первый Collection в описаниях (самый глубокий вейпоинт)
    for d in js.get("sourceDescriptions") or []:
        if str(d.get("resourceType", "")).endswith("Collection"):
            titles = d.get("titles") or []
            if titles and isinstance(titles, list):
                book_title = str((titles[0] or {}).get("value", ""))
            break

    if not wc:
        return {"ok": False, "ark": ark,
                "error": "образ без контекста книги (wc) и без DAS-узла — "
                         "FamilySearch не отдаёт его через records-API. "
                         "Проверь ссылку: нужен ark вида 3:1:3QS7-… из "
                         "просмотрщика"}
    return {"ok": True, "ark": ark, "wc": wc, "cc": cc,
            "offset": self_l.get("offset"), "results": self_l.get("results"),
            "book_title": book_title}

log = logging.getLogger("fsbooks.infra.fs.client")

WP_API = "https://www.familysearch.org/platform/records/waypoints/"
IMG_API = "https://beta.familysearch.org/platform/records/images/"
# RMS-ОРКЕСТРАЦИЯ — GraphQL-поиск групп образов (новый Explore Images).
# POST /records/images/orchestration/ (www; при бане Incapsula — www-ru,
# живая проверка 2026-11-11: www 403 → www-ru 200).
# Авторизация: bearer = ЗНАЧЕНИЕ КУКИ fssessionid (p0-…; b0-токен беты
# групповым сервисом отвергается — проверено живьём).
# Живая проверка на книгах пользователя (счётчики сайта → childCount):
#   grid  фильм 005474232 (967) = 11 групп [789,19,12,10,…], сумма 967;
#   olib  005832076/77/78 → 618/600/629 (ровно одна группа на фильм);
#   koha  005477728 → 50 групп; поиск по imageArk даёт группу сида.
# ВАЖНО: на СТАРЫХ waypoint-фильмах группы RMS бывают неточны
# (007441021: группа 230 при книге 232) — поэтому waypoint-поток
# остаётся приоритетным, RMS включается только когда вейпоинт-контекста
# нет вовсе (grid/koha/olib).
ORCH_URL = "https://www.familysearch.org/records/images/orchestration/"
ORCH_URL_RU = "https://www-ru.familysearch.org/records/images/orchestration/"
ORCH_SEARCH_Q = ("query ($s: SearchInput!) { search(searchInput: $s) {"
                  " groups { id title imageGroupNumber childCount "
                  "imageApids } } }")
# DAS — хранилище образов (телефоны dist.jpg, parents/children). Хост
# стабилен во всех ответах waypoints/images-API (dzTemplate/dasTemplate).
DAS_API = ("https://sg30p0.familysearch.org/service/records/storage/"
           "dascloud/das/v2/")

import bisect
import re as _re
import xml.etree.ElementTree as _ET

_DAS_NS = "{http://digitalarchive.familysearch.org/v1}"
_PARENTS_RE = _re.compile(
    r'parentApid="([^"]+)"[^>]*childName="(\d+)_(\d+)"')


def book_key(wc: str) -> tuple[str, str, str] | None:
    """Ключ «той же книги» по wc-цепочке: первые два вейпоинта + лист.

    Живая разведка 2026-11-11 (фильмы 007438182 / 007441021, все три
    книги пользователя):
      • у партий ОДНОЙ книги (Казань д.1384: [737..796]+[795..838]+
        [839..876→859]) коды групп и ЦЕРКОВЬ-родитель разные
        (QPG2-9ZH/9C3/9KY, …7638301/…7607201/…7639801), но первые два
        вейпоинта (губерния/уезд) и ЛИСТ совпадают;
      • у «двойников»-соседей (фильм 007441021, «1815 г.» других уездов)
        ЛИСТ тот же (1302985602), но ВТОРОЙ компонент другой
        (…1302319701,… против книжного …1302318301,…).
    Совпадение (w1, w2, лист) разделило книги ровно как счётчик сайта:
    123 / 232 / 749. Прямой родитель (церковь) сравниваться НЕ может.
    """
    if not wc or ":" not in wc:
        return None
    _, _, rest = wc.partition(":")
    parts = [p.strip() for p in rest.split(",") if p.strip()]
    if not parts:
        return None
    c1 = parts[0]
    c2 = parts[1] if len(parts) >= 2 else ""
    return (c1, c2, parts[-1])


def anchored_window(ctx: dict, film_idx: int) -> tuple[int, int] | None:
    """Окно партии образа на фильме (start, end), если оно «заякорено».

    offset/results в images-API — позиция образа и размер ЕГО партии;
    у «чужих» партий окно бывает мусорным (не содержит сам образ —
    фильм 007441021, #6: off=230, res=394 → [-223..170] до клипа).
    Мусорное окно игнорируем (возвращаем None) — границы даёт только
    заякоренное, плюс шаг по одному образу.
    """
    off = ctx.get("offset")
    res = ctx.get("results")
    if not isinstance(off, int) or not isinstance(res, int):
        return None
    if off < 1 or res < 1:
        return None
    start = film_idx - (off - 1)
    end = start + res - 1
    if start > film_idx or end < film_idx:
        return None                     # окно не содержит образ — мусор
    return max(1, start), end


def apid_from_image_json(js: dict) -> str:
    """DAS-apid (TH-…) образа из ответа images-API (rel=image-node)."""
    href = str((_links_by_rel(js).get("image-node") or {}).get("href") or "")
    return href.rstrip("/").rsplit("/", 1)[-1] if href else ""


def parse_parents_xml(text: str) -> tuple[str, int]:
    """parents-XML → (film_apid, индекс образа на фильме).

    <parents parentApid="TH-…" nameSpace="dgs" childName="007438182_00760"/>
    """
    m = _PARENTS_RE.search(text or "")
    if not m:
        return "", 0
    return m.group(1), int(m.group(3))


def parse_children_xml(text: str) -> tuple[int, dict[int, str]]:
    """children-XML → (всего, {индекс: apid}).

    Корень: <childrenData position="859" …>; дети — <children
    name="007438182_00001" apid="TH-…" order="1"/>. Отдаются целиком,
    без пагинации (проверено на фильмах 859 и 749 образов).
    """
    try:
        root = _ET.fromstring(text or "")
    except Exception:
        return 0, {}
    out: dict[int, str] = {}
    for ch in root:
        if ch.tag != _DAS_NS + "children":
            continue
        name = ch.attrib.get("name", "")
        if "_" not in name:
            continue
        try:
            idx = int(name.rsplit("_", 1)[1])
        except ValueError:
            continue
        apid = ch.attrib.get("apid", "")
        if apid:
            out[idx] = apid
    return len(out), out


class FsClientImpl:
    def __init__(self, cookie: str, token: str, timeout: int = 60):
        self.cookie = (cookie or "").strip()
        self.token = (token or "").strip()
        self.timeout = timeout

    # --- служебное --------------------------------------------------
    def _cookie_header(self) -> str:
        c = self.cookie
        if not c:
            raise CookieExpired(
                "кука fssessionid не задана — вставь в веб-интерфейсе")
        if "=" in c and "fssessionid=" in c:
            return c
        return "fssessionid=" + c

    def _bearer_headers(self) -> dict:
        if not self.token:
            raise TokenExpired(
                "бета-токен не задан — пройди авторизацию во вкладке «Книги»")
        return {"Authorization": "Bearer " + self.token,
                "Accept": "application/json"}

    def _json(self, r, what: str) -> dict:
        if r.status_code == 401:
            raise TokenExpired(
                f"401 на {what} — бета-токен истёк, нужна переавторизация")
        try:
            js = r.json()
        except Exception:
            if r.status_code == 403:
                raise SeriesBan(
                    f"403 на {what} — похоже на бан серии (Incapsula)")
            raise FSError(
                f"HTTP {r.status_code} на {what}: {(r.text or '')[:200]}")
        # FIX (аудит 2026-11-07): errorCode может прийти строкой "15"
        if isinstance(js, dict) and str(js.get("errorCode")) == "15":
            raise SeriesBan(f"errorCode 15 на {what} — бан серии, пауза")
        if r.status_code != 200:
            raise FSError(f"HTTP {r.status_code} на {what}: {str(js)[:200]}")
        return js

    # --- проверки ---------------------------------------------------
    def check_token(self) -> dict:
        if not self.token:
            return {"ok": False, "status": "нет", "msg": "токен не задан"}
        try:
            r = _request("GET", BETA_USER_URL,
                         headers=self._bearer_headers(), timeout=self.timeout)
            if r.status_code == 200:
                u = (r.json().get("users") or [{}])[0]
                return {"ok": True, "status": "ok",
                        "msg": f"BETA: OK ({u.get('username', '?')})"}
            if r.status_code in (401, 403):
                return {"ok": False, "status": "expired",
                        "msg": f"HTTP {r.status_code} — токен истёк"}
            return {"ok": False, "status": "fail",
                    "msg": f"HTTP {r.status_code}"}
        except TokenExpired as e:
            return {"ok": False, "status": "нет", "msg": str(e)}
        except Exception as e:
            return {"ok": False, "status": "fail", "msg": str(e)[:200]}

    def check_cookie(self, ark: str | None, cc: str) -> dict:
        if not self.cookie:
            return {"ok": False, "status": "нет", "msg": "кука не задана"}
        if not ark:
            return {"ok": None, "status": "неизвестно",
                    "msg": "нет книги с arks — проверим при скачивании"}
        try:
            href = self.image_href(ark, cc)
            r = _request("GET", href,
                         headers={"Cookie": self._cookie_header(),
                                  "Accept": "*/*"},
                         allow_redirects=False, timeout=self.timeout)
            if r.status_code in (301, 302, 303, 307):
                return {"ok": True, "status": "ok",
                        "msg": "кука жива (302 на S3)"}
            if r.status_code == 401:
                return {"ok": False, "status": "expired",
                        "msg": "401 — кука fssessionid протухла, вставь новую"}
            return {"ok": False, "status": "fail",
                    "msg": f"HTTP {r.status_code} на sg30p0"}
        except CookieExpired as e:
            return {"ok": False, "status": "нет", "msg": str(e)}
        except Exception as e:
            return {"ok": False, "status": "fail", "msg": str(e)[:200]}

    # --- grid/koha/olib: группа образов через RMS-оркестрацию ------
    def _orch_headers(self, referer: str) -> dict:
        """Заголовки для orchestration: bearer = значение куки p0-…"""
        if not self.cookie:
            raise FSError("для ссылок этого типа (groupId/grid, koha, olib) "
                          "нужна кука fssessionid — вставь её во вкладке "
                          "«Книги»; без неё FamilySearch не отдаёт границы "
                          "группы")
        return {
            "Cookie": "fssessionid=" + self.cookie,
            "Authorization": "bearer " + self.cookie,
            "Referer": referer or "https://www.familysearch.org/search/images",
            "Accept": "application/json, text/plain, */*",
            "Content-Type": "application/json",
            "User-Agent": ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                           "AppleWebKit/537.36 (KHTML, like Gecko) "
                           "Chrome/131.0.0.0 Safari/537.36"),
        }

    def _orch_search(self, search_input: dict) -> list[dict]:
        """POST orchestration: поиск групп. www → www-ru при бане."""
        headers = self._orch_headers("")
        last_err = ""
        for url in (ORCH_URL, ORCH_URL_RU):
            try:
                r = _request("POST", url, headers=headers,
                             timeout=self.timeout, json_data={
                                 "query": ORCH_SEARCH_Q,
                                 "variables": {"s": search_input}})
            except Exception as e:
                last_err = str(e)[:140]
                continue
            if r.status_code == 403:
                last_err = f"HTTP 403 ({url.split('//')[1][:14]})"
                continue                    # бан Incapsula — пробуем второй хост
            if r.status_code != 200:
                last_err = f"HTTP {r.status_code}"
                continue
            try:
                js = r.json()
            except Exception:
                last_err = "orchestration отдал не-JSON"
                continue
            if js.get("errors"):
                # 401 апстрима = сессии не хватает/протухла
                last_err = str((js["errors"][0] or {}).get("message",
                                                            ""))[:140]
                continue
            groups = (((js.get("data") or {}).get("search") or {})
                      .get("groups") or [])
            return [g for g in groups if isinstance(g, dict)]
        raise FSError(f"оркестрация групп не ответила: {last_err}")

    def rms_group_by_ark(self, ark: str, group_id: str = "",
                         apid: str = "") -> dict:
        """Группа образов книги по арку (grid/koha/olib-ссылки).

        Живая модель (2026-11-11, фильм 005474232 = 11 групп):
          • search(imageArk=сид) → ровно группа сида (imageApids = вся
            книга в порядке фильма; childCount = счётчик сайта);
          • если не нашлось — search(imageGroupNumbers=[dgs фильма]) и
            выбор группы: по group_id из ссылки, иначе — содержащую apid.
        Возвращает {ok, group_id, apids, total, image_group_number, title}.
        """
        if not ark:
            return {"ok": False, "error": "нет арка для поиска группы"}
        # кука обязательна: проверяем сразу, чтобы не глотать ошибку
        self._orch_headers("")
        try:
            groups = self._orch_search({"imageArk": ark})
        except SeriesBan:
            raise
        except FSError as e:
            groups = []
            grp_err = str(e)[:120]
        else:
            grp_err = ""
        sel = None
        for g in groups:
            if group_id and g.get("id") == group_id:
                sel = g
                break
            if apid and apid in (g.get("imageApids") or []):
                sel = g
                break
        if sel is None and len(groups) == 1:
            sel = groups[0]
        if sel is None and not groups:
            # запасной путь: по номеру фильма (нужен apid сида)
            if apid:
                try:
                    film_apid, _ = self.parents(apid)
                    dgs = self._film_dgs(film_apid)
                except Exception:
                    dgs = ""
                if dgs:
                    try:
                        groups = self._orch_search(
                            {"imageGroupNumbers": [dgs]})
                    except Exception:
                        groups = []
                    for g in groups:
                        if apid in (g.get("imageApids") or []):
                            sel = g
                            break
                    if sel is None and len(groups) == 1:
                        sel = groups[0]
        if sel is None:
            return {"ok": False,
                    "error": grp_err or "группа образа не нашлась в "
                                       "поиске FamilySearch"}
        apids = [a for a in (sel.get("imageApids") or [])
                 if isinstance(a, str) and a]
        if not apids:
            return {"ok": False,
                    "error": "группа без списка образов (imageApids пуст)"}
        return {"ok": True, "group_id": str(sel.get("id") or ""),
                "apids": apids, "total": len(apids),
                "image_group_number": str(sel.get("imageGroupNumber") or ""),
                "title": str(sel.get("title") or "")}

    def resolve_ark(self, ark: str, cc_hint: str = "",
                    cat: str = "", group_id: str = "") -> dict:
        """Ссылка нового формата (ark + groupId, без wc): спросить контекст
        у бета-API images/{ark}. Работает анонимно; если есть токен —
        прикладываем (надёжнее против проверок ботов).

        KOHA-ССЫЛКИ (cat=koha:…, разведка 2026-11-11): у образов нет
        вейпоинт-контекста вообще (self пуст и по ark, и по apid) — зато
        есть DAS-узел → фильм. Возвращаем mode="film": книга = весь фильм
        (границы koha-записи FamilySearch публично не отдаёт).

        v6.3.3 (FIX-C): group_id из ссылки НОВОГО просмотрщика имеет
        приоритет. Инцидент 2026-11-20 (Ефановка, Ф. 4 о. 1 доп. д. 24):
        ссылка …ark…?groupId=M99K-XZX указывала на книгу-контейнер
        (688 образов), а резолв шёл по вейпоинту самого арка — годовой
        раздел QPDP-G6Q [1..68]; диапазон пользователя обрезался по
        этому разделу («скачалось только 68 страниц»). Теперь при
        непустом group_id и живой куке ПЕРВОЙ пробуем RMS-группу с этим
        id (rms_group_by_ark уже умеет выбор по group_id) — книга =
        та группа, на которую смотрит пользователь в просмотрщике.
        Не нашлась (koha/waypoint-узел) — прежний порядок путей.
        """
        headers = {"Accept": "application/json"}
        if self.token:
            headers["Authorization"] = "Bearer " + self.token
        try:
            r = _request("GET", IMG_API + ark,
                         params={"cc": cc_hint} if cc_hint else None,
                         headers=headers, timeout=self.timeout)
            js = self._json(r, f"images/{ark[:24]}")
        except SeriesBan as e:
            return {"ok": False, "ark": ark,
                    "error": f"бан серии при разборе ссылки — подожди 10–15 "
                             f"минут и попробуй снова ({str(e)[:120]})"}
        except Exception as e:
            return {"ok": False, "ark": ark,
                    "error": f"FamilySearch не ответил по ссылке "
                             f"({str(e)[:160]}) — проверь ссылку и интернет"}
        ctx = context_from_image_json(js, ark)
        apid = apid_from_image_json(js)
        ctx["apid"] = apid
        # ── v6.3.3 (FIX-C): группа из ссылки имеет приоритет над
        # вейпоинтом арка. koha — исключение (группа = весь фильм).
        # Группа используется ТОЛЬКО при точном совпадении id: RMS-выбор
        # «по apid» (группа самого арка) может быть менее точен, чем
        # слияние партий вейпоинта (см. комментарий в list_book_images
        # про фильм 007441021: RMS-группа 230 при книге 232).
        if (group_id and self.cookie
                and not cat.lower().startswith("koha:")):
            self._orch_headers("")
            try:
                grp = self.rms_group_by_ark(ark, group_id=group_id,
                                            apid=apid)
            except SeriesBan:
                raise
            except Exception:
                grp = {}
            if (grp.get("ok") and grp.get("apids")
                    and str(grp.get("group_id") or "") == str(group_id)):
                log.info("resolve_ark: группа из ссылки %s = %d образов "
                         "(«%s») — книга по группе, не по разделу арка",
                         group_id, grp.get("total", 0),
                         str(grp.get("title") or "")[:80])
                return {"ok": True, "mode": "group", "wc": "",
                        "cc": cc_hint, "ark": ark, "apid": apid,
                        "group_id": grp["group_id"],
                        "group_total": grp["total"],
                        "image_group_number": grp["image_group_number"],
                        "requested_group_id": str(group_id),
                        "book_title": grp.get("title")
                        or ctx.get("book_title", "")}
            log.warning("resolve_ark: группа %s из ссылки не нашлась в RMS "
                        "(или RMS вернул другую группу) — резолв по "
                        "вейпоинту арка, как прежде", group_id)
        if ctx.get("ok"):
            ctx["mode"] = "waypoint"
            return ctx
        # контекста нет. Порядок запасных путей (важен!):
        #   1) apid-контекст — waypoint-книга другой партии (анонимно);
        #   2) RMS-группа по арку — grid/koha/olib (нужна кука; живая
        #      проверка M99F: 19/789/10, olib: 618/600/629);
        #   3) film-режим — весь фильм (последняя надежда).
        # RMS ПОСЛЕДНИМ среди «книжных» путей: на старых waypoint-фильмах
        # группы бывают неточны (007441021: 230 при книге 232).
        if apid:
            try:
                r2 = _request("GET", IMG_API + apid,
                              params={"cc": cc_hint} if cc_hint else None,
                              headers={"Accept": "application/json"},
                              timeout=self.timeout)
                js2 = self._json(r2, f"images/{apid}")
                ctx2 = context_from_image_json(js2, ark)
                if ctx2.get("ok"):
                    ctx2["apid"] = apid
                    ctx2["mode"] = "waypoint"
                    return ctx2
            except Exception:
                pass                                    # ниже — группа/фильм
            if self.cookie and not cat.lower().startswith("koha:"):
                # koha-просмотрщик считает весь фильм (живая проверка:
                # 749 = размер фильма при 50 RMS-группах) — для koha группа
                # НЕ включается; grid/olib — включается (19/789/10,
                # 618/600/629)
                try:
                    grp = self.rms_group_by_ark(ark, apid=apid)
                    if grp.get("ok"):
                        return {"ok": True, "mode": "group", "wc": "",
                                "cc": cc_hint, "ark": ark, "apid": apid,
                                "group_id": grp["group_id"],
                                "group_total": grp["total"],
                                "image_group_number": grp["image_group_number"],
                                "book_title": grp.get("title")
                                or ctx.get("book_title", "")}
                except SeriesBan:
                    raise
                except Exception:
                    pass                                # ниже — film-режим
            try:
                film_apid, film_idx = self.parents(apid)
            except Exception as e:
                return {"ok": False, "ark": ark, "apid": apid,
                        "error": f"образ без вейпоинт-контекста, а фильм не "
                                 f"нашёлся: {str(e)[:160]}"}
            if film_apid:
                return {"ok": True, "mode": "film", "wc": "",
                        "cc": cc_hint, "ark": ark, "apid": apid,
                        "film_dgs": self._film_dgs(film_apid),
                        "film_index": film_idx,
                        "book_title": ctx.get("book_title", "")}
        return ctx

    # --- DAS: фильм и его образы -------------------------------------
    def _das_get(self, url: str, what: str) -> str:
        r = _request("GET", url, headers={"Accept": "application/xml"},
                     timeout=self.timeout)
        if r.status_code == 200:
            return r.text or ""
        if r.status_code == 403:
            raise SeriesBan(f"403 на {what} — похоже на бан серии (Incapsula)")
        raise FSError(f"HTTP {r.status_code} на {what}: "
                      f"{(r.text or '')[:160]}")

    def parents(self, apid: str) -> tuple[str, int]:
        """Родителя (узел фильма) и индекс образа на фильме."""
        xml = self._das_get(DAS_API + apid + "/parents",
                            f"parents/{apid}")
        film_apid, idx = parse_parents_xml(xml)
        if not film_apid:
            raise FSError(f"у образа {apid} не найден родительский фильм")
        return film_apid, idx

    def film_children(self, film_apid: str) -> tuple[int, dict[int, str]]:
        """Все образы фильма: (всего, {индекс: apid}).

        GET {DAS}/{film_apid}/children — анонимно, отдаёт весь список
        (проверено: 859 и 749 образов одним ответом).
        """
        xml = self._das_get(DAS_API + film_apid + "/children",
                            f"children/{film_apid}")
        total, apids = parse_children_xml(xml)
        if not apids:
            raise FSError("фильм не отдал ни одного образа (children)")
        return total, apids

    def _film_dgs(self, film_apid: str) -> str:
        """Номер фильма (dgs) по его узлу: GET {DAS}/{apid}/name → dgs:NNN."""
        try:
            r = _request("GET", DAS_API + film_apid + "/name",
                         headers={"Accept": "*/*"}, timeout=self.timeout)
            if r.status_code == 200:
                nm = (r.text or "").strip()
                if nm.startswith("dgs:"):
                    return nm[4:]
                return nm
        except Exception:
            pass
        return ""

    def image_context(self, ident: str, cc: str = "") -> dict:
        """Контекст образа по ark ИЛИ по DAS-apid (TH-…).

        В apid-контексте images-API отдаёт ПРАВИЛЬНУЮ партию образа
        (ark-запрос на границе партий говорит «next нет», а apid-запрос
        соседа видит этот же образ как prev — разведка 2026-11-11).
        """
        r = _request("GET", IMG_API + ident,
                     params={"cc": cc} if cc else None,
                     headers={"Accept": "application/json"},
                     timeout=self.timeout)
        js = self._json(r, f"images/{str(ident)[:24]}")
        ctx = context_from_image_json(js, "")
        ctx["apid"] = apid_from_image_json(js)
        ctx["ident"] = ident
        return ctx

    def _group_entries(self, g_apids: list[str],
                       children: dict[int, str]) -> tuple[list[dict],
                                                        int | None, int | None]:
        """Apids группы RMS → entries (+film_index по карте фильма).

        imageApids приходят уже в порядке книги (живая проверка:
        M99F-376 → [TH-…5720-92 (#790) …], M99F-377 → с #1).
        """
        idx_of_apid = {a: i for i, a in children.items()}
        entries = [{"n": i + 1, "apid": a,
                    "film_index": idx_of_apid.get(a)}
                   for i, a in enumerate(g_apids)]
        idxs = [e["film_index"] for e in entries]
        known = [i for i in idxs if i is not None]
        lo, hi = (min(known), max(known)) if known else (None, None)
        return entries, lo, hi

    def list_book_images(self, wc: str, cc: str, ark: str = "",
                         arks: list[str] | None = None,
                         stop: Callable[[], bool] | None = None,
                         pause: float = 1.0,
                         group_id: str = "",
                         cat: str = "") -> dict:
        """ПОЛНЫЙ список образов книги — ровно как счётчик просмотрщика FS.

        Модель (живая разведка 2026-11-11, сверена по трём книгам
        пользователя до кадра: 123 / 749 / 232):
          • Фильм (DGS) — все образы даёт DAS /children, без пагинации.
          • Арки генерируются ПАРТИЯМИ (~60; бывают 38/44/232/276…);
            каждая партия знает своё «окно» на фильме (offset/results
            images-API, заякоренное на образ) и смонтирована в дереве
            просмотра СВОЕЙ веткой: код группы и церковь-родитель у
            партий одной книги РАЗНЫЕ (Казань д.1384: QPG2-9ZH/9C3/9KY
            при [737..796]+[795..838]+[839..876→859] = 123).
          • Книга = слияние окон партий с одним ключом book_key()
            (первые два вейпоинта + лист). У «двойников»-соседей (другие
            уезды, тот же лист 1302985602) второй компонент другой —
            они НЕ сливаются: книга «1815 г. д. 3» = [447..678] = 232.
          • koha-книги (wc нет) — книга = весь фильм (режим film).
        Алгоритм: окно сида → расширение по соседним партиям (проба
        соседа, поглощение его заякоренного окна) → выборочный контроль
        непрерывности → при сбое линейный пересканир вокруг сида.
        Обычно 4–10 запросов на книгу.
        """
        seed = ark or (arks[0] if arks else "")
        if not seed and not wc:
            raise FSError("не из чего собрать список образов: нет ни ark, "
                          "ни wc")
        ctx = self.image_context(seed, cc) if seed else {}
        apid = ctx.get("apid") or ""
        if seed and not apid:
            raise FSError(f"у образа {seed[:24]} нет DAS-узла — не могу "
                          "найти фильм")
        if apid:
            film_apid, film_idx = self.parents(apid)
            total, children = self.film_children(film_apid)
        else:
            # wc-ссылка без арков: сид — первый арк листинга партии
            if not wc:
                raise FSError("нет wc и нет ark — книга не опознана")
            first = self.list_arks(wc, cc, pause=pause, stop=stop)[0]
            return self.list_book_images("", cc, ark=first, stop=stop,
                                         pause=pause)
        film_dgs = self._film_dgs(film_apid)
        book_wc = ctx.get("wc") or ""
        # ── v6.3.3 (FIX-C): ЯВНЫЙ group_id из ссылки книги — приоритет
        # над вейпоинтом арка. Инцидент 2026-11-20 (Ефановка): ark имеет
        # вейпоинт-контекст годового раздела [1..68], и прежний порядок
        # путей («нет wc → RMS») никогда не доходил до группы из ссылки —
        # пользователь просил книгу (688 образов), получал раздел.
        # Группа применяется ТОЛЬКО при точном совпадении id (RMS-выбор
        # по apid бывает неточен: 007441021, группа 230 при книге 232).
        if (group_id and self.cookie and seed
                and not cat.lower().startswith("koha:")):
            if stop and stop():
                raise FSError("остановлено")
            try:
                grp = self.rms_group_by_ark(seed, group_id=group_id,
                                            apid=apid)
            except SeriesBan:
                raise
            except Exception:
                grp = {}
            if (grp.get("ok") and grp.get("apids")
                    and str(grp.get("group_id") or "") == str(group_id)):
                entries, g_lo, g_hi = self._group_entries(
                    grp["apids"], children)
                if entries:
                    log.info("list_book_images: группа из ссылки %s = "
                             "%d образов (фильм %s [%s..%s], всего %d) — "
                             "книга по группе, не по разделу арка",
                             group_id, len(entries), film_dgs, g_lo, g_hi,
                             total)
                    return {"mode": "group", "total": len(entries),
                            "group_id": grp.get("group_id"),
                            "image_group_number":
                                grp.get("image_group_number", ""),
                            "film": {"dgs": film_dgs, "lo": g_lo,
                                     "hi": g_hi, "images": total},
                            "entries": entries,
                            "book_title": grp.get("title")
                            or ctx.get("book_title", "")}
            log.warning("list_book_images: группа %s из ссылки не нашлась "
                        "в RMS — книга по вейпоинту/разделу арка",
                        group_id)
        if not book_wc and apid:
            # у сида нет вейпоинт-контекста по арку — попробовать по apid
            # (книга может быть смонтирована другой партией; живой кейс:
            # граница партий, разведка 2026-11-11)
            try:
                ctx2 = self.image_context(apid, cc)
                if ctx2.get("wc"):
                    ctx = ctx2
                    ctx["apid"] = apid
                    book_wc = ctx2["wc"]
            except Exception:
                pass
        if not book_wc:
            # вейпоинт-контекста нет: grid/koha/olib-книга. Точные границы
            # через RMS-оркестрацию (режим group; живая проверка
            # 2026-11-11: M99F-376/377/37F → 19/789/10, olib → 618/600/629),
            # при отказе — весь фильм (режим film).
            if (self.cookie and seed
                    and not cat.lower().startswith("koha:")):
                # koha-просмотрщик считает весь фильм (749 при 50 группах
                # RMS — живая проверка 2026-11-11), поэтому для cat=koha:
                # режим group НЕ включается
                if stop and stop():
                    raise FSError("остановлено")
                try:
                    grp = self.rms_group_by_ark(seed, group_id=group_id,
                                                apid=apid)
                except SeriesBan:
                    raise
                except Exception:
                    grp = {}
                if grp.get("ok") and grp.get("apids"):
                    entries, g_lo, g_hi = self._group_entries(
                        grp["apids"], children)
                    if entries:
                        log.info("list_book_images: группа %s = %d образов "
                                 "(фильм %s [%s..%s], всего %d)",
                                 grp.get("group_id"), len(entries), film_dgs,
                                 g_lo, g_hi, total)
                        return {"mode": "group", "total": len(entries),
                                "group_id": grp.get("group_id"),
                                "image_group_number":
                                    grp.get("image_group_number", ""),
                                "film": {"dgs": film_dgs, "lo": g_lo,
                                         "hi": g_hi, "images": total},
                                "entries": entries,
                                "book_title": grp.get("title")
                                or ctx.get("book_title", "")}
            # koha-книга без группы: книга = весь фильм
            ordered = sorted(children)
            base = ordered[0]
            entries = [{"n": i - base + 1, "apid": children[i],
                        "film_index": i} for i in ordered]
            return {"mode": "film", "total": len(entries),
                    "film": {"dgs": film_dgs, "lo": base,
                             "hi": ordered[-1], "images": total},
                    "entries": entries, "book_title": ctx.get("book_title", "")}

        key = book_key(book_wc)
        ordered = sorted(children)
        pos_of = {fi: p for p, fi in enumerate(ordered)}
        seed_pos = pos_of[film_idx]
        probes = [0]
        ctx_cache: dict[int, dict] = {}

        def ctx_at(pos: int) -> dict:
            """Контекст образа на позиции pos (мемоизовано)."""
            if pos not in ctx_cache:
                if stop and stop():
                    raise FSError("остановлено")
                probes[0] += 1
                if probes[0] > 80:
                    raise FSError("слишком много запросов при поиске границ "
                                  "книги — FamilySearch отвечает странно; "
                                  "попробуй ещё раз")
                ctx_cache[pos] = self.image_context(children[ordered[pos]],
                                                    cc)
                time.sleep(pause)
            return ctx_cache[pos]

        def same(pos: int) -> bool:
            return book_key(ctx_at(pos).get("wc") or "") == key

        def stretch(pos: int, lo_p: int, hi_p: int) -> tuple[int, int]:
            """Расширить [lo_p..hi_p] заякоренным окном партии образа pos."""
            w = anchored_window(ctx_at(pos), ordered[pos])
            if w:
                lo_p = min(lo_p, bisect.bisect_left(ordered, w[0]))
                hi_p = max(hi_p, bisect.bisect_right(ordered, w[1]) - 1)
            else:
                lo_p = min(lo_p, pos)
                hi_p = max(hi_p, pos)
            return lo_p, hi_p

        # стартовое окно — окно сида (если заякорено)
        ctx_cache[seed_pos] = ctx
        w0 = anchored_window(ctx, film_idx)
        if w0:
            lo_p = bisect.bisect_left(ordered, w0[0])
            hi_p = bisect.bisect_right(ordered, w0[1]) - 1
        else:
            lo_p = hi_p = seed_pos
        lo_p = min(lo_p, seed_pos)
        hi_p = max(hi_p, seed_pos)

        # расширение вниз: сосед снизу той же книги → поглотить его окно
        while lo_p > 0:
            if not same(lo_p - 1):
                break
            nlo, _ = stretch(lo_p - 1, lo_p, hi_p)
            lo_p = min(lo_p - 1, nlo)

        # расширение вверх — зеркально
        while hi_p < len(ordered) - 1:
            if not same(hi_p + 1):
                break
            _, nhi = stretch(hi_p + 1, lo_p, hi_p)
            hi_p = max(hi_p + 1, nhi)

        log.info("list_book_images: книга = [%d..%d] (%d образов, фильм %s, "
                 "всего %d, проб: %d)", ordered[lo_p], ordered[hi_p],
                 hi_p - lo_p + 1, film_dgs, total, probes[0])

        # выборочный контроль непрерывности (анти-«двойники»/мусорные окна)
        span = hi_p - lo_p
        spots = {lo_p + span // 4, lo_p + span // 2,
                 lo_p + 3 * span // 4} - {seed_pos}
        if any(not same(p) for p in sorted(spots)):
            log.warning("list_book_images: непрерывность внутри [%d..%d] "
                        "нарушена — линейный пересканир вокруг сида",
                        ordered[lo_p], ordered[hi_p])
            probes[0] = 0                      # отдельный бюджет скана
            run = [seed_pos]
            p = seed_pos - 1
            while p >= 0 and same(p):
                run.insert(0, p)
                p -= 1
            p = seed_pos + 1
            while p < len(ordered) and same(p):
                run.append(p)
                p += 1
            if len(run) < 2:
                raise FSError("книга выродилась в один образ — данные FS "
                              "странные, попробуй ещё раз")
            lo_p, hi_p = run[0], run[-1]
            log.info("list_book_images: после скана книга = [%d..%d] (%d)",
                     ordered[lo_p], ordered[hi_p], hi_p - lo_p + 1)

        entries = [{"n": p - lo_p + 1, "apid": children[ordered[p]],
                    "film_index": ordered[p]}
                   for p in range(lo_p, hi_p + 1)]
        return {"mode": "waypoint", "total": len(entries),
                "film": {"dgs": film_dgs, "lo": ordered[lo_p],
                         "hi": ordered[hi_p], "images": total},
                "entries": entries,
                "book_title": ctx.get("book_title", "")}

    # --- waypoints --------------------------------------------------
    def _wp_json(self, wc: str, cc: str, start: int = 0) -> dict:
        r = _request("GET", WP_API + wc,
                     params={"cc": cc, "start": start},
                     headers={"Accept": "application/json"},
                     timeout=self.timeout)
        return self._json(r, f"waypoints/{wc.split(',')[-1]}")

    def _wp_json_url(self, url: str) -> dict:
        """GET готового URL страницы waypoints (rel=next из ответа)."""
        r = _request("GET", url, headers={"Accept": "application/json"},
                     timeout=self.timeout)
        return self._json(r, "waypoints/page")

    @staticmethod
    def _artifact_arks(wp_json: dict) -> list[str]:
        out = []
        for d in wp_json.get("sourceDescriptions", []):
            if not str(d.get("resourceType", "")).endswith("DigitalArtifact"):
                continue
            m = ARK_RE.search(d.get("about", ""))
            if m:
                out.append(m.group(0))
        return out

    def waypoint_info(self, wc: str, cc: str) -> dict:
        js = self._wp_json(wc, cc)
        children = []
        for d in js.get("sourceDescriptions", []):
            if not str(d.get("resourceType", "")).endswith("Collection"):
                continue
            title = " | ".join(t.get("value", "") for t in d.get("titles", []))
            children.append(title[:100])
        n = js.get("links", {}).get("self", {}).get("results")
        return {"titles": children, "results": int(n) if n else None,
                "arks_here": len(self._artifact_arks(js))}

    def list_arks(self, wc: str, cc: str, pause: float = 1.5,
                  stop: Callable[[], bool] | None = None) -> list[str]:
        """Все образы фильма, с честной пагинацией.

        ВАЖНО (баг «60/60 при 100+ образах», 2026-11-10): «results» в
        self-ссылке ответа — РАЗМЕР СТРАНИЦЫ (обычно 60), а не общее число
        образов. Прежний код считал его тоталом и обрывал цикл после первой
        страницы. Теперь за страницами следим двумя путями: rel=next из
        ответа (надёжный) и start=N (страховка); конец — страница без новых
        образов."""
        arks: list[str] = []
        seen: set[str] = set()
        start = 0
        next_url: str | None = None
        while True:
            if stop and stop():
                raise FSError("остановлено")
            js = (self._wp_json_url(next_url) if next_url
                  else self._wp_json(wc, cc, start))
            part = [a for a in self._artifact_arks(js) if a not in seen]
            arks += part
            seen.update(part)
            log.info("list_arks: +%d (всего %d)", len(part), len(arks))
            if not part:
                break                      # новых нет — фильм кончился
            nxt = str((_links_by_rel(js).get("next") or {}).get("href") or "")
            if nxt:
                next_url = (nxt if nxt.startswith("http")
                            else urllib.parse.urljoin(WP_API, nxt))
            else:
                next_url = None
                start = len(arks)
            if len(arks) >= 20000:         # предохранитель
                log.warning("list_arks: потолок 20000 образов — останавливаюсь")
                break
            time.sleep(pause)
        if not arks:
            raise FSError("фильм не отдал ни одного образа "
                          "(проверь wc/cc и ссылку)")
        return arks

    # --- образ ------------------------------------------------------
    def image_href(self, ark: str, cc: str) -> str:
        r = _request("GET", IMG_API + ark, params={"cc": cc},
                     headers=self._bearer_headers(), timeout=self.timeout)
        js = self._json(r, f"images/{ark[:24]}")
        href = (js.get("links", {}).get("image-stream-image-dist") or {}).get("href")
        if not href:
            raise TokenExpired(
                f"у образа {ark[:24]} нет связи image-stream-image-dist — "
                f"обычно это значит, что бета-токен истёк")
        return href

    def download_image(self, ark: str, cc: str) -> bytes:
        href = self.image_href(ark, cc)
        r1 = _request("GET", href,
                      headers={"Cookie": self._cookie_header(),
                               "Accept": "*/*"},
                      allow_redirects=False, timeout=self.timeout)
        if r1.status_code in (301, 302, 303, 307):
            loc = r1.headers.get("location")
            if not loc:
                raise FSError(f"редирект без Location у {ark[:24]}")
            r2 = _request("GET", loc, headers={"Accept": "*/*"}, timeout=180)
            if r2.status_code != 200:
                raise FSError(f"S3-хоп HTTP {r2.status_code} у {ark[:24]}")
            return r2.content
        if r1.status_code == 200 and "image" in (r1.headers.get("content-type") or ""):
            return r1.content
        if r1.status_code == 401:
            raise CookieExpired(
                "401 на sg30p0 — кука fssessionid протухла, вставь новую")
        raise FSError(f"хоп 1 HTTP {r1.status_code} у {ark[:24]}")

    def download_image_by_apid(self, apid: str) -> bytes:
        """Скачать образ напрямую из DAS по его apid (TH-…).

        URL {DAS}/{apid}/dist.jpg — тот же, что отдаёт images-API в
        rel=image-stream-image-dist; хоп тот же (кука → 302 → S3).
        Бета-токен НЕ нужен — только кука. Так качаются и образы вне
        арк-партий (хвост книги за партией из 60).
        """
        if not apid.startswith("TH-"):
            raise FSError(f"странный apid: {apid[:24]}")
        r1 = _request("GET", DAS_API + apid + "/dist.jpg",
                      headers={"Cookie": self._cookie_header(),
                               "Accept": "*/*"},
                      allow_redirects=False, timeout=self.timeout)
        if r1.status_code in (301, 302, 303, 307):
            loc = r1.headers.get("location")
            if not loc:
                raise FSError(f"редирект без Location у {apid}")
            r2 = _request("GET", loc, headers={"Accept": "*/*"}, timeout=180)
            if r2.status_code != 200:
                raise FSError(f"S3-хоп HTTP {r2.status_code} у {apid}")
            return r2.content
        if r1.status_code == 200 and "image" in (r1.headers.get("content-type") or ""):
            return r1.content
        if r1.status_code == 401:
            raise CookieExpired(
                "401 на sg30p0 — кука fssessionid протухла, вставь новую")
        raise FSError(f"хоп 1 HTTP {r1.status_code} у {apid}")