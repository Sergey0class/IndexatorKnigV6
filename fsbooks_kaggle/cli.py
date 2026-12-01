"""python -m fsbooks_kaggle {serve|smoke|stop|version}.

Ячейки ноутбука вызывают эти команды вместо 60 КБ Python-в-строках.
"""
from __future__ import annotations

import argparse
import json
import logging
import os
import sys
from pathlib import Path

from . import VERSION
from .config import load_cfg


def _work_dir() -> Path:
    return Path(os.environ.get("FSBOOKS_KAGGLE_WORK", "/kaggle/working"))


def cmd_version(_args) -> int:
    print(VERSION)
    return 0


def cmd_smoke(args) -> int:
    from .deploy import smoke as smoke_mod
    from .deploy.runner import reader_module
    work = _work_dir()
    cfg = load_cfg()
    if not args.skip_hf:
        bad = smoke_mod.validate_hf_repos(cfg)
        if bad:
            print("HF-репо не найдены:", ", ".join(bad), file=sys.stderr)
            return 2
    common = {"FSBOOKS_KAGGLE_WORK": str(work), "SMOKE_OUT": str(work)}
    rc_r = smoke_mod.run_smoke(
        reader_module(cfg),
        dict(os.environ, **common, CUDA_VISIBLE_DEVICES="1",
             READER_CFG=json.dumps(cfg)),
        "smoke_reader.log", work)
    rc_v = smoke_mod.run_smoke(
        "fsbooks_kaggle.services.structurer",
        dict(os.environ, **common, CUDA_VISIBLE_DEVICES="0",
             VLM_CFG=json.dumps(cfg)),
        "smoke_vlm.log", work)
    gate = smoke_mod.smoke_gate(work)
    print(json.dumps({"rc_reader": rc_r, "rc_vlm": rc_v, **gate},
                     ensure_ascii=False))
    return 0 if gate["reader_ok"] else 1


def cmd_serve(_args) -> int:
    from .deploy.runner import RUN, save_pids, start_pipeline
    work = _work_dir()
    print("запускаю reader + structurer + gateway...")
    start_pipeline(work_dir=work)
    pids = {name: p.pid for name, p in RUN.items() if p.pid}
    save_pids(work, pids)
    print("готово; /health на http://127.0.0.1:8000/health")
    print("PID:", work / "run_pids.json")
    return 0




# ─────────────────────── pilot: прогон датасета (без туннеля) ─────────────

def cmd_pilot(args) -> int:
    """Прогон всех страниц из датасета через локальный gateway.

    Ячейка «Пилот» в ноутбуке. Без туннеля: gateway уже поднят через `serve`.
    """
    import base64
    import glob
    from pathlib import Path

    import requests

    ds = Path(args.dataset)
    if not ds.exists():
        print(f"dataset не найден: {ds}", file=sys.stderr)
        return 2
    pages: list[str] = []
    for ext in ("*.jpg", "*.jpeg", "*.png", "*.JPG", "*.PNG"):
        pages.extend(glob.glob(str(ds / "**" / ext), recursive=True))
    pages = sorted(set(pages))
    if not pages:
        print(f"в {ds} не найдено изображений", file=sys.stderr)
        return 2

    api_key = ""
    tok = _work_dir() / "api_token.txt"
    if tok.exists():
        api_key = tok.read_text(encoding="utf-8").strip()
    headers = {"X-API-Key": api_key} if api_key else {}

    items = []
    for p in pages:
        items.append({
            "page_id": Path(p).stem,
            "book": Path(p).parent.name,
            "doc_type": args.doc_type,
            "image_b64": base64.b64encode(Path(p).read_bytes()).decode(),
        })
    print(f"страниц: {len(items)}, mode={args.mode}, "
          f"gateway=http://127.0.0.1:{args.port}")

    # K-BUG-5 (аудит 2026-11-07): раньше ВСЕ страницы уходили одним
    # /ocr/batch (сотни МБ JSON в памяти, фиксированный timeout=7200,
    # потеря результатов при таймауте) и усиливали K-BUG-1 (общий
    # deadline батча). Теперь — чанки по 10 страниц; таймаут — по числу
    # страниц; сбой чанка не роняет прогон.
    CHUNK = 10
    failed = 0
    for off in range(0, len(items), CHUNK):
        chunk = items[off:off + CHUNK]
        timeout = 120 * len(chunk) + 300
        try:
            r = requests.post(
                f"http://127.0.0.1:{args.port}/ocr/batch",
                json={"items": chunk, "mode": args.mode,
                      "doc_type": args.doc_type, "sub": args.sub,
                      "force": True},
                headers=headers, timeout=timeout)
            js = r.json()
        except Exception as e:
            print(f"  ✗ чанк {off // CHUNK + 1} "
                  f"(страницы {off + 1}–{off + len(chunk)}): {e}",
                  file=sys.stderr)
            failed += len(chunk)
            continue
        for c in js.get("cards", []):
            if c.get("ok"):
                m = c.get("data", {}).get("meta", {})
                print(f"  ✓ {c.get('page_id')}: "
                      f"строк {m.get('htr', {}).get('n_lines')}, "
                      f"записей {m.get('vlm', {}).get('n_records')}")
            else:
                failed += 1
                print(f"  ✗ {c.get('page_id')}: {c.get('error', '')[:120]}")
    if failed:
        print(f"неудачных страниц: {failed} из {len(items)}", file=sys.stderr)
    return 0 if failed == 0 else 1


def cmd_stop(_args) -> int:
    from .deploy.runner import stop, stop_by_pids
    work = _work_dir()
    # сначала RUN текущего процесса (если serve был тут же), потом PID-файл
    s1 = stop(["tunnel", "gateway", "vlm", "reader"])
    s2 = stop_by_pids(work)
    all_stopped = list(dict.fromkeys(s1 + s2))
    print("остановлено:", ", ".join(all_stopped) or "—")
    return 0


def main(argv: list[str] | None = None) -> int:
    logging.basicConfig(level=logging.INFO,
                        format="%(asctime)s %(levelname)s %(message)s")
    p = argparse.ArgumentParser(prog="fsbooks_kaggle")
    sub = p.add_subparsers(dest="cmd", required=True)

    sub.add_parser("version").set_defaults(func=cmd_version)

    sp = sub.add_parser("smoke")
    sp.add_argument("--skip-hf", action="store_true",
                     help="пропустить проверку HF-репо (нет сети/квоты)")
    sp.set_defaults(func=cmd_smoke)

    sub.add_parser("serve").set_defaults(func=cmd_serve)
    sub.add_parser("stop").set_defaults(func=cmd_stop)

    pp = sub.add_parser("pilot")
    pp.add_argument("--dataset", required=True,
                     help="путь к /kaggle/input/<pages-dataset>")
    pp.add_argument("--doc-type", default="исповедка")
    pp.add_argument("--mode", default="htr+vlm")
    pp.add_argument("--sub", default="pilot")
    pp.add_argument("--port", type=int, default=8000)
    pp.set_defaults(func=cmd_pilot)

    args = p.parse_args(argv)
    return int(args.func(args) or 0)


if __name__ == "__main__":
    sys.exit(main())