"""FamilySearch: HTTP, links, OAuth, client."""
from .auth import exchange_code, gen_pkce
from .client import FsClientImpl
from .links import parse_link

# Публичное имя — как в app/fs.py
FSClient = FsClientImpl

__all__ = ["FSClient", "FsClientImpl", "parse_link", "gen_pkce",
           "exchange_code"]