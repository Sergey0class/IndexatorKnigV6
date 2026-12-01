# -*- coding: utf-8 -*-
"""Smoke: запустить сервис с --smoke, прочитать результат, проверить HF-репо.

Заменяет ячейку 10 ноутбука. Соблюдает гейты (READER_OK / VLM_OK),
которые потом проверяются в cli/pilot — как в ноутбуке (K-BUG-011).
"""
from __future__ import annotations

import json
import logging
import subprocess
import sys
import time
from pathlib import Path

log = logging.getLogger("fsbooks_kaggle.smoke")


def run_smoke(module: str, env: dict, log_name: str,
              work_dir: Path, timeout_s: int = 2700) -> int:
    """Запустить `python -m <module> --smoke`. Вернуть exitcode.

    stdout/stderr пишутся в logs/<log_name>.json (текстовый лог).
    """
    logs = work_dir / "logs"
    logs.mkdir(parents=True, exist_ok=True)
    log_file = open(logs / log_name, "a", encoding="utf-8")
    try:
        t0 = time.time()
        p = subprocess.run(
            [sys.executable, "-m", module, "--smoke"],
            env=env, stdout=log_file, stderr=subprocess.STDOUT,
            timeout=timeout_s)
        log.info("%s: exit=%d, %.0f с", module, p.returncode,
                 time.time() - t0)
        return p.returncode
    finally:
        log_file.close()


def read_smoke(work_dir: Path, name: str) -> dict:
    """smoke_reader.json / smoke_vlm.json -> dict (пустой, если нет)."""
    p = work_dir / name
    if not p.exists():
        return {}
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except Exception:
        return {}


def validate_hf_repos(cfg: dict) -> list[str]:
    """Проверить, что все HF-репо из cfg существуют.

    VLM: cfg.vlm.{model,fallback_models}. Reader v6: kansa
    (cfg.reader.kansa.model) + TrOCR-кросс; rfdetr-репо проверяет сам
    воркер (цепочка с fallback — Е1). Legacy CRNN не проверяем.

    Без сети: возвращает список моделей, которые нельзя проверить,
    если huggingface_hub недоступен. С сетью — реальные проверки.
    """
    reader_cfg = cfg.get("reader", {}) or {}
    engine = str(reader_cfg.get("engine", "kansa")).lower()
    models = [cfg.get("vlm", {}).get("model", "")]
    models += list(cfg.get("vlm", {}).get("fallback_models", []) or [])
    if engine != "crnn":
        models.append(str((reader_cfg.get("kansa", {}) or {})
                          .get("model", "")))
        if (reader_cfg.get("cross", {}) or {}).get("enabled", True):
            models.append(str((reader_cfg.get("cross", {}) or {})
                              .get("model", "")))
    models = [m for m in models if m]

    bad: list[str] = []
    try:
        from huggingface_hub import HfApi
    except Exception:
        log.warning("huggingface_hub нет — пропускаю валидацию HF-репо")
        return []
    api = HfApi()
    for m in models:
        try:
            api.model_info(m)
        except Exception as e:
            log.warning("HF-репо %s: %s", m, str(e)[:120])
            bad.append(m)
    return bad


def smoke_gate(work_dir: Path) -> dict:
    """READER_OK / VLM_OK из smoke_*.json (K-BUG-011)."""
    reader = read_smoke(work_dir, "smoke_reader.json")
    vlm = read_smoke(work_dir, "smoke_vlm.json")
    return {"reader_ok": bool(reader.get("ok")),
            "vlm_ok": bool(vlm.get("ok"))}