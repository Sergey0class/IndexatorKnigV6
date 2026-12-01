# -*- coding: utf-8 -*-
"""Protocol: клиент FamilySearch + исключения.

Слой ports: используют application/download_book.py (ловит исключения и
зовёт list_arks/download_image). Реализация — infra/fs/client.py::FsClientImpl.

Соглашение об исключениях:
  • CookieExpired / TokenExpired — стоп, нужна переавторизация;
  • SeriesBan — пауза, повторная попытка;
  • FSError — базовая, всё остальное.
Все они поднимаются только клиентом FS.
"""
from __future__ import annotations

from typing import Callable, Protocol, runtime_checkable


class FSError(Exception):
    """Базовая ошибка клиента FamilySearch."""


class SeriesBan(FSError):
    """errorCode 15 / 403 — серия запросов забанена, нужна пауза."""


class TokenExpired(FSError):
    """Бета-токен истёк/невалиден — нужна переавторизация."""


class CookieExpired(FSError):
    """Кука fssessionid протухла — попросить у пользователя новую."""


@runtime_checkable
class FSClientProtocol(Protocol):
    def list_arks(self, wc: str, cc: str, pause: float = 1.5,
                  stop: Callable[[], bool] | None = None) -> list[str]: ...

    def download_image(self, ark: str, cc: str) -> bytes: ...