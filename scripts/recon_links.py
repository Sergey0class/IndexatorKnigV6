#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""recon_links.py — разведчик бекенда FS Books вокруг FamilySearch-ссылок.

Только читает. Ничего не меняет, в сеть не ходит.

Печатает структурированный отчёт:
  0. сводка (что есть/чего нет);
  1. fsbooks/infra/fs/links.py (полный исходник);
  2. все места, где используется parse_link (AST-скан fsbooks-backend/);
  3. все строки с groupId / wc= / cc= / ARK_RE (grep, до 60 на слово);
  4. tests/unit/test_links.py (полный исходник);
  5. живые пробы parse_link на реальных ссылках (старый, новый numeric,
     новый compound, голый wc, мусор) — увидим ТЕКУЩЕЕ поведение ДО патча;
  6. манифесты data/books/*/manifest.json — какие поля реально есть;
  7. итог.

Запуск из fsbooks-backend/:
    python scripts/recon_links.py
    python scripts/recon_links.py --json > recon.json
    python scripts/recon_links.py --no-files       # без дампов файлов
"""
from __future__ import annotations

import argparse
import ast
import json
import os
import sys
import traceback
from pathlib import Path

# ROOT = .../fsbooks-backend (скрипт лежит в fsbooks-backend/scripts/)
ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

SKIP_DIRS = {"__pycache__", ".venv", "venv", "node_modules", ".git",
             ".pytest_cache", ".mypy_cache", ".ruff_cache",
             "dist", "build", "data"}

LINKS_FILE = ROOT / "fsbooks" / "infra" / "fs" / "links.py"
LINK_TESTS = ROOT / "tests" / "unit" / "test_links.py"

GREP_WORDS = ["groupId", "wc=", "cc=", "parse_link", "ARK_RE"]
GREP_CAP = 60

PROBES = [
    ("старый (полный viewer)",
     "https://www.familysearch.org/ark:/61903/3:1:3QS7-89Z9-X3BV"
     "?wc=QPXM-G5T%3A1047422401%2C1047506901&cc=1931806"),
    ("новый numeric groupId (из чата)",
     "https://www.familysearch.org/ark:/61903/3:1:3QS7-99Z9-F39Q"
     "?lang=en&i=0&groupId=1931806"),
    ("новый compound groupId (из чата)",
     "https://www.familysearch.org/ark:/61903/3:1:3QS7-99Z9-F39Q"
     "?view=explore&groupId=M99K-6SW&grid=on&lang=en"),
    ("голый wc (без URL)",
     "S2PW-166:1302314903,1302314904"),
    ("мусор (нет ни wc, ни ark)",
     "https://example.com/no-wc"),
]


def _skip(path: Path) -> bool:
    return bool(set(path.parts) & SKIP_DIRS)


def _read(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8", errors="replace")
    except Exception as e:
        return f"<не читается: {e}>"


def _ast_scan(root: Path) -> dict:
    imports: list[tuple[str, int, str]] = []
    calls: list[tuple[str, int, str]] = []
    for py in sorted(root.rglob("*.py")):
        if _skip(py):
            continue
        try:
            tree = ast.parse(py.read_text(encoding="utf-8"))
        except Exception:
            continue
        rel = str(py.relative_to(root))
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom) and node.module:
                if node.module.endswith("links"):
                    for alias in node.names:
                        if alias.name == "parse_link":
                            imports.append(
                                (rel, node.lineno,
                                 f"from {node.module} import {alias.name}"))
            if isinstance(node, ast.Call):
                f = node.func
                name = getattr(f, "id", None) or getattr(f, "attr", None)
                if name == "parse_link":
                    calls.append((rel, node.lineno, "parse_link(...)"))
    return {"imports": imports, "calls": calls}


def _grep(root: Path, words: list[str]) -> dict:
    out: dict[str, list[tuple[str, int, str]]] = {w: [] for w in words}
    for py in sorted(root.rglob("*.py")):
        if _skip(py):
            continue
        try:
            lines = py.read_text(
                encoding="utf-8", errors="replace").splitlines()
        except Exception:
            continue
        rel = str(py.relative_to(root))
        for i, ln in enumerate(lines, 1):
            for w in words:
                if w in ln and len(out[w]) < GREP_CAP:
                    out[w].append((rel, i, ln.strip()[:160]))
    return out


def _probes() -> dict:
    try:
        from fsbooks.infra.fs.links import parse_link  # type: ignore
    except Exception as e:
        return {"error": f"не удалось импортировать parse_link: {e}",
                "trace": traceback.format_exc()[-800:]}
    items = []
    for name, url in PROBES:
        try:
            r = parse_link(url)
        except Exception as e:
            r = {"ok": False, "error": f"{type(e).__name__}: {e}"}
        items.append({"name": name, "url": url, "result": r})
    return {"probes": items}


def _manifests() -> list[dict]:
    candidates: list[Path] = []
    env = os.environ.get("FS_BOOKS_DATA")
    if env:
        candidates.append(Path(env))
    try:
        from app import config as cfgmod  # type: ignore
        candidates.append(cfgmod.data_dir(cfgmod.load()))
    except Exception:
        pass
    candidates.append(ROOT / "data")

    seen: set[Path] = set()
    results: list[dict] = []
    for base in candidates:
        base = Path(base)
        if base in seen or not base.is_dir():
            continue
        seen.add(base)
        books = base / "books"
        if not books.is_dir():
            results.append({"data_dir": str(base),
                            "error": "нет подкаталога books/"})
            continue
        for bd in sorted(books.iterdir()):
            if not bd.is_dir():
                continue
            mf = bd / "manifest.json"
            if not mf.exists():
                results.append({"folder": bd.name,
                                "error": "нет manifest.json"})
                continue
            try:
                m = json.loads(mf.read_text(encoding="utf-8"))
            except Exception as e:
                results.append({"folder": bd.name,
                                "error": f"manifest.json не читается: {e}"})
                continue
            results.append({
                "folder": bd.name,
                "keys": sorted(m.keys()),
                "wc": m.get("wc"),
                "cc": m.get("cc"),
                "ark": m.get("ark"),
                "link": (m.get("link") or "")[:90],
                "image_count": m.get("image_count"),
                "arks_n": len(m.get("arks") or []),
            })
        break  # первого найденного data_dir достаточно
    return results


def _summary(report: dict) -> dict:
    probes = (report.get("probes") or {}).get("probes") or []
    old_total = sum(1 for p in probes if "старый" in p["name"])
    old_ok = sum(1 for p in probes
                 if "старый" in p["name"] and p["result"].get("ok"))
    new_total = sum(1 for p in probes if "новый" in p["name"])
    new_ok = sum(1 for p in probes
                 if "новый" in p["name"] and p["result"].get("ok"))
    mfs = report.get("manifests") or []
    with_ark = sum(1 for m in mfs if "ark" in (m.get("keys") or []))
    return {
        "links_file_present": LINKS_FILE.exists(),
        "link_tests_present": LINK_TESTS.exists(),
        "parse_link_imports": len(report.get("ast", {}).get("imports", [])),
        "parse_link_calls": len(report.get("ast", {}).get("calls", [])),
        "groupId_mentions": len(report.get("grep", {}).get("groupId", [])),
        "old_probes_ok": f"{old_ok}/{old_total}",
        "new_probes_ok": f"{new_ok}/{new_total}",
        "manifests_with_ark_field": f"{with_ark}/{len(mfs)}",
    }


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--json", action="store_true",
                    help="машинный вывод (полный отчёт)")
    ap.add_argument("--no-files", action="store_true",
                    help="не печатать содержимое файлов (только сводка+пробы)")
    args = ap.parse_args(argv)

    report: dict = {
        "root": str(ROOT),
        "files": {},
        "ast": _ast_scan(ROOT),
        "grep": _grep(ROOT, GREP_WORDS),
        "probes": _probes(),
        "manifests": _manifests(),
    }
    if not args.no_files:
        for key, path in (("links", LINKS_FILE), ("link_tests", LINK_TESTS)):
            report["files"][key] = {
                "path": str(path),
                "exists": path.exists(),
                "text": _read(path) if path.exists() else "",
            }
    report["summary"] = _summary(report)

    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=1))
        return 0

    def h(title: str) -> None:
        print()
        print("=" * 78)
        print(f"  {title}")
        print("=" * 78)

    h("0. Сводка")
    for k, v in report["summary"].items():
        print(f"  {k}: {v}")

    if not args.no_files:
        h("1. fsbooks/infra/fs/links.py")
        print(report["files"]["links"]["text"] or "<нет файла>")

    h("2. Где используется parse_link (AST-скан)")
    a = report["ast"]
    if not a["imports"] and not a["calls"]:
        print("  (нигде не найден — возможно, другое имя)")
    for rel, line, code in a["imports"]:
        print(f"  import  {rel}:{line}: {code}")
    for rel, line, code in a["calls"]:
        print(f"  call    {rel}:{line}: {code}")

    h("3. Упоминания ключевых слов (до 60 на слово)")
    for w, hits in report["grep"].items():
        print(f"\n  -- {w!r} ({len(hits)}):")
        if not hits:
            print("     (нет)")
            continue
        for rel, line, code in hits:
            print(f"     {rel}:{line}: {code}")

    if not args.no_files:
        h("4. tests/unit/test_links.py")
        print(report["files"]["link_tests"]["text"] or "<нет файла>")

    h("5. Живые пробы parse_link (ДО патча)")
    p = report["probes"]
    if "error" in p:
        print(f"  [ERR] {p['error']}")
        if p.get("trace"):
            print(p["trace"])
    else:
        for item in p["probes"]:
            r = item["result"]
            ok = "[OK]" if r.get("ok") else "[FAIL]"
            print(f"\n  {ok} {item['name']}")
            print(f"       url: {item['url']}")
            for k in ("ok", "wc", "cc", "ark", "format", "error"):
                if k in r:
                    print(f"       {k}: {r[k]!r}")

    h("6. Манифесты data/books/*/manifest.json")
    mfs = report["manifests"]
    if not mfs:
        print("  (манифестов нет — data/ пуста)")
    for m in mfs:
        if "error" in m:
            print(f"  [ERR] {m.get('folder', m.get('data_dir'))}: "
                  f"{m['error']}")
            continue
        print(f"  [OK] {m['folder']}")
        print(f"       keys: {', '.join(m['keys'])}")
        print(f"       wc={m['wc']!r} cc={m['cc']!r} ark={m['ark']!r} "
              f"arks={m['arks_n']} image_count={m['image_count']}")
        print(f"       link: {m['link']!r}")

    print()
    print("ГОТОВО. Пришли вывод — по нему соберём авто-патч.")
    return 0


if __name__ == "__main__":
    sys.exit(main())