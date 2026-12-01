# -*- coding: utf-8 -*-
"""Совместимость: app.fs.* -> fsbooks.infra.fs.* + fsbooks.ports.fs.* (Phase 3b).

app/main.py импортирует FSClient, exchange_code, gen_pkce, parse_link.
app/downloader.py и tests — CookieExpired/FSError/SeriesBan/TokenExpired.
"""
from fsbooks.infra.fs import (
    FSClient, exchange_code, gen_pkce, parse_link,
)
from fsbooks.ports.fs import (
    CookieExpired, FSError, SeriesBan, TokenExpired,
)

__all__ = ["FSClient", "exchange_code", "gen_pkce", "parse_link",
           "CookieExpired", "FSError", "SeriesBan", "TokenExpired"]