# -*- coding: utf-8 -*-
"""v6.3.3 (FIX-B): связные ошибки страниц — requeue, а не карточка ошибки.

Инцидент 2026-11-20 (журнал багов, п.4 + телеметрия 8-L/8-R): ядро
Kaggle умерло ~07:13 UTC; обе страницы в полёте (concurrency=2) упали
HTTP 530; порог паузы fail_streak_stop=5 при серии из 2 не достигнут —
S-2 промолчал, страницы записались ошибками, индексация «завершилась».

Новое поведение:
  • связная ошибка → страница в очередь (до indexer.requeue_attempts=3),
    карточки ошибки нет;
  • дефолт fail_streak_stop 5 → 2: два подряд связных сбоя = пауза
    (туннель лежит ≥24 с — poll_fail_tolerance уже пережил мигание).
"""
from __future__ import annotations

import threading
from pathlib import Path

from fsbooks.application.index_book import IndexJob


class TunnelDeadClient:
    """Все ocr — 530; health отсутствует (шлюз мёртв)."""

    def __init__(self):
        self.calls = 0

    def encode_image(self, path):
        return "b64"

    def ocr(self, *a, **kw):
        self.calls += 1
        raise RuntimeError("HTTP 530 на /ocr/async (туннель мигнул)")


def _make_job(tmp_path: Path, client, n_pages: int, **icfg) -> IndexJob:
    books_dir = tmp_path / "books"
    bd = books_dir / "b"
    (bd / "index").mkdir(parents=True)
    pages = [{"page_id": str(i + 1), "file": f"pages/{i+1:04d}.jpg",
              "card_ok": False} for i in range(n_pages)]
    cfg = {"indexer": {"concurrency": 2, "retries": 0,
                       "bad_json_retries": 0, **icfg},
           "ai": {"model": "a"}}
    return IndexJob(
        books_dir=books_dir,
        books=[{"id": 1, "folder": "b", "doc_type": "исповедка"}],
        client=client, cfg=cfg, mode="new", ranges="",
        stop_event=threading.Event(),
        pages_fn=lambda bid: pages,
        book_id_by_folder=lambda f: None,
        save_card=lambda *a, **kw: None,
    )


def test_connection_error_writes_no_card_until_attempts_end(tmp_path):
    """530 без паузы: 3 попытки на страницу → только потом карточка
    ошибки. Карточек после ПЕРВОЙ неудачи нет (инцидент 8-L/8-R)."""
    client = TunnelDeadClient()
    job = _make_job(tmp_path, client, n_pages=2, fail_streak_stop=0)
    job.run()
    # 2 страницы × 3 попытки = 6 звонков; ошибки — только на 3-й
    assert client.calls == 6, client.calls
    assert job.status["errors"] == 2, job.status


def test_default_streak_two_pauses(tmp_path):
    """Дефолт fail_streak_stop=2 (FIX-B2): ДВЕ страницы в полёте упали
    связными ошибками → пауза включается (в v6.3.2 при 5 — никогда).
    Пауза истекает (шлюз мёртв, health нет) → state=error, карточек
    ошибок нет — продолжение через «только новые»."""
    client = TunnelDeadClient()
    job = _make_job(tmp_path, client, n_pages=4,
                    pause_timeout_s=0.3, health_poll_s=0.05)
    # fail_streak_stop НЕ задан — проверяем именно новый дефолт
    job.cfg["indexer"].pop("fail_streak_stop", None)
    job.run()
    assert job.status["state"] == "error", job.status
    assert client.calls < 4, "пауза остановила дельту задолго до конца"
    assert job.status["errors"] == 0, job.status


def test_config_default_fail_streak_two():
    """Дефолт конфига бэкенда: fail_streak_stop=2, requeue_attempts=3."""
    import app.config as cfgmod
    d = cfgmod.DEFAULTS["indexer"]
    assert d["fail_streak_stop"] == 2, d
    assert d["requeue_attempts"] == 3, d


def test_kaggle_vlm_config_anti_loop_keys():
    """Дефолты Kaggle-конфига (FIX-A): антицикловые рычаги включены."""
    from fsbooks_kaggle.config import DEFAULTS
    v = DEFAULTS["vlm"]
    assert v["extended_retry_per_page"] == 1, v
    assert 0.05 <= v["loop_temperature"] <= 0.5, v
    assert 600 <= v["page_deadline_s"] <= 880, v


def test_local_config_migration_fail_streak(tmp_path, monkeypatch):
    """v6.3.3 (FIX-B2, урок K-CFG-001): config.yaml, записанный v6.3.2
    с fail_streak_stop=5 (тогда это был дефолт), после обновления не
    должен молча отключать новый порог паузы 2 — миграция заменяет
    старый дефолт, пользовательские значения (не равные 5) не трогает."""
    import app.config as cfgmod

    # config.yaml «от v6.3.2»: дефолт 5 записан в файл
    old_cfg = tmp_path / "config.yaml"
    old_cfg.write_text(
        "indexer:\n  fail_streak_stop: 5\n  health_poll_s: 10\n",
        encoding="utf-8")
    monkeypatch.setattr(cfgmod, "CONFIG_PATH", old_cfg)
    cfg = cfgmod.load()
    assert cfg["indexer"]["fail_streak_stop"] == 2, cfg["indexer"]

    # пользователь СОЗНАТЕЛЬНО поставил своё значение — не трогаем
    custom_cfg = tmp_path / "config2.yaml"
    custom_cfg.write_text(
        "indexer:\n  fail_streak_stop: 4\n", encoding="utf-8")
    monkeypatch.setattr(cfgmod, "CONFIG_PATH", custom_cfg)
    cfg = cfgmod.load()
    assert cfg["indexer"]["fail_streak_stop"] == 4, cfg["indexer"]

    # новый дефолт в файле — идемпотентно
    fresh_cfg = tmp_path / "config3.yaml"
    fresh_cfg.write_text(
        "indexer:\n  fail_streak_stop: 2\n  requeue_attempts: 3\n",
        encoding="utf-8")
    monkeypatch.setattr(cfgmod, "CONFIG_PATH", fresh_cfg)
    cfg = cfgmod.load()
    assert cfg["indexer"]["fail_streak_stop"] == 2
    assert cfg["indexer"]["requeue_attempts"] == 3
