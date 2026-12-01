"""IndexJob — индексация книг через Kaggle-шлюз. 1:1 с app/indexer.py.

Не зависит от app.Database: три коллбэка + books_dir инжектятся из фасада.
  • pages_fn(book_id) -> list[dict]    (book_pages)
  • book_id_by_folder(folder) -> int | None
  • save_card(book_id, page_id, card) (upsert_card → ingest_card)

Поведение 1:1 (characterization tests/integration/test_index_job.py).
"""
from __future__ import annotations

import json
import logging
import os
import threading
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path

from fsbooks.domain.model_json import BadJSON, extract_json
from fsbooks.domain.naming import card_filename, legacy_card_filename
from fsbooks.domain.ranges import expand_ranges
from fsbooks.infra.telemetry import get_writer as _tel_writer
from fsbooks.ports.ocr import GatewayClientProtocol

# v6.3.1 (K-TEL-006): тихая телеметрия индексации. No-op, пока
# app/main.py не вызвал telemetry.init (тесты/CLI пишут воздух).
_TEL = _tel_writer("indexer_telemetry")

log = logging.getLogger("fsbooks.application.index_book")

# Problem 2 (боевой лог 2026-11-10): туннель trycloudflare умирал (HTTP 530),
# а задание продолжало долбить все 60 страниц в мёртвый туннель — десятки
# минут бессмысленных ретраев. Классификатор ниже + рубильник в run()
# останавливают индексацию после N ошибок СВЯЗИ подряд (не контента!).
_CONNECTION_MARKERS = (
    "нет связи", "connection", "connect", "timeout", "timed out",
    "http 5", "524", "530", "502", "503", "504", "tunnel", "туннель",
)


def _is_connection_error(err_text: str) -> bool:
    t = (err_text or "").lower()
    return any(m in t for m in _CONNECTION_MARKERS)


class IndexJob(threading.Thread):
    """Индексация в фоне. status — dict для веб-интерфейса.

    v6.3.2 (S-2): смерть шлюза/туннеля БОЛЬШЕ не роняет индексацию
    в state=error с ручным перезапуском бэкенда. Вместо рубильника —
    ПАУЗА: страницы в полёте завершаются, новые ждут; health-watcher
    опрашивает /health каждые indexer.health_poll_s (10 с); шлюз ожил
    (в т.ч. после смены URL туннеля через /api/index/gateway, S-3) —
    индексация продолжается, страницы, упавшие от потери связи,
    автоматически дозапускаются новой волной. Пауза дольше
    indexer.pause_timeout_s (3600 с) — state=error, продолжение
    через «только новые» при следующем старте (как прежде).
    """

    def __init__(self, books_dir: Path, books: list[dict],
                 client: GatewayClientProtocol, cfg: dict, mode: str,
                 ranges: str, stop_event: threading.Event,
                 *, pages_fn: Callable[[int], list[dict]],
                 book_id_by_folder: Callable[[str], int | None],
                 save_card: Callable[[int, str, dict], None],
                 ai_mode: str = "", on_finish: Callable[[], None] | None = None):
        super().__init__(daemon=True)
        self.books_dir = Path(books_dir)
        self.books = books
        self.client = client
        self.cfg = cfg
        self.mode = mode
        self.ranges = ranges or ""
        self.stop = stop_event
        self.ai_mode = (ai_mode or cfg.get("ai", {}).get("mode", "")
                        or "htr+vlm").strip()
        self.on_finish = on_finish
        self._pages_fn = pages_fn
        self._book_id_by_folder = book_id_by_folder
        self._save_card_external = save_card
        self.status: dict = {"state": "running", "total": 0, "done": 0,
                             "ok": 0, "errors": 0, "current": "", "message": "",
                             "log": []}
        self._lock = threading.Lock()
        # v6.3.2 (S-2): пауза/восстановление
        self._pause_evt = threading.Event()      # set = туннель умер, ждём
        self._gateway_wakeup = threading.Event()  # смена URL — проверить сейчас
        self._watcher_lock = threading.Lock()
        self._watcher_running = False
        self._paused_since = 0.0
        self._pause_timed_out = False
        self._requeue: list[dict] = []
        self._requeue_lock = threading.Lock()
        self._n_requeued = 0

    # ── v6.3.2 (S-2/S-3): пауза, health-watcher, смена URL ──

    def update_gateway_url(self, url: str) -> None:
        """S-3: живая смена URL туннеля (перезапуск ядра Kaggle даёт
        новое имя trycloudflare). Бэкенд и индексация не останавливаются;
        health-watcher просыпается и проверяет новый адрес сразу."""
        url = (url or "").strip().rstrip("/")
        if not url:
            return
        if hasattr(self.client, "base_url"):
            self.client.base_url = url
        self._say(f"URL шлюза обновлён на лету: {url}")
        self._gateway_wakeup.set()

    def _pause(self, msg: str) -> None:
        """S-2: перейти в паузу и запустить health-watcher (один раз)."""
        self._pause_evt.set()
        self._paused_since = time.time()
        self._set(state="paused", message=msg)
        self._say("ПАУЗА: " + msg)
        _TEL.log("pause", msg=msg[:300])
        with self._watcher_lock:
            if self._watcher_running:
                return
            self._watcher_running = True
        threading.Thread(target=self._health_watch, daemon=True,
                         name="fsbooks-index-health").start()

    def _health_watch(self) -> None:
        """S-2: ждём, пока шлюз оживёт; каждые health_poll_s — /health.
        Шлюз жив → resume (пауза снята, волна дозапуска подберёт
        упавшие страницы). Дольше pause_timeout_s → стоп навсегда."""
        try:
            icfg = self.cfg.get("indexer", {})
            # нижние пороги: частота опроса — не быстрее 50 мс, пауза —
            # не короче 1 с (защита от вырожденного конфига; дефолты
            # продакшена: 10 с / 3600 с)
            poll_s = max(0.05, float(icfg.get("health_poll_s", 10)))
            timeout_s = max(1.0, float(icfg.get("pause_timeout_s", 3600)))
            while (self._pause_evt.is_set() and not self.stop.is_set()
                   and not self._pause_timed_out):
                if time.time() - self._paused_since >= timeout_s:
                    self._pause_timed_out = True
                    self._say("ПАУЗА истекла — останавливаю индексацию "
                              "(продолжишь «только новые» после старта)")
                    _TEL.log("pause_expired",
                             waited_s=round(time.time() - self._paused_since, 1))
                    self.stop.set()
                    return
                self._gateway_wakeup.wait(poll_s)
                self._gateway_wakeup.clear()
                if not (self._pause_evt.is_set()
                        and not self.stop.is_set()):
                    return
                h = self.client.health() if hasattr(self.client, "health") \
                    else {"ok": False}
                _TEL.log("health_watch", ok=bool(h.get("ok")),
                         msg=str(h.get("msg", ""))[:150])
                if h.get("ok"):
                    self._pause_evt.clear()
                    waited = round(time.time() - self._paused_since, 1)
                    self._set(state="running",
                              message=f"шлюз восстановился ({waited:.0f} с) — "
                                      "продолжаю индексацию")
                    self._say(f"RESUME: шлюз жив (пауза {waited:.0f} с) — "
                              "продолжаю")
                    _TEL.log("resume", waited_s=waited,
                             requeued=self._n_requeued)
                    return
        finally:
            with self._watcher_lock:
                self._watcher_running = False

    def _set(self, **kw) -> None:
        with self._lock:
            self.status.update(kw)

    def _say(self, msg: str) -> None:
        log.info("[index] %s", msg)
        with self._lock:
            self.status["log"] = (self.status["log"] + [msg])[-40:]

    def _prompt_for(self, doc_type: str) -> str:
        pr = self.cfg.get("prompts", {})
        base = pr.get("base", "")
        hints = pr.get("hints", {}) or {}
        hint = hints.get(doc_type, "") or hints.get("default", "") or ""
        return (base + "\n\n" + hint).strip()

    def _profile_for(self, doc_type: str) -> dict:
        prof = self.cfg.get("profiles", {}) or {}
        p = prof.get(doc_type) or prof.get("default") or {}
        out = {}
        if p.get("unit"):
            out["unit"] = str(p["unit"])
        if p.get("fields"):
            out["fields"] = list(p["fields"])
        if p.get("instruction"):
            out["instruction"] = str(p["instruction"])
        return out

    def run(self) -> None:  # noqa: C901
        # FIX-3 (аудит 2026-11-07): раньше исключение вне one() (сбор задач,
        # f.result(), _save_card внутри except) убивало поток со статусом
        # state="running" навсегда и без on_finish. Теперь — state="error".
        try:
            self._run_inner()
        except Exception as e:
            log.exception("[index] run() упал")
            self._set(state="error",
                      message=f"фатальная ошибка: {str(e)[:200]}")
            self._notify_finish()

    def _run_inner(self) -> None:  # noqa: C901
        icfg = self.cfg.get("indexer", {})
        concurrency = max(1, int(icfg.get("concurrency", 2)))
        retries = int(icfg.get("retries", 2))
        bad_json_retries = int(icfg.get("bad_json_retries", 1))
        fail_streak_stop = max(0, int(icfg.get("fail_streak_stop", 2)))
        # v6.3.3 (FIX-B1): попытки страницы, упавшей от потери связи,
        # до записи честной карточки ошибки
        requeue_attempts = max(1, int(icfg.get("requeue_attempts", 3)))
        t_session = time.time()

        tasks: list[dict] = []
        for b in self.books:
            pages = self._pages_fn(b["id"])
            if self.mode == "range":
                ids = set(expand_ranges(self.ranges, pages))
                chosen = [p for p in pages if p["page_id"] in ids]
                if not ids:
                    self._say(f"«{b['folder']}»: диапазон «{self.ranges}» "
                              f"ничего не дал (страниц: {len(pages)})")
            elif self.mode == "force":
                chosen = pages
            else:  # new
                chosen = [p for p in pages if not p.get("card_ok")]
            for p in chosen:
                tasks.append({"book": b, "page": p})
        self._set(total=len(tasks))
        # v6.3.1 (K-TEL-006): сессия — режим/масштаб/шлюз (host без схемы,
        # URL целиком не пишем — в нём нет секретов, но и смысла мало)
        try:
            from urllib.parse import urlparse
            _gw_host = urlparse(str(getattr(self.client, "base_url", "")
                                    or "")).netloc
        except Exception:                                # noqa: BLE001
            _gw_host = ""
        _TEL.log("session", mode=str(self.mode), ai_mode=str(self.ai_mode),
                 concurrency=concurrency, retries=retries,
                 books=[str(b.get("folder", "")) for b in self.books],
                 n_tasks=len(tasks), gateway_host=_gw_host)
        if not tasks:
            self._set(state="done", message="нет страниц для индексации")
            self._say("нет страниц для индексации")
            self._notify_finish()
            return

        prompts = {b["id"]: self._prompt_for(b.get("doc_type") or "default")
                   for b in self.books}
        profiles = {b["id"]: self._profile_for(b.get("doc_type") or "default")
                    for b in self.books}
        # v6.2.5 (K-GPU-002): «модель both» понимали как «обе GPU» —
        # это НЕ так: both = ОБЕ МОДЕЛИ (HTR + VLM). GPU раскладывает
        # Kaggle-шлюз (VLM → GPU 0, HTR → GPU 1), см. /health шлюза.
        self._say(f"заданий: {len(tasks)} (режим {self.mode}, "
                  f"движки {self.cfg.get('ai', {}).get('model', 'a')} "
                  f"= HTR+VLM, конвейер {self.ai_mode}; "
                  f"GPU: VLM→0, HTR→1 (Kaggle-шлюз)")

        # ── рубильник связи (Problem 2) ──
        brk = {"streak": 0, "tripped": False, "msg": ""}
        brk_lock = threading.Lock()

        def _note_result(ok: bool, err_text: str = "") -> None:
            """Успех сбрасывает серию; ошибка связи наращивает. v6.3.2
            (S-2): порог — ПАУЗА с health-watcher (прежде — мгновенный
            error с ручным перезапуском бэкенда: ядро Kaggle умирало,
            туннель менял имя, прогон 2026-11-17 терял 8,9 и 26,9 мин)."""
            with brk_lock:
                if brk["tripped"]:
                    return
                if ok:
                    brk["streak"] = 0
                    return
                if not _is_connection_error(err_text):
                    return
                brk["streak"] += 1
                if 0 < fail_streak_stop <= brk["streak"]:
                    brk["tripped"] = True
                    brk["msg"] = (
                        f"шлюз/туннель недоступен: {brk['streak']} ошибок связи "
                        "подряд (524/530/нет связи). ПАУЗА: жду, пока "
                        "перезапустится ноутбук Kaggle. Затем открой его "
                        "ячейку туннеля, скопируй НОВЫЙ адрес и вставь "
                        "в поле «URL шлюза» ниже — индексация продолжится "
                        "сама. Пауза до "
                        f"{int(float(self.cfg.get('indexer', {}).get('pause_timeout_s', 3600)) // 60)} мин."
                    )
            if brk["tripped"]:
                _TEL.log("breaker", streak=int(brk["streak"]),
                         msg=brk["msg"][:300])
                self._pause(brk["msg"])

        def one(task: dict) -> None:
            if self.stop.is_set():
                return
            # v6.3.2 (S-2): пауза (туннель умер) — задача ждёт
            # восстановления шлюза, а не падает. Пропуск по стопу —
            # задача останется невыполненной (mode=new подберёт).
            while (self._pause_evt.is_set() and not self.stop.is_set()
                   and not self._pause_timed_out):
                self._gateway_wakeup.wait(2)
                self._gateway_wakeup.clear()
            if self.stop.is_set() or self._pause_timed_out:
                return
            b, p = task["book"], task["page"]
            pid = p["page_id"]
            self._set(current=f"{b['folder']} · {pid}")
            img_path = self.books_dir / b["folder"] / p["file"]
            card_path = (self.books_dir / b["folder"] / "index"
                         / card_filename(pid))
            card_path.parent.mkdir(parents=True, exist_ok=True)
            t0 = time.time()
            try:
                b64 = self.client.encode_image(img_path)
            except Exception as e:
                self._save_card(card_path, b, pid, ok=False,
                                error=f"картинка не читается: {e}")
                self._bump(ok=False, err=True)
                _note_result(False, f"картинка не читается: {e}")
                _TEL.log("page", book=b["folder"], page_id=pid, ok=False,
                         dur_s=round(time.time() - t0, 1),
                         error=f"картинка не читается: {str(e)[:150]}")
                return
            prompt = prompts[b["id"]]
            text = ""
            try:
                last_exc: Exception | None = None
                resp = None
                for attempt in range(retries + 1):
                    try:
                        resp = self.client.ocr(
                            b64, prompt,
                            doc_type=b.get("doc_type") or "",
                            mode=self.ai_mode,
                            profile=profiles[b["id"]],
                            page_id=pid, book=b["folder"])
                        break
                    except Exception as e:
                        last_exc = e
                        if attempt < retries:
                            time.sleep(3 * (attempt + 1))
                else:
                    raise last_exc or RuntimeError("шлюз не ответил")

                if resp.get("card"):
                    card = dict(resp["card"])
                    card.setdefault("page_id", pid)
                    card.setdefault("book", b["folder"])
                    card.setdefault("ts", datetime.now().isoformat(
                        timespec="seconds"))
                    card.setdefault("model", "hybrid-2.1")
                    card.setdefault("duration_s", resp.get("elapsed_s") or 0.0)
                    self._save_card(card_path, b, pid, ok=True,
                                    data=card.get("data") or {},
                                    dur=card.get("duration_s") or 0.0,
                                    schema_version=str(
                                        card.get("schema_version") or "2.1"),
                                    card_extra=card)
                    self._bump(ok=True)
                    _note_result(True)
                    self._say(f"{b['folder']} · {pid}: ok "
                              f"({time.time() - t0:.0f} с, карточка v2.1)")
                    _TEL.log("page", book=b["folder"], page_id=pid, ok=True,
                             dur_s=round(time.time() - t0, 1),
                             dur_vlm_s=round(float(
                                 card.get("duration_s") or 0.0), 1))
                    return

                text = resp.get("text", "")
                data = None
                for attempt in range(bad_json_retries + 1):
                    try:
                        data = extract_json(text)
                        break
                    except BadJSON as e:
                        if attempt < bad_json_retries:
                            self._say(f"{pid}: не-JSON ({e}), "
                                      f"повтор с напоминанием")
                            # FIX-4 (аудит 2026-11-07): ретрай раньше терял
                            # doc_type/mode/profile/page_id/book — уходил на
                            # шлюз с другими параметрами (другой ключ кэша,
                            # другой конвейер). Теперь — те же аргументы.
                            resp = self.client.ocr(
                                b64, prompt + "\n\nВНИМАНИЕ: верни ТОЛЬКО "
                                "один валидный JSON-объект, без текста вокруг.",
                                doc_type=b.get("doc_type") or "",
                                mode=self.ai_mode,
                                profile=profiles[b["id"]],
                                page_id=pid, book=b["folder"])
                            text = resp.get("text", "")
                if data is None:
                    raise BadJSON("модель не выдала JSON")
                self._save_card(card_path, b, pid, ok=True, data=data,
                                dur=round(time.time() - t0, 1), raw=text)
                self._bump(ok=True)
                _note_result(True)
                self._say(f"{b['folder']} · {pid}: ok "
                          f"({time.time() - t0:.0f} с)")
                _TEL.log("page", book=b["folder"], page_id=pid, ok=True,
                         dur_s=round(time.time() - t0, 1))
            except Exception as e:
                # v6.3.2 (S-2): страница упала от потери связи во время
                # паузы/деградации — НЕ пишем ok=False и НЕ считаем
                # ошибкой: вернём в очередь, волна после resume подберёт.
                # v6.3.3 (FIX-B1): то же и БЕЗ паузы — до requeue_attempts
                # попыток (инцидент 2026-11-20: 8-L/8-R записались
                # ошибками при короткой смерти ядра Kaggle, хотя пауза
                # ещё не успела включиться). Карточка ошибки пишется
                # только когда попытки исчерпаны — «только новые» при
                # следующем старте уже не обязательны.
                if _is_connection_error(str(e)):
                    attempt = int(task.get("attempt") or 0)
                    if (self._pause_evt.is_set()
                            or self._pause_timed_out
                            or attempt + 1 < requeue_attempts):
                        with self._requeue_lock:
                            self._requeue.append({**task,
                                                  "attempt": attempt + 1})
                            self._n_requeued += 1
                        self._say(f"{b['folder']} · {pid}: отложено "
                                  f"(связь, попытка {attempt + 1}/"
                                  f"{requeue_attempts}): {str(e)[:100]}")
                        _TEL.log("page_requeued", book=b["folder"],
                                 page_id=pid, attempt=attempt + 1,
                                 err=str(e)[:150])
                        # счётчик серии растёт и здесь: 2 подряд связных
                        # сбоя — ПАУЗА (FIX-B2), даже если страница
                        # вернётся в очередь
                        _note_result(False, str(e))
                        return
                self._save_card(card_path, b, pid, ok=False,
                                error=str(e)[:300],
                                dur=round(time.time() - t0, 1), raw=text)
                self._bump(ok=False, err=True)
                _note_result(False, str(e))
                self._say(f"{b['folder']} · {pid}: ОШИБКА {str(e)[:120]}")
                _TEL.log("page", book=b["folder"], page_id=pid, ok=False,
                         dur_s=round(time.time() - t0, 1),
                         error=str(e)[:200])

        # v6.3.2 (S-2): волны — после resume дозапускаем страницы,
        # упавшие от потери связи (обычный цикл одну задачу делает раз)
        wave = 1
        queue = list(tasks)
        while queue:
            with ThreadPoolExecutor(max_workers=concurrency) as pool:
                futures = [pool.submit(one, t) for t in queue]
                for f in futures:
                    f.result()
            if self.stop.is_set():
                break
            with self._requeue_lock:
                nxt = self._requeue
                self._requeue = []
            if not nxt:
                break
            wave += 1
            self._say(f"волна {wave}: дозапуск {len(nxt)} страниц, "
                      "упавших при деградации туннеля")
            _TEL.log("wave", n=len(nxt), wave=wave)
            # повторно считать total не нужно — карточки ещё не писались
            queue = nxt

        with brk_lock:
            tripped, trip_msg = brk["tripped"], brk["msg"]
        # v6.3.1 (K-TEL-006): итог сессии — один event на финиш потока
        # v6.3.2 (S-2): пауза, разрешившаяся resume, — это НЕ ошибка.
        # «error» только когда пауза ИСТЕКЛА (шлюз так и не ожил);
        # ручной «Стоп» во время паузы — это «stopped».
        if self._pause_timed_out:
            final_state = "error"
        elif self.stop.is_set():
            final_state = "stopped"
        else:
            final_state = "done"
        _TEL.log("finish", state=final_state,
                 ok=int(self.status["ok"]),
                 errors=int(self.status["errors"]),
                 requeued_done=int(self._n_requeued),
                 wall_s=round(time.time() - t_session, 1))
        if final_state == "error":
            # пауза истекла и шлюз не ожил: дальше жечь ретраи
            # бессмысленно. mode=new при перезапуске подхватит недостающее.
            self._set(state="error", message=trip_msg or "шлюз не восстановился")
        elif final_state == "stopped":
            self._set(state="stopped",
                      message=(("пауза прервана вручную: " if tripped else "")
                               + f"{self.status['ok']} ok, "
                               + f"{self.status['errors']} ошибок. После "
                               "восстановления шлюза продолжи «только новые»"
                               if tripped else
                               f"остановлено: {self.status['ok']} ok, "
                               f"{self.status['errors']} ошибок"))
        else:
            self._set(state="done",
                      message=f"готово: {self.status['ok']} ok, "
                              f"{self.status['errors']} ошибок"
                              + (f", дозапущено после паузы: {self._n_requeued}"
                                 if self._n_requeued else ""))
        self._say("индексация завершена")
        self._notify_finish()

    def _notify_finish(self) -> None:
        if self.on_finish is None:
            return
        if getattr(self, "_finish_notified", False):
            # FIX-3: защита от двойного вызова (нормальное завершение +
            # позднее исключение в _say/logging).
            return
        self._finish_notified = True
        try:
            self.on_finish()
        except Exception:
            log.exception("on_finish callback упал")

    def _bump(self, ok: bool, err: bool = False) -> None:
        with self._lock:
            self.status["done"] += 1
            if ok:
                self.status["ok"] += 1
            if err:
                self.status["errors"] += 1

    def _save_card(self, path: Path, book: dict, page_id: str, ok: bool,
                   data: dict | None = None, error: str = "",
                   dur: float = 0.0, raw: str = "",
                   schema_version: str = "1",
                   card_extra: dict | None = None) -> None:
        card = {"page_id": page_id, "book": book["folder"],
                "ok": ok, "error": error,
                "ts": datetime.now().isoformat(timespec="seconds"),
                "model": self.cfg.get("ai", {}).get("model", "a"),
                "duration_s": dur,
                "schema_version": schema_version,
                "data": data or {}}
        if card_extra:
            for k in ("meta", "review"):
                if k in (card_extra or {}) and k not in card:
                    card[k] = card_extra[k]
            card["model"] = card_extra.get("model") or card["model"]
            card["duration_s"] = card_extra.get("duration_s") or dur
        if raw:
            card["raw"] = raw[:100000]
        tmp = path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(card, ensure_ascii=False, indent=1),
                       encoding="utf-8")
        os.replace(tmp, path)
        legacy = legacy_card_filename(path.stem)
        if legacy:
            try:
                (path.parent / legacy).unlink(missing_ok=True)
            except Exception:
                pass
        book_id = self._book_id_by_folder(book["folder"])
        if book_id:
            self._save_card_external(book_id, page_id, card)