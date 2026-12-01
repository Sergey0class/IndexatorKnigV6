# -*- coding: utf-8 -*-
"""smoke_full_book.py — живой смоук Problem 1 (итерация 2, 2026-11-11).

Прогоняет НОВУЮ логику перечисления (list_book_images) по трём книгам
пользователя, без куки/токена (перечисление анонимное):
  1. Казань д.1384 (ark 3:1:3QS7-99Z9-FSYT) — ждём 123 образа [737..859];
  2. koha (ark 3:1:3QS7-L99H-4QPZ) — film-режим, фильм 005477728, 749;
  3. linkB (wc S2PQ-W36:…, cc 2156334) — одна партия, 232 образа.
Плюс: parse_link на обеих новых ссылках пользователя.
"""
from __future__ import annotations

import sys
import time

sys.path.insert(0, str(__import__("pathlib").Path(__file__).resolve().parent.parent))

from fsbooks.infra.fs.client import FsClientImpl       # noqa: E402
from fsbooks.infra.fs.links import parse_link          # noqa: E402

LINK_A = ("https://www.familysearch.org/ark:/61903/3:1:3QS7-L99H-4QPZ"
          "?cat=koha%3A1348159&view=explore&grid=on&lang=ru&groupId=M9K8-67X")
LINK_B = ("https://www-ru.familysearch.org/ark:/61903/3:1:3QS7-99ZS-DVXL"
          "?wc=S2PQ-W36%3A1302314903%2C1302318301%2C1302985602%26cc%3D2156334"
          "&cc=2156334&lang=ru&i=0&groupId=2156334")

ok = True

print("=" * 78)
print("  0. parse_link: обе новые ссылки пользователя")
print("=" * 78)
for name, link, want in (("A koha", LINK_A, "ark"),
                         ("B wc+cc", LINK_B, "wc")):
    r = parse_link(link)
    good = r.get("ok") and (r.get(want) if want == "wc" else r.get("ark"))
    ok &= bool(good)
    print(f"  [{'✓' if good else '✗'}] {name}: "
          f"ark={r.get('ark', '')} wc={r.get('wc', '')[:40]} "
          f"cc={r.get('cc', '')} group_id={r.get('group_id', '')}")

c = FsClientImpl(cookie="", token="", timeout=40)

CASES = [
    ("Казань д.1384 (ждали 123)", "", "1931806",
     "3:1:3QS7-99Z9-FSYT", 123, (737, 859), "waypoint"),
    ("koha cat=1348159 (film 749)", "", "",
     "3:1:3QS7-L99H-4QPZ", 749, (1, 749), "film"),
    # linkB: партия сида = 232 арка, но КНИГА (вейпоинт «1815 г. д. 3»)
    # покрывает [6..678] = 673 образа — как и просмотрщик по нашей модели
    # (та же логика, что дала 123 для Казани)
    ("linkB 1815 г. д.3 (673)", "S2PQ-W36:1302314903,1302318301,1302985602",
     "2156334", "3:1:3QS7-99ZS-DVXL", 673, (6, 678), "waypoint"),
]

for name, wc, cc, ark, want_total, want_range, want_mode in CASES:
    print("\n" + "=" * 78)
    print(f"  {name}")
    print("=" * 78)
    try:
        t0 = time.time()
        info = c.list_book_images(wc, cc, ark=ark, pause=1.0)
        dt = time.time() - t0
        film = info.get("film", {})
        good = (info["total"] == want_total
                and info["mode"] == want_mode
                and (want_range is None
                     or (film.get("lo"), film.get("hi")) == want_range))
        ok &= good
        rng = (f"[{film.get('lo')}..{film.get('hi')}]"
               if film.get("lo") else "")
        print(f"  [{'✓' if good else '✗'}] mode={info['mode']} "
              f"total={info['total']} (ожидалось {want_total}) "
              f"фильм={film.get('dgs', '?')} {rng} "
              f"образов в фильме={film.get('images', '?')} за {dt:.1f} с")
        if not good:
            print("     ПОЛНЫЙ ОТВЕТ:", {k: v for k, v in info.items()
                                          if k != "entries"})
    except Exception as e:
        ok = False
        print(f"  [✗] {type(e).__name__}: {str(e)[:220]}")
    time.sleep(2.0)

print("\n" + "=" * 78)
print(f"  ИТОГ: {'ВСЁ ЗЕЛЁНОЕ' if ok else 'ЕСТЬ РАСХОЖДЕНИЯ'}")
print("=" * 78)
sys.exit(0 if ok else 1)