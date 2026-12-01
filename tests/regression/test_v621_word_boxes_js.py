# -*- coding: utf-8 -*-
"""v6.2.1 (баг 5): функциональный тест геометрии пословных боксов.

computeWordBox() из web/app.js исполняется в Node с боевыми данными:
координаты бокса обязаны попадать ТОЧНО по искомому слову внутри
строки — доля ширины строки по позициям символов.
"""
from __future__ import annotations

import json
import re
import subprocess
import sys
from pathlib import Path

import pytest

WEB = Path(__file__).resolve().parents[2] / "web"
APP_JS = (WEB / "app.js").read_text(encoding="utf-8")


def _extract_fn(name: str) -> str:
    m = re.search(rf"function {name}\([^)]*\)\s*\{{[\s\S]*?\n\}}",
                  APP_JS)
    if not m:
        pytest.fail(f"функция {name} не найдена в app.js")
    return m.group(0)


@pytest.mark.skipif(sys.platform == "win32", reason="node в wsl")
def test_word_box_geometry_exact():
    """Бокс вычисляется по позиции слова в тексте строки — точные
    проценты, клампинг в границы строки."""
    fn = _extract_fn("computeWordBox")
    script = fn + """
const L1 = "Иван да Марья".length;        // 13
const L2 = "Андрей у Попова, Андрей у Попова".length;  // 32
const cases = [
  // [bbox, text, s, e, ожидание {x1,x2,y1,y2} в долях 0..1]
  // "Марья" в "Иван да Марья": s=8, e=13 (конвенция бэкенда)
  {bbox:[0.10,0.20,0.70,0.30], text:"Иван да Марья", s:8, e:13,
   want:{x1:0.10+0.60*(8/L1), x2:0.10+0.60*(13/L1), y1:0.20, y2:0.30}},
  {bbox:[0.00,0.02,0.50,0.06], text:"Иван", s:0, e:4,
   want:{x1:0.00, x2:0.50, y1:0.02, y2:0.06}},
  // второе вхождение в той же строке: s=17, e=23
  {bbox:[0.10,0.20,0.70,0.30], text:"Андрей у Попова, Андрей у Попова",
   s:17, e:23,
   want:{x1:0.10+0.60*(17/L2), x2:0.10+0.60*(23/L2), y1:0.20, y2:0.30}},
];
let fail = 0;
for (const c of cases) {
  const got = computeWordBox(c.bbox, c.text, c.s, c.e);
  const w = c.want;
  const near = (a,b) => Math.abs(a-b) < 1e-9;
  if (!near(got.x1,w.x1)||!near(got.x2,w.x2)||!near(got.y1,w.y1)||!near(got.y2,w.y2)) {
    console.log("FAIL", JSON.stringify({got, want:w}));
    fail++;
  }
}
// клампинг: спан за пределами строки не даёт бокс вне [0..1]
const bad = computeWordBox([0.1,0.1,0.5,0.2], "текст", 3, 99);
if (bad === null || bad.x2 > 0.5 + 1e-9) { console.log("FAIL clamp", JSON.stringify(bad)); fail++; }
// пустой/битый bbox → null (не рисуем мусор)
if (computeWordBox(null, "текст", 0, 4) !== null) { console.log("FAIL nullbbox"); fail++; }
if (computeWordBox([0.1,0.1,0.5,0.2], "текст", 5, 3) !== null) { console.log("FAIL invspan"); fail++; }
if (fail) process.exit(1);
console.log("OK " + cases.length + " cases");
"""
    r = subprocess.run(["node", "-e", script], capture_output=True,
                       text=True, timeout=30)
    assert r.returncode == 0, \
        f"computeWordBox провалился: {r.stdout}\n{r.stderr}"
    assert "OK" in r.stdout


def test_occ_geometry_from_spans():
    """Раскладка вхождений hits[{line_n,s,e}] → {box, entry} для
    оверлея и панели: одна функция-источник (renderOccurrences-хелпер)."""
    fn = _extract_fn("occurrencesFromHits") if "occurrencesFromHits" \
        in APP_JS else None
    if fn is None:
        pytest.fail("occurrencesFromHits не найдена в app.js")
    script = fn + """
const hits = [
  {line_n:3, t:0, term:"Андрей", s:0, e:6},
  {line_n:3, t:0, term:"Андрей", s:17, e:23},
  {line_n:5, t:1, term:"Марья", s:null, e:null},
];
const lines = [
  {line_n:3, text:"Андрей у Никиткина, Андрей у Попова", bbox:[0.1,0.2,0.7,0.3]},
  {line_n:5, text:"двор 4", bbox:[0.05,0.4,0.9,0.45]},
  {line_n:7, text:"нет хита", bbox:[0.0,0.5,0.5,0.55]},
];
const occ = occurrencesFromHits(hits, lines);
let fail = 0;
if (occ.length !== 3) { console.log("FAIL len", occ.length); fail++; }
if (!(occ[0].kind === "word" && occ[0].s === 0 && occ[0].e === 6)) { console.log("FAIL w0"); fail++; }
if (!(occ[1].kind === "word" && occ[1].line_n === 3 && occ[1].s === 17)) { console.log("FAIL w1"); fail++; }
if (occ[2].kind !== "line") { console.log("FAIL fallback line", JSON.stringify(occ[2])); fail++; }
// строка без хитов не попадает в вхождения
if (occ.some(o => o.line_n === 7)) { console.log("FAIL extra"); fail++; }
if (fail) process.exit(1);
console.log("OK occurrences");
"""
    r = subprocess.run(["node", "-e", script], capture_output=True,
                       text=True, timeout=30)
    assert r.returncode == 0, \
        f"occurrencesFromHits провалился: {r.stdout}\n{r.stderr}"
    assert "OK" in r.stdout
