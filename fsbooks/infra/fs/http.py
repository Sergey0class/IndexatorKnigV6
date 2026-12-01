"""HTTP-обёртка (curl_cffi impersonate=chrome, fallback requests).

OPT-003 (аудит 2026-11-07): раньше каждый вызов открывал НОВОЕ
TCP+TLS-соединение (2-3 хендшейка на образ FamilySearch ≈ +200-600 мс,
600 образов ≈ +2-6 минут на книгу). Теперь — переиспользуемая Session
(keep-alive) для каждого бэкенда.

Потокобезопасность: requests.Session/urllib3 pool потокобезопасен для
параллельных request(); авторизация FamilySearch идёт явными headers
на каждый запрос (не через cookie-jar сессии), поэтому гонок на
общем состоянии нет.
"""
from __future__ import annotations

import logging
import threading
from typing import Any

log = logging.getLogger("fsbooks.infra.fs.http")

_lock = threading.Lock()
_sessions: dict[str, Any] = {}


def _http() -> tuple[str, Any]:
    try:
        from curl_cffi import requests as cr
        return "curl_cffi", cr
    except ImportError:
        import requests as cr  # type: ignore
        return "requests", cr


def _session(kind: str, cr: Any) -> Any:
    """Единая Session на бэкенд (лениво, под локом)."""
    with _lock:
        s = _sessions.get(kind)
        if s is None:
            s = cr.Session()
            _sessions[kind] = s
        return s


def _request(method: str, url: str, *, params=None, headers=None,
             allow_redirects: bool = True, timeout: int = 60,
             json_data: dict | None = None) -> Any:
    kind, cr = _http()
    kw: dict[str, Any] = {
        "params": params, "headers": headers,
        "timeout": timeout, "allow_redirects": allow_redirects,
    }
    if json_data is not None:
        kw["json"] = json_data
    if kind == "curl_cffi":
        kw["impersonate"] = "chrome"
    try:
        s = _session(kind, cr)
        r = s.request(method, url, **kw)
    except TypeError:
        # страховка: экзотический бэкенд без Session.request(**kw)
        r = cr.request(method, url, **kw)
    log.debug("%s %s -> %s", method, url.split("?")[0][:90], r.status_code)
    return r