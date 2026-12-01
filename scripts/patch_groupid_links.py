#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""patch_groupid_links.py — авто-патч поддержки нового формата FamilySearch.

Что делает (все правки — атомарно, с бэкапом и авто-откатом):
  1. fsbooks/infra/fs/links.py    — новый parse_link (groupId + старый формат)
  2. fsbooks/infra/fs/client.py   — понятная ошибка list_arks при groupId
  3. tests/unit/test_links.py     — +6 тестов на новый формат
  4. прогоняет pytest tests/unit/test_links.py -v
  5. если красное — откатывает все три файла из .pre-groupid.bak

Идемпотентно: каждый шаг проверяет маркер и пропускает уже сделанное.

Использование:
    python scripts/patch_groupid_links.py
    python scripts/patch_groupid_links.py --dry-run
    python scripts/patch_groupid_links.py --no-tests
    python scripts/patch_groupid_links.py --no-rollback
    python scripts/patch_groupid_links.py --restore
    python scripts/patch_groupid_links.py --cleanup-backups
"""
from __future__ import annotations

import argparse
import datetime
import shutil
import subprocess
import sys
import traceback
from pathlib import Path

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

ROOT = Path(__file__).resolve().parent.parent
LINKS = ROOT / "fsbooks" / "infra" / "fs" / "links.py"
CLIENT = ROOT / "fsbooks" / "infra" / "fs" / "client.py"
TESTS = ROOT / "tests" / "unit" / "test_links.py"
BAK = ".pre-groupid.bak"


# ═══════════════════════════════════════════════════════════════════════════
# Новое содержимое файлов
# ═══════════════════════════════════════════════════════════════════════════

NEW_LINKS_PY = '''# -*- coding: utf-8 -*-
"""Разбор ссылок FamilySearch: старый формат (wc/cc) + новый (groupId).

Старый просмотрщик отдаёт ?wc=QPXM-G5T%3A104...&cc=1931806.
Новый просмотрщик (2024+) — /ark:/61903/3:1:ARK?groupId=X БЕЗ wc=
(см. recon-отчёт: numeric groupId = cc-коллекция; compound groupId =
id группы waypoints).

Поддерживаются оба:
  • старый — поведение 1:1 (characterization tests/unit/test_links.py);
  • новый  — wc = groupId; cc = groupId (если числовой) иначе default_cc.
             Если FamilySearch не откроет waypoints по groupId —
             list_arks в client.py выдаст понятную подсказку.
"""
from __future__ import annotations

import re
import urllib.parse

ARK_RE = re.compile(r"3:1:[0-9A-Z-]+[0-9A-Z]")

# Новый формат: /ark:/61903/3:1:3QS7-99Z9-F39Q?...groupId=X
_ARK_PATH_RE = re.compile(r"/ark:/\\d+/3:1:([0-9A-Z-]+)")
_GROUPID_RE = re.compile(r"[?&]groupId=([A-Za-z0-9-]+)")


def parse_link(raw: str, default_cc: str = "2156334") -> dict:
    """Разобрать ссылку просмотрщика FamilySearch.

    Возвращает:
      {"ok": True, "wc": ..., "cc": ..., "ark": ..., "format": "old"|"new"}
      {"ok": False, "error": "..."}

    Старый формат работает 1:1 (включая double-encoded cc внутри wc).
    Новый: wc=groupId, ark — из пути /ark:/N/3:1:..., cc — groupId при
    числовом значении (DGS = collection), иначе default_cc.
    """
    s = (raw or "").strip()
    if not s:
        return {"ok": False, "error": "пустая ссылка"}

    wc = cc = ark = ""
    fmt = "old"

    # ── старый: ?wc=... (иногда &cc= спрятан внутри wc после url-decode) ──
    m = re.search(r"[?&]wc=([^&\\s]+)", s)
    if m:
        wc = urllib.parse.unquote(m.group(1))
        wc = urllib.parse.unquote(wc)
        if "&cc=" in wc:
            wc, tail = wc.split("&cc=", 1)
            cc = tail.strip()
    elif re.fullmatch(r"[A-Z0-9]+-\\d+(?::[\\d,]+)+", s):
        # голый wc: QPXM-G5T:123,456
        wc = s

    # ── старый: ?cc=... отдельно ──
    m2 = re.search(r"[?&]cc=(\\d+)", s)
    if m2 and not cc:
        cc = m2.group(1)

    # ── новый: /ark:/...?groupId=... — только если wc ещё не нашли ──
    if not wc:
        m_ark = _ARK_PATH_RE.search(s)
        m_grp = _GROUPID_RE.search(s)
        if m_ark and m_grp:
            ark = "3:1:" + m_ark.group(1)
            gid = m_grp.group(1)
            wc = gid
            if not cc:
                # числовой groupId совпадает с cc (DGS); compound → default
                cc = gid if gid.isdigit() else ""
            fmt = "new"

    if not wc:
        return {"ok": False,
                "error": "в ссылке нет параметра wc= и не удалось вывести "
                         "идентификатор группы (groupId) — нужна ссылка из "
                         "просмотрщика FamilySearch на конкретный фильм/том"}

    # Старая валидация — только для старого формата: preserve characterization
    if fmt == "old":
        if ":" not in wc or not re.search(r"\\d", wc):
            return {"ok": False, "error": f"странный wc: {wc[:60]}"}

    return {"ok": True, "wc": wc, "cc": cc or str(default_cc),
            "ark": ark, "format": fmt}
'''


# Новый list_arks: сохраняет сигнатуру и алгоритм, добавляет только
# пояснительный hint при отказе waypoints по groupId (новый формат).
NEW_CLIENT_LIST_ARKS = '''    def list_arks(self, wc: str, cc: str, pause: float = 1.5,
                  stop: Callable[[], bool] | None = None) -> list[str]:
        """Список arks фильма с явной диагностикой для нового формата.

        Новый просмотрщик FamilySearch отдаёт ссылки с groupId вместо wc=
        (parse_link → wc=groupId). FamilySearch может не открыть waypoints
        по groupId — тогда сообщение подскажет взять ссылку старого формата.
        """
        arks: list[str] = []
        seen: set[str] = set()
        start = 0
        while True:
            if stop and stop():
                raise FSError("остановлено")
            try:
                js = self._wp_json(wc, cc, start)
            except FSError as e:
                # Новый формат (groupId, без ":") — вероятная причина отказа
                if wc and ":" not in wc:
                    raise FSError(
                        f"waypoints не открываются для «{wc[:60]}»: похоже, "
                        f"это новый формат ссылок FamilySearch (groupId вместо "
                        f"wc=). Нужна ссылка СТАРОГО формата с параметром wc= — "
                        f"открой ссылку на фильм БЕЗ query-строки (?...) — это "
                        f"вернёт старый просмотрщик с wc=. Исходная ошибка: {e}"
                    ) from e
                raise
            part = [a for a in self._artifact_arks(js) if a not in seen]
            arks += part
            seen.update(part)
            total = js.get("links", {}).get("self", {}).get("results")
            log.info("list_arks: +%d (всего %d из %s)",
                     len(part), len(arks), total)
            if not part or (total and len(arks) >= int(total)):
                break
            start = len(arks)
            time.sleep(pause)
        if not arks:
            raise FSError("фильм не отдал ни одного образа "
                          "(проверь wc/cc и ссылку)")
        return arks

    # --- образ ------------------------------------------------------
'''


NEW_TESTS_BLOCK = '''# ─────────── новый формат FamilySearch (groupId, 2024+) ───────────


@pytest.mark.char
def test_parse_new_format_numeric_groupid():
    """Новый формат: числовой groupId = cc = wc (DGS waypoint)."""
    url = ("https://www.familysearch.org/ark:/61903/3:1:3QS7-99Z9-F39Q"
           "?lang=en&i=0&groupId=1931806")
    r = parse_link(url)
    assert r["ok"] is True
    assert r["format"] == "new"
    assert r["wc"] == "1931806"
    assert r["cc"] == "1931806"
    assert r["ark"] == "3:1:3QS7-99Z9-F39Q"


@pytest.mark.char
def test_parse_new_format_compound_groupid():
    """Новый формат: compound groupId — wc=groupId, cc=default."""
    url = ("https://www.familysearch.org/ark:/61903/3:1:3QS7-99Z9-F39Q"
           "?view=explore&groupId=M99K-6SW&grid=on&lang=en")
    r = parse_link(url)
    assert r["ok"] is True
    assert r["format"] == "new"
    assert r["wc"] == "M99K-6SW"
    assert r["cc"] == "2156334"
    assert r["ark"] == "3:1:3QS7-99Z9-F39Q"


@pytest.mark.char
def test_parse_new_format_default_cc_custom():
    """default_cc прокидывается, если groupId compound (не числовой)."""
    url = ("https://www.familysearch.org/ark:/61903/3:1:3QS7-99Z9-F39Q"
           "?groupId=ABCD-123")
    r = parse_link(url, default_cc="5555")
    assert r["ok"] is True
    assert r["cc"] == "5555"
    assert r["wc"] == "ABCD-123"


@pytest.mark.char
def test_parse_old_format_has_format_field():
    """Старый формат: format='old', ark='' (обратная совместимость)."""
    url = "https://www.familysearch.org/ark:/x?wc=AB12-3%3A1%2C2&cc=9999"
    r = parse_link(url)
    assert r["ok"] is True
    assert r["format"] == "old"
    assert r["ark"] == ""
    assert r["wc"] == "AB12-3:1,2"
    assert r["cc"] == "9999"


@pytest.mark.char
def test_parse_new_format_requires_ark_path():
    """groupId без /ark:/.../3:1:... — не новый формат (не угадываем)."""
    url = "https://www.familysearch.org/?groupId=1931806"
    r = parse_link(url)
    assert r["ok"] is False
    assert "wc" in r["error"].lower()


@pytest.mark.char
def test_parse_new_format_preserves_old_validation():
    """Старая валидация wc для СТАРОГО формата не ослаблена."""
    assert parse_link("https://example.com/?wc=AB").get("ok") is False
    url = ("https://www.familysearch.org/ark:/61903/3:1:3QS7-99Z9-F39Q"
           "?groupId=AB")
    assert parse_link(url).get("ok") is True
'''


# ═══════════════════════════════════════════════════════════════════════════
# Помощники
# ═══════════════════════════════════════════════════════════════════════════

def _bak(path: Path) -> Path:
    return path.with_suffix(path.suffix + BAK)


def _backup(path: Path) -> bool:
    """Сделать бэкап, если ещё нет. True — создан; False — уже был."""
    b = _bak(path)
    if b.exists():
        return False
    shutil.copy2(path, b)
    return True


def _restore(path: Path) -> bool:
    b = _bak(path)
    if not b.exists():
        return False
    shutil.copy2(b, path)
    return True


# ═══════════════════════════════════════════════════════════════════════════
# Три шага патча
# ═══════════════════════════════════════════════════════════════════════════

def patch_links(dry: bool) -> str:
    if not LINKS.exists():
        return f"[SKIP] нет файла: {LINKS.relative_to(ROOT)}"
    text = LINKS.read_text(encoding="utf-8")
    if "_GROUPID_RE" in text:
        return "[SKIP] links.py: уже содержит поддержку groupId"
    if not dry:
        _backup(LINKS)
        LINKS.write_text(NEW_LINKS_PY, encoding="utf-8")
    return "[PATCHED] fsbooks/infra/fs/links.py"


def patch_client(dry: bool) -> str:
    if not CLIENT.exists():
        return f"[SKIP] нет файла: {CLIENT.relative_to(ROOT)}"
    text = CLIENT.read_text(encoding="utf-8")
    if "Нужна ссылка СТАРОГО формата с параметром wc=" in text:
        return "[SKIP] client.py: list_arks уже патчен"

    lines = text.splitlines(keepends=True)
    start = None
    for i, ln in enumerate(lines):
        if ln.startswith("    def list_arks(self, wc: str, cc: str"):
            start = i
            break
    if start is None:
        return ("[FAIL] client.py: не найден def list_arks(self, wc: str, cc: str) "
                "— пропускаю, файл не трогаю")
    end = None
    for j in range(start + 1, len(lines)):
        ln = lines[j]
        if ln.startswith("    def ") or (ln and ln[0] not in " \t\n#"):
            end = j
            break
    if end is None:
        end = len(lines)

    # Заменяем ровно [start, end) — включая пустую строку и комментарий
    # «# --- образ ---» перед image_href: наш NEW_CLIENT_LIST_ARKS сам
    # заканчивается этим комментарием.
    new_text = "".join(lines[:start]) + NEW_CLIENT_LIST_ARKS + "".join(lines[end:])
    if not dry:
        _backup(CLIENT)
        CLIENT.write_text(new_text, encoding="utf-8")
    return "[PATCHED] fsbooks/infra/fs/client.py (list_arks)"


def patch_tests(dry: bool) -> str:
    if not TESTS.exists():
        return f"[SKIP] нет файла: {TESTS.relative_to(ROOT)}"
    text = TESTS.read_text(encoding="utf-8")
    if "test_parse_new_format_numeric_groupid" in text:
        return "[SKIP] test_links.py: новые тесты уже есть"
    if not dry:
        _backup(TESTS)
        TESTS.write_text(text.rstrip() + "\n\n\n" + NEW_TESTS_BLOCK,
                         encoding="utf-8")
    return "[PATCHED] tests/unit/test_links.py (+6 тестов)"


# ═══════════════════════════════════════════════════════════════════════════
# Прогон тестов / откат
# ═══════════════════════════════════════════════════════════════════════════

def run_tests() -> int:
    print("\n" + "=" * 78)
    print("  pytest tests/unit/test_links.py -v")
    print("=" * 78 + "\n")
    try:
        r = subprocess.run(
            [sys.executable, "-m", "pytest", "tests/unit/test_links.py", "-v"],
            cwd=str(ROOT), timeout=300)
        return int(r.returncode)
    except FileNotFoundError:
        print("[FAIL] pytest не запускается (sys.executable?)", file=sys.stderr)
        return 127
    except subprocess.TimeoutExpired:
        print("[FAIL] pytest timeout 300 с", file=sys.stderr)
        return 124
    except Exception:
        traceback.print_exc()
        return 1


def rollback(no_rollback: bool) -> None:
    if no_rollback:
        print("\n[ROLLBACK ОТКЛЮЧЁН] файлы оставлены как есть. Бэкапы:")
        for p in (LINKS, CLIENT, TESTS):
            if _bak(p).exists():
                print(f"  {_bak(p).relative_to(ROOT)}  ->  {p.name}")
        return
    print("\n[ROLLBACK] восстановление из .pre-groupid.bak ...")
    for p in (LINKS, CLIENT, TESTS):
        if _restore(p):
            print(f"  ok  {p.relative_to(ROOT)}")
        else:
            print(f"  --  {p.relative_to(ROOT)}: бэкапа нет")


# ═══════════════════════════════════════════════════════════════════════════
# main
# ═══════════════════════════════════════════════════════════════════════════

def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--dry-run", action="store_true",
                    help="показать действия, файлы не трогать")
    ap.add_argument("--no-tests", action="store_true",
                    help="не запускать pytest")
    ap.add_argument("--no-rollback", action="store_true",
                    help="при красных тестах НЕ откатывать")
    ap.add_argument("--restore", action="store_true",
                    help="восстановить из .bak и выйти")
    ap.add_argument("--cleanup-backups", action="store_true",
                    help="удалить .bak (отдельно от --restore)")
    args = ap.parse_args(argv)

    print("=" * 78)
    print(f"  ROOT = {ROOT}")
    print(f"  время = {datetime.datetime.now():%Y-%m-%d %H:%M:%S}")
    print(f"  python = {sys.executable}")
    print("=" * 78)

    if args.restore:
        print("\n[RESTORE]")
        for p in (LINKS, CLIENT, TESTS):
            if _restore(p):
                print(f"  ok  {p.relative_to(ROOT)}")
            else:
                print(f"  --  {p.relative_to(ROOT)}: бэкапа нет")
        return 0

    if args.cleanup_backups:
        print("\n[CLEANUP]")
        for p in (LINKS, CLIENT, TESTS):
            b = _bak(p)
            if b.exists():
                b.unlink()
                print(f"  del {b.relative_to(ROOT)}")
            else:
                print(f"  --  {b.relative_to(ROOT)}: нет")
        return 0

    missing = [p for p in (LINKS, CLIENT, TESTS) if not p.exists()]
    if missing:
        print("\n[ABORT] не все файлы найдены (не тот ROOT?):")
        for p in missing:
            print(f"  MISSING {p}")
        return 2

    print("\n[1/3] links.py")
    print("  " + patch_links(args.dry_run))
    print("[2/3] client.py")
    print("  " + patch_client(args.dry_run))
    print("[3/3] test_links.py")
    print("  " + patch_tests(args.dry_run))

    if args.dry_run:
        print("\n--dry-run: файлы не изменены.")
        return 0

    if args.no_tests:
        print("\n--no-tests: pytest не запускаю.")
        return 0

    rc = run_tests()
    if rc == 0:
        print("\n[GREEN] тесты прошли — патч принят.")
        print("бэкапы:")
        for p in (LINKS, CLIENT, TESTS):
            b = _bak(p)
            if b.exists():
                print(f"  {b.relative_to(ROOT)}")
        print("\nУдалить бэкапы, когда убедишься:")
        print("  python scripts/patch_groupid_links.py --cleanup-backups")
        print("Откатить, если что:")
        print("  python scripts/patch_groupid_links.py --restore")
        return 0

    print(f"\n[RED] pytest вернул {rc}")
    rollback(args.no_rollback)
    return 1


if __name__ == "__main__":
    sys.exit(main())