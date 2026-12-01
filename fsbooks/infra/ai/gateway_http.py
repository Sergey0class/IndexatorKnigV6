"""GatewayClient — клиент Kaggle-шлюза. 1:1 с app/indexer.py::GatewayClient
+ v5.0 (Problem 2): асинхронный режим для длинных запросов.

Синхронный POST /ocr висит 30–260 с на страницу — прокси Cloudflare рвёт
такие запросы (HTTP 524, боевой лог 2026-11-10). Теперь клиент сначала
пробует POST /ocr/async (мгновенный ответ job_id) и опрашивает результат
КОРОТКИМИ запросами GET /ocr/result/{id} — резать нечего. Старый шлюз
(без /ocr/async, 404) автоматически переводит клиента на прежний
синхронный путь — обновлять шлюз и бекенд можно в любом порядке.

requests — без curl_cffi (шлюз за cloudflared, браузерный fingerprint
не нужен).
"""
from __future__ import annotations

import base64
import io
import time
from pathlib import Path

import requests
from PIL import Image

from fsbooks.infra.telemetry import get_writer as _tel_writer

# v6.3.1 (K-TEL-007): тихая телеметрия HTTP-клиента шлюза — коды
# ответов, флаги async/sync, серии неудачных опросов. No-op без init.
_TEL = _tel_writer("client_telemetry")


# v6.3.2 (S-1): коды, которые cloudflared/Cloudflare отдаёт при деградации
# туннеля. Полный прогон 2026-11-17: ядро Kaggle умирало → cloudflared
# поднимался медленно → poll-запросы получали 530/502 СЕРИЯМИ, но
# мгновенный RuntimeError на каждый 5xx ронял страницу, хотя соседние
# опросы через секунды проходили. Теперь это транзиентные ошибки —
# терпим с общим счётчиком fails (poll_fail_tolerance), как и сетевые
# исключения. 404 (задание исчезло) и 401 (ключ) — прежние, жёсткие.
_TRANSIENT_POLL = frozenset({500, 502, 503, 504, 520, 521, 522, 523,
                             524, 525, 526, 527, 529, 530, 598, 599})


class GatewayClient:
    def __init__(self, base_url: str, api_key: str = "", cfg: dict | None = None):
        self.base_url = (base_url or "").rstrip("/")
        self.api_key = (api_key or "").strip()
        self.cfg = cfg or {}
        # OPT-003 (аудит 2026-11-07): keep-alive через cloudflared-туннель;
        # раньше каждый /ocr открывал новое TLS-соединение (~100-300 мс).
        self._sess = requests.Session()
        # Problem 2: None = ещё не знаем; True/False — закэшированный ответ
        # шлюза на POST /ocr/async (404 => False, старый шлюз).
        self._async_supported: bool | None = None

    def _headers(self) -> dict:
        h = {"Content-Type": "application/json"}
        if self.api_key:
            h["X-API-Key"] = self.api_key
        return h

    def health(self) -> dict:
        if not self.base_url:
            return {"ok": False, "msg": "URL шлюза не задан"}
        path = self.cfg.get("ai", {}).get("health_path", "/health")
        try:
            r = self._sess.get(self.base_url + path, timeout=10)
            if r.status_code == 200:
                js = (r.json() if "json" in r.headers.get("content-type", "")
                      else {})
                backends = js.get("backends", {})
                alive = [k for k, v in backends.items() if v]
                msg = f"шлюз жив; бекенды: {', '.join(alive) or '?'}"
                if isinstance(js.get("timeout_s"), int):
                    msg += (f"; лимит страницы {js['timeout_s']} с "
                            f"(indexer.timeout_sec должен быть ≥ этого)")
                _TEL.log("health_probe", ok=True,
                         version=str(js.get("version") or ""),
                         msg=msg[:150])
                return {"ok": True, "msg": msg, "version": js.get("version"),
                        "features": js.get("features") or []}
            _TEL.log("health_probe", ok=False,
                     msg=f"HTTP {r.status_code} на {path}")
            return {"ok": False, "msg": f"HTTP {r.status_code} на {path}"}
        except Exception as e:
            _TEL.log("health_probe", ok=False,
                     msg=f"нет связи: {str(e)[:120]}")
            return {"ok": False, "msg": f"нет связи: {str(e)[:150]}"}

    def encode_image(self, image_path: Path) -> str:
        icfg = self.cfg.get("indexer", {})
        max_side = int(icfg.get("max_image_side", 1800))
        quality = int(icfg.get("jpeg_quality", 88))
        img = Image.open(image_path)
        img.load()
        img = img.convert("RGB")
        w, h = img.size
        if max(w, h) > max_side:
            k = max_side / max(w, h)
            img = img.resize((max(1, int(w * k)), max(1, int(h * k))),
                              Image.LANCZOS)
        buf = io.BytesIO()
        img.save(buf, "JPEG", quality=quality)
        return base64.b64encode(buf.getvalue()).decode()

    # ─────────────────────────── Problem 2: async ───────────────────────────

    def _ocr_async(self, body: dict, timeout_sec: int) -> dict | None:
        """Асинхронный путь: submit → короткие опросы результата.

        None = шлюз не умеет /ocr/async (404 / не тот контракт) → вызывающий
        падает в синхронный путь; решение кэшируется в _async_supported.
        RuntimeError — задание провалилось.
        """
        icfg = self.cfg.get("indexer", {})
        poll_interval = float(icfg.get("poll_interval", 3))
        fail_tolerance = max(1, int(icfg.get("poll_fail_tolerance", 8)))
        deadline = time.time() + timeout_sec
        t_submit = time.time()
        r = self._sess.post(self.base_url + "/ocr/async", json=body,
                            headers=self._headers(), timeout=30)
        if r.status_code == 404:
            # старый шлюз (4.0.x): пути нет — навсегда уходим в sync
            self._async_supported = False
            _TEL.log("fallback_sync", page_id=str(body.get("page_id") or ""),
                     reason="404 на /ocr/async (старый шлюз)")
            return None
        if r.status_code == 401:
            _TEL.log("http_error", page_id=str(body.get("page_id") or ""),
                     where="async", status=401, body=r.text[:150])
            raise RuntimeError(
                "401 — неверный API-ключ шлюза (secrets.yaml → gateway.api_key)")
        if r.status_code in _TRANSIENT_POLL:
            # v6.3.2 (S-1): 5xx на submit — туннель «мигнул». Один
            # короткий повтор здесь; если и он не прошёл — исключение
            # наверх (indexer сам ретраит с паузой 3/6 с).
            time.sleep(2)
            r = self._sess.post(self.base_url + "/ocr/async", json=body,
                                headers=self._headers(), timeout=30)
            if r.status_code in _TRANSIENT_POLL:
                _TEL.log("http_transient",
                         page_id=str(body.get("page_id") or ""),
                         where="async-submit", status=r.status_code,
                         body=r.text[:150])
                raise RuntimeError(
                    f"HTTP {r.status_code} на /ocr/async (туннель мигнул): "
                    f"{r.text[:150]}")
        if r.status_code != 200:
            _TEL.log("http_error", page_id=str(body.get("page_id") or ""),
                     where="async", status=r.status_code, body=r.text[:150])
            raise RuntimeError(f"HTTP {r.status_code} на /ocr/async: "
                               f"{r.text[:200]}")
        try:
            js = r.json()
        except ValueError:
            # не JSON (прокси подсунул страницу) — считаем, что async нет
            self._async_supported = False
            _TEL.log("fallback_sync",
                     page_id=str(body.get("page_id") or ""),
                     reason="не-JSON ответ на /ocr/async (прокси?)")
            return None
        if not isinstance(js, dict) or ("job_id" not in js
                                        and "status" not in js):
            # ответ не асинхронного контракта (напр., sync /ocr) — в sync
            self._async_supported = False
            _TEL.log("fallback_sync",
                     page_id=str(body.get("page_id") or ""),
                     reason="ответ не async-контракта")
            return None
        if not js.get("ok"):
            raise RuntimeError(f"шлюз не принял задание: "
                               f"{str(js.get('error', ''))[:200]}")
        if js.get("status") == "done":       # кэш-хит — карточка сразу
            _TEL.log("submit", page_id=str(body.get("page_id") or ""),
                     book=str(body.get("book") or ""), mode="cache")
            _TEL.log("done", page_id=str(body.get("page_id") or ""),
                     elapsed_s=round(time.time() - t_submit, 2), mode="cache")
            return self._parse_result(js)
        job_id = js.get("job_id")
        _TEL.log("submit", page_id=str(body.get("page_id") or ""),
                 book=str(body.get("book") or ""), mode="async",
                 job_id=str(job_id or ""))
        fails = 0
        while True:
            if time.time() >= deadline:
                raise RuntimeError(
                    f"шлюз не уложился в {timeout_sec} с (задание {job_id}) "
                    "— проверь /health на шлюзе")
            time.sleep(min(poll_interval, max(0.05, deadline - time.time())))
            try:
                rr = self._sess.get(f"{self.base_url}/ocr/result/{job_id}",
                                    headers=self._headers(), timeout=15)
                if rr.status_code == 404:
                    _TEL.log("http_error",
                             page_id=str(body.get("page_id") or ""),
                             where="poll", status=404,
                             body=f"задание {job_id} исчезло")
                    raise RuntimeError(
                        f"задание {job_id} исчезло на шлюзе (перезапуск "
                        "сервиса?) — повтори индексацию, кэш ускорит")
                if rr.status_code in _TRANSIENT_POLL:
                    # v6.3.2 (S-1): 502/524/530 на poll — туннель мигнул,
                    # а НЕ задание умерло: считаем транзиентной неудачей
                    # (та же серия fails, что у сетевых исключений).
                    # Прогон 2026-11-17: 12 страниц упало именно так —
                    # ядро Kaggle перезапускалось, туннель поднимался
                    # дольше, чем один опрос.
                    fails += 1
                    _TEL.log("http_transient",
                             page_id=str(body.get("page_id") or ""),
                             where="poll", status=rr.status_code,
                             fails=fails, body=rr.text[:120])
                    if fails >= fail_tolerance:
                        raise RuntimeError(
                            f"шлюз отвечает {rr.status_code} {fails} раз "
                            f"подряд (задание {job_id}): туннель деградировал"
                            " — дождись восстановления или вставь новый URL")
                    continue
                if rr.status_code != 200:
                    _TEL.log("http_error",
                             page_id=str(body.get("page_id") or ""),
                             where="poll", status=rr.status_code,
                             body=rr.text[:150])
                    raise RuntimeError(f"HTTP {rr.status_code}: "
                                       f"{rr.text[:200]}")
                res = rr.json()
            except RuntimeError:
                raise
            except Exception as e:
                # туннель мигнул: терпим несколько подряд, потом сдаёмся —
                # рубильник IndexJob остановит всю индексацию с внятной
                # подсказкой
                fails += 1
                _TEL.log("poll_fail", page_id=str(body.get("page_id") or ""),
                         job_id=str(job_id or ""), fails=fails,
                         err=str(e)[:150])
                if fails >= fail_tolerance:
                    raise RuntimeError(
                        f"нет связи со шлюзом {fails} раз подряд "
                        f"(задание {job_id}): {str(e)[:150]} — похоже, "
                        "туннель умер; перезапусти ноутбук и вставь новый URL")
                continue
            fails = 0
            status = res.get("status")
            if status == "done":
                _TEL.log("done", page_id=str(body.get("page_id") or ""),
                         elapsed_s=round(time.time() - t_submit, 1),
                         mode="async")
                return self._parse_result(res)
            if status == "error":
                raise RuntimeError(
                    f"шлюз: {str(res.get('error', 'ошибка обработки'))[:250]}")
            # queued / running — крутимся дальше

    def _parse_result(self, js: dict) -> dict:
        """Ответ шлюза (sync /ocr, async done) → единый формат клиента."""
        card = js.get("card")
        if isinstance(card, dict) and card.get("ok"):
            return {"ok": True, "card": card,
                    "elapsed_s": card.get("duration_s")}
        model = str(self.cfg.get("ai", {}).get("model", "a"))
        key = model if model in ("a", "b") else "a"
        part = js.get(key) or {}
        if not part.get("ok"):
            raise RuntimeError(f"модель {key}: {part.get('error')}")
        return {"ok": True, "text": part.get("text", ""),
                "elapsed_s": part.get("elapsed_s")}

    # ─────────────────────────────── основной путь ─────────────────────────

    def ocr(self, image_b64: str, prompt: str, doc_type: str = "",
            mode: str = "", profile: dict | None = None,
            page_id: str = "", book: str = "") -> dict:
        acfg = self.cfg.get("ai", {})
        body = {
            "image_b64": image_b64,
            "prompt": prompt,
            "model": acfg.get("model", "a"),
            "max_tokens": int(acfg.get("max_tokens", 6144)),
            "temperature": float(acfg.get("temperature", 0.0)),
            "seed": acfg.get("seed", 1234),
            "doc_type": doc_type or "",
            "mode": mode or "",
            "page_id": page_id or "",
            "book": book or "",
            "profile": profile or {},
        }
        timeout_sec = int(self.cfg.get("indexer", {}).get("timeout_sec", 420))
        if (self._async_supported is not False
                and self.cfg.get("indexer", {}).get("use_async", True)):
            res = self._ocr_async(body, timeout_sec)
            if res is not None:
                return res
            # None: старый шлюз — _ocr_async уже переключила флаг в False
        t_sync = time.time()
        _TEL.log("submit", page_id=page_id or "", book=book or "",
                 mode="sync")
        r = self._sess.post(
            self.base_url + acfg.get("api_path", "/ocr"), json=body,
            headers=self._headers(),
            timeout=timeout_sec)
        if r.status_code == 401:
            _TEL.log("http_error", page_id=page_id or "", where="sync",
                     status=401, body=r.text[:150])
            raise RuntimeError(
                "401 — неверный API-ключ шлюза (secrets.yaml → gateway.api_key)")
        if r.status_code == 413:
            _TEL.log("http_error", page_id=page_id or "", where="sync",
                     status=413, body=r.text[:150])
            raise RuntimeError(
                "413 — картинка слишком большая, уменьши indexer.max_image_side")
        if r.status_code != 200:
            _TEL.log("http_error", page_id=page_id or "", where="sync",
                     status=r.status_code, body=r.text[:150])
            raise RuntimeError(f"HTTP {r.status_code}: {r.text[:200]}")
        js = r.json()
        if not js.get("ok"):
            errs = {k: v.get("error") for k, v in js.items()
                    if isinstance(v, dict)}
            _TEL.log("http_error", page_id=page_id or "", where="sync",
                     status=200, body=f"бекенды не ответили: {errs}"[:150])
            raise RuntimeError(f"бекенды не ответили: {errs}")
        _TEL.log("done", page_id=page_id or "",
                 elapsed_s=round(time.time() - t_sync, 1), mode="sync")
        return self._parse_result(js)