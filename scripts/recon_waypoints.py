#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""recon_waypoints.py — живая проба FamilySearch по groupId-ссылке (v2).

Версия 1 ходила через urllib — FamilySearch (Incapsula) отдавал
403 / errorCode 15 (нет браузерного fingerprint). Боевой клиент ходит
через curl_cffi impersonate=chrome (fsbooks/infra/fs/http.py), поэтому
здесь — ТОТ ЖЕ `_request`. Плюс кука fssessionid и бета-токен из
secrets.yaml — как в проде.

Проверки по порядку:
  A. parse_link(url).
  B. FSClient.list_arks(wc, cc) — ПРОД-ПУТЬ целиком (финальный тест:
     если даёт arks — патч закрыт).
  C. waypoints/{wc}?cc={cc} через _request — диагностика.
  D. beta.../records/images/{ark} с Bearer — если C не открыл, ищем
     parent-wc/cc в ответе.
  E. waypoints по parent — подтверждение fallback-стратегии.

Запуск:
    python scripts/recon_waypoints.py "https://..."
    python scripts/recon_waypoints.py --no-secrets "https://..."   # без куки/токена
    python scripts/recon_waypoints.py --no-list-arks "https://..." # только диагностика
"""
from __future__ import annotations

import argparse
import json
import sys
import time
import urllib.parse
from pathlib import Path

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

# Боевой HTTP-слой бекенда (curl_cffi impersonate=chrome + keep-alive)
from fsbooks.infra.fs.http import _request                     # noqa: E402
from fsbooks.infra.fs.links import ARK_RE, parse_link           # noqa: E402
from fsbooks.infra.fs.client import FsClientImpl                # noqa: E402
from fsbooks.ports.fs import FSError                            # noqa: E402

WP_API = "https://www.familysearch.org/platform/records/waypoints/"
IMG_API = "https://beta.familysearch.org/platform/records/images/"


# ─────────────────────────── secrets.yaml ────────────────────────────────
def load_secrets_safe() -> dict:
    """Читает secrets.yaml (cookie, token); не падает, если файла нет."""
    try:
        from app import config as cfgmod                       # type: ignore
        return cfgmod.load_secrets()
    except Exception:
        pass
    p = ROOT / "secrets.yaml"
    if not p.exists():
        return {"fs": {"cookie": "", "token": ""}}
    try:
        import yaml
        data = yaml.safe_load(p.read_text(encoding="utf-8")) or {}
        fs = data.get("fs") or {}
        return {"fs": {"cookie": str(fs.get("cookie") or ""),
                       "token": str(fs.get("token") or "")}}
    except Exception:
        return {"fs": {"cookie": "", "token": ""}}


def _cookie_header(cookie: str) -> str:
    if not cookie:
        return ""
    if "=" in cookie and "fssessionid=" in cookie:
        return cookie
    return "fssessionid=" + cookie


# ──────────────────────── HTTP-пробы через _request ──────────────────────
def get_json(url: str, *, bearer: str = "", cookie: str = "",
             params: dict | None = None, timeout: int = 20
             ) -> tuple[int, dict | str]:
    h = {"Accept": "application/json",
         "User-Agent": "fsbooks-recon/2.0"}
    if bearer:
        h["Authorization"] = "Bearer " + bearer
    if cookie:
        h["Cookie"] = _cookie_header(cookie)
    try:
        r = _request("GET", url, params=params, headers=h,
                     allow_redirects=False, timeout=timeout)
    except Exception as e:
        return 0, f"{type(e).__name__}: {e}"
    text = r.text or ""
    try:
        return r.status_code, json.loads(text)
    except Exception:
        return r.status_code, text[:500]


# ─────────────────────── извлечение arks / parent ────────────────────────
def _arks_here(js: dict) -> int:
    return sum(1 for d in js.get("sourceDescriptions", []) or []
               if str(d.get("resourceType", "")).endswith("DigitalArtifact")
               and ARK_RE.search(d.get("about", "")))


def _titles(js: dict) -> list[str]:
    out = []
    for d in js.get("sourceDescriptions", []) or []:
        t = " | ".join(x.get("value", "") for x in d.get("titles", []) or [])
        if t:
            out.append(t[:100])
    return out


def _parent_from_images(js: dict) -> tuple[str, str]:
    wc = cc = ""
    for d in js.get("sourceDescriptions", []) or []:
        q = urllib.parse.parse_qs(
            urllib.parse.urlparse(d.get("about", "")).query)
        wc = wc or (q.get("wc", [""])[0])
        cc = cc or (q.get("cc", [""])[0])
    if not wc:
        for link in (js.get("links", {}) or {}).values():
            q = urllib.parse.parse_qs(
                urllib.parse.urlparse(link.get("href", "")).query)
            wc = wc or (q.get("wc", [""])[0])
            cc = cc or (q.get("cc", [""])[0])
    return wc, cc


# ───────────────────────────── основной сценарий ─────────────────────────
def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("url", nargs="?", help="ссылка FamilySearch")
    ap.add_argument("--no-secrets", action="store_true",
                    help="не читать secrets.yaml (публичные запросы)")
    ap.add_argument("--no-list-arks", action="store_true",
                    help="пропустить прод-путь FSClient.list_arks")
    args = ap.parse_args(argv)

    url = args.url
    if not url:
        try:
            url = input("Ссылка FamilySearch: ").strip()
        except EOFError:
            return 2
    if not url:
        return 2

    secrets = ({"fs": {"cookie": "", "token": ""}} if args.no_secrets
               else load_secrets_safe())
    cookie = secrets["fs"].get("cookie") or ""
    token = secrets["fs"].get("token") or ""
    print("=" * 78)
    print("  0. secrets.yaml")
    print("=" * 78)
    print(f"    cookie: {'задана' if cookie else 'НЕ ЗАДАНА'}"
          f" ({len(cookie)} симв.)")
    print(f"    token : {'задан' if token else 'НЕ ЗАДАН'}"
          f" ({len(token)} симв.)")

    print("\n" + "=" * 78)
    print("  A. parse_link")
    print("=" * 78)
    p = parse_link(url)
    print(json.dumps(p, ensure_ascii=False, indent=1))
    if not p.get("ok"):
        print("\nВЕРДИКТ: FAIL — parse_link не разобрал ссылку")
        return 1
    wc, cc, ark = p["wc"], p["cc"], p.get("ark", "")
    print(f"\n    format={p.get('format')}  wc={wc!r}  cc={cc!r}  ark={ark!r}")

    # ── B. ПРОД-ПУТЬ: FSClient.list_arks (это и есть финальный тест) ──
    if not args.no_list_arks:
        print("\n" + "=" * 78)
        print("  B. FSClient.list_arks(wc, cc) — прод-путь целиком")
        print("=" * 78)
        if not cookie and not token:
            print("    (secrets не заданы — FamilySearch, скорее всего, 403; "
                  "попробуй без --no-secrets)")
        try:
            c = FsClientImpl(cookie, token, timeout=30)
            t0 = time.time()
            arks = c.list_arks(wc, cc, pause=0.0)
            dt = time.time() - t0
            print(f"    ✓ {len(arks)} arks за {dt:.1f} с, "
                  f"first 3 = {arks[:3]}")
            print("\nВЕРДИКТ: OK — list_arks работает на этой ссылке. "
                  "Патч GroupId полностью закрыт, качать книгу можно.")
            return 0
        except FSError as e:
            print(f"    ✗ FSError: {str(e)[:400]}")
            print("\n    (продолжаю диагностику — какие эндпоинты что отдают)")
        except Exception as e:
            print(f"    ✗ {type(e).__name__}: {e}")

    # ── C. waypoints напрямую — что отдаёт (для диагностики) ──
    print("\n" + "=" * 78)
    print(f"  C. waypoints/{wc}?cc={cc}  (через _request, curl_cffi)")
    print("=" * 78)
    url_wp = WP_API + urllib.parse.quote(wc, safe=":,")
    st, body = get_json(url_wp, cookie=cookie, params={"cc": cc, "start": 0})
    print(f"    HTTP {st}")
    if st == 200 and isinstance(body, dict):
        n = _arks_here(body)
        total = (body.get("links", {}).get("self", {}) or {}).get("results")
        print(f"    results={total}  arks_here={n}")
        if (t := _titles(body)):
            print(f"    titles[:3]={t[:3]}")
        if n:
            print("\nВЕРДИКТ: OK — waypoints по groupId отдаёт arks.")
            return 0
    else:
        print(f"    body[:300]={str(body)[:300]}")

    # ── D. /records/images/ARK с Bearer ──
    if not ark:
        print("\nВЕРДИКТ: FAIL — waypoints не открылись, ark нет")
        return 1
    print("\n" + "=" * 78)
    print(f"  D. beta.familysearch.org/.../images/{ark}")
    print("=" * 78)
    if not token:
        print("    (нет бета-токена в secrets — эндпоинт вернёт 403)")
    st2, body2 = get_json(IMG_API + ark, bearer=token, cookie=cookie,
                          params={"cc": cc})
    print(f"    HTTP {st2}")
    if not (st2 == 200 and isinstance(body2, dict)):
        print(f"    body[:300]={str(body2)[:300]}")
        print("\nВЕРДИКТ: NEEDS-TOKEN — нужен бета-токен в secrets.yaml "
              "(вкладка «Книги» → «Обменять на токен»)")
        return 3
    parent_wc, parent_cc = _parent_from_images(body2)
    print(f"    parent_wc={parent_wc!r}  parent_cc={parent_cc!r}")
    if not parent_wc:
        print("\nВЕРДИКТ: FAIL — в /records/images нет parent-waypoint")
        return 1

    # ── E. waypoints по parent ──
    print("\n" + "=" * 78)
    print(f"  E. waypoints/{parent_wc}?cc={parent_cc or cc}")
    print("=" * 78)
    st3, body3 = get_json(WP_API + urllib.parse.quote(parent_wc, safe=":,"),
                          cookie=cookie, params={"cc": parent_cc or cc})
    print(f"    HTTP {st3}")
    if st3 == 200 and isinstance(body3, dict):
        n3 = _arks_here(body3)
        print(f"    arks_here={n3}")
        if n3:
            print(f"\nВЕРДИКТ: FALLBACK — нужен find_waypoint_from_ark() "
                  f"в client.py ({n3} arks через parent).")
            return 0
    else:
        print(f"    body[:300]={str(body3)[:300]}")

    print("\nВЕРДИКТ: FAIL — ни groupId, ни parent не открылись.")
    return 1


if __name__ == "__main__":
    sys.exit(main())