# -*- coding: utf-8 -*-
"""OAuth PKCE для beta FamilySearch. 1:1 с app/fs.py::gen_pkce/exchange_code."""
from __future__ import annotations

import base64
import hashlib
import secrets
import urllib.parse
from typing import Any

from .http import _http

IDENT_BASE = "https://identbeta.familysearch.org"
CLIENT_ID = "b008HHXNSAK8C1VCGDQ8"
REDIRECT_URI = "http://127.0.0.1:53682/callback"
SCOPE = "openid offline_access"
BETA_USER_URL = "https://beta.familysearch.org/platform/users/current"


def gen_pkce() -> dict:
    verifier = base64.urlsafe_b64encode(
        secrets.token_bytes(64)).rstrip(b"=").decode()
    state = secrets.token_urlsafe(24)
    challenge = base64.urlsafe_b64encode(
        hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    q = urllib.parse.urlencode({
        "response_type": "code", "client_id": CLIENT_ID,
        "redirect_uri": REDIRECT_URI, "scope": SCOPE, "state": state,
        "code_challenge": challenge, "code_challenge_method": "S256",
    })
    return {"verifier": verifier, "state": state,
            "url": IDENT_BASE + "/cis-web/oauth2/v3/authorization?" + q}


def exchange_code(callback_url: str, verifier: str) -> dict:
    qs = urllib.parse.parse_qs(
        urllib.parse.urlparse(callback_url.strip()).query)
    if "code" not in qs:
        return {"ok": False, "error": f"в URL нет code (error: {qs.get('error')})"}
    kind, cr = _http()
    data = {"grant_type": "authorization_code", "code": qs["code"][0],
            "redirect_uri": REDIRECT_URI, "client_id": CLIENT_ID,
            "code_verifier": verifier}
    kw: dict[str, Any] = {
        "data": data, "timeout": 40,
        "headers": {"Accept": "application/json"},
    }
    if kind == "curl_cffi":
        kw["impersonate"] = "chrome"
    r = cr.post(IDENT_BASE + "/cis-web/oauth2/v3/token", **kw)
    try:
        tok = r.json()
    except Exception:
        return {"ok": False,
                "error": f"не JSON (HTTP {r.status_code}): {r.text[:200]}"}
    if "access_token" not in tok:
        return {"ok": False, "error": f"токен не выдан: {str(tok)[:300]}"}
    return {"ok": True, "token": tok["access_token"]}