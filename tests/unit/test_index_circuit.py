"""Рубильник связи IndexJob (Problem 2, боевой лог 2026-11-10).

Туннель trycloudflare умирал (HTTP 530) на 12-й из 60 страниц — задание
продолжало долбить мёртвый туннель до конца. Теперь N ошибок связи подряд
останавливают индексацию со state=error и подсказкой.
"""
from __future__ import annotations

import json
import threading
from pathlib import Path

import pytest

from fsbooks.application.index_book import IndexJob, _is_connection_error


class FakeClient:
    """encode_image -> ok; ocr -> по сценарию (список исключений/ответов)."""

    def __init__(self, script):
        self.script = list(script)
        self.calls = 0

    def encode_image(self, path):
        return "b64"

    def ocr(self, *a, **kw):
        self.calls += 1
        item = self.script.pop(0) if self.script else RuntimeError("x")
        if isinstance(item, Exception):
            raise item
        return item


def _make_job(tmp_path: Path, client, n_pages: int, **icfg) -> IndexJob:
    books_dir = tmp_path / "books"
    bd = books_dir / "b"
    (bd / "index").mkdir(parents=True)
    pages = [{"page_id": str(i + 1), "file": f"pages/{i+1:04d}.jpg",
              "card_ok": False} for i in range(n_pages)]
    cfg = {"indexer": {"concurrency": 1, "retries": 0,
                       "bad_json_retries": 0, **icfg},
           "ai": {"model": "a"}}
    stop = threading.Event()
    job = IndexJob(
        books_dir=books_dir,
        books=[{"id": 1, "folder": "b", "doc_type": "исповедка"}],
        client=client, cfg=cfg, mode="new", ranges="", stop_event=stop,
        pages_fn=lambda bid: pages,
        book_id_by_folder=lambda f: None,
        save_card=lambda *a, **kw: None,
    )
    return job


def _ok_resp():
    return {"ok": True, "text": '{"a": 1}', "elapsed_s": 0.1}


# ─────────────────────────── классификатор ───────────────────────────────

@pytest.mark.parametrize("text,expected", [
    ("HTTP 524: <!DOCTYPE html>...", True),
    ("HTTP 530: Cloudflare Tunnel error", True),
    ("нет связи со шлюзом 8 раз подряд", True),
    ("HTTPSConnectionPool(host='x'): Max retries exceeded", True),
    ("Read timed out. (read timeout=420)", True),
    ("модель a: бекенды не ответили", False),
    ("BadJSON: модель не выдала JSON", False),
    ("картинка не читается: whatever", False),
])
def test_is_connection_error(text, expected):
    assert _is_connection_error(text) is expected


# ─────────────────────────── рубильник ───────────────────────────────────

def test_breaker_stops_after_streak(tmp_path):
    """Все страницы падают ошибками связи → стоп задолго до конца.
    v6.3.2 (S-2): рубильник переводит индексацию в ПАУЗУ с
    health-watcher; у FakeClient нет health() → шлюз не оживает,
    пауза истекает (в тесте — быстро) → state=error, как прежде.
    v6.3.3 (FIX-B1): связные ошибки больше НЕ пишутся карточками
    ошибок сразу — страницы возвращаются в очередь (до 3 попыток);
    errors остаётся 0, а звонки идут сериями по requeue."""
    client = FakeClient([RuntimeError("HTTP 530: Cloudflare Tunnel error")]
                        * 100)
    job = _make_job(tmp_path, client, n_pages=60, fail_streak_stop=5,
                    pause_timeout_s=0.3, health_poll_s=0.05)
    job.run()
    assert job.status["state"] == "error"
    assert "туннель" in job.status["message"] or "шлюз" in job.status["message"]
    # не все 60 страниц отправлены (рубильник + in-flight)
    assert client.calls < 60
    # v6.3.3 (FIX-B1): карточек ошибок НЕТ — страницы отложены в очередь
    # (туннель мёртв, но попытки не исчерпаны — их подберёт «только новые»)
    assert job.status["errors"] == 0, job.status


def test_breaker_success_resets_streak(tmp_path):
    """Серия рвётся успехом: 4 ошибки, успех, 4 ошибки — рубильник молчит.
    v6.3.3 (FIX-B1): краткое мигание туннеля — страница падает ОДИН раз,
    волна дозапуска добирает её успешно; серия (4 → успех → 4) ни разу
    не доходит до порога 5, паузы нет, карточек ошибок нет."""
    class BlipFlaky:
        """Страницы 5 и 10 всегда ок; остальные падают ровно один раз
        (первый звонок), дальше — успех: мигание туннеля на старте."""

        def __init__(self):
            self.calls = 0
            self._failed: set[str] = set()

        def encode_image(self, path):
            return "b64"

        def ocr(self, *a, **kw):
            self.calls += 1
            pid = str(kw.get("page_id") or "")
            if pid in ("5", "10"):
                return _ok_resp()
            if pid not in self._failed:
                self._failed.add(pid)
                raise RuntimeError("HTTP 524: x")
            return _ok_resp()

    client = BlipFlaky()
    job = _make_job(tmp_path, client, n_pages=10, fail_streak_stop=5,
                    pause_timeout_s=2.0, health_poll_s=0.05)
    job.run()
    assert job.status["state"] == "done", job.status
    assert job.status["ok"] == 10, job.status
    assert job.status["errors"] == 0, job.status
    # 10 первых + 8 повторных волной — все успешны
    assert client.calls == 18, client.calls


def test_breaker_ignores_non_connection_errors(tmp_path):
    """Контентные ошибки (BadJSON, бекенды) рубильник не триггерят."""
    client = FakeClient([RuntimeError("модель a: бекенды не ответили")] * 20)
    job = _make_job(tmp_path, client, n_pages=10, fail_streak_stop=5)
    job.run()
    assert job.status["state"] == "done"      # доработала до конца
    assert job.status["errors"] == 10
    assert client.calls == 10


def test_breaker_disabled_with_zero(tmp_path):
    """fail_streak_stop=0 — рубильник выключен: дорабатываем до конца.
    v6.3.3 (FIX-B1): без паузы страницы с связными ошибками всё равно
    получают 3 попытки (requeue) — 30 звонков на 10 страниц, потом
    честные карточки ошибок."""
    client = FakeClient([RuntimeError("HTTP 530: dead")] * 40)
    job = _make_job(tmp_path, client, n_pages=10, fail_streak_stop=0)
    job.run()
    assert job.status["state"] == "done"
    assert job.status["errors"] == 10
    assert client.calls == 30, client.calls