"""Юнит-тесты ShaCache (без FastAPI)."""
from __future__ import annotations

import hashlib
from pathlib import Path

import pytest

from fsbooks_kaggle.gateway.cache import ShaCache


def _sha(b: bytes = b"x") -> str:
    return hashlib.sha256(b).hexdigest()


@pytest.fixture()
def cache(tmp_path: Path) -> ShaCache:
    return ShaCache(tmp_path / "cache")


@pytest.mark.char
def test_get_missing_returns_none(cache):
    assert cache.get(_sha(b"missing")) is None


@pytest.mark.char
def test_put_then_get(cache):
    sha = _sha(b"x")
    card = {"page_id": "1", "data": {"transcription": "abc"}}
    assert cache.put(sha, card) is True
    assert cache.get(sha) == card


@pytest.mark.char
def test_put_overwrites(cache):
    sha = _sha(b"x")
    cache.put(sha, {"v": 1})
    cache.put(sha, {"v": 2})
    assert cache.get(sha) == {"v": 2}


@pytest.mark.char
def test_get_bad_sha_returns_none(cache):
    assert cache.get("not-a-sha") is None
    assert cache.get("") is None
    assert cache.get(None) is None


@pytest.mark.char
def test_put_bad_sha_returns_false(cache):
    assert cache.put("bad", {"x": 1}) is False


@pytest.mark.char
def test_delete(cache):
    sha = _sha(b"x")
    cache.put(sha, {"v": 1})
    assert cache.delete(sha) is True
    assert cache.get(sha) is None
    assert cache.delete(sha) is False


@pytest.mark.char
def test_clear(cache):
    for i in range(3):
        cache.put(_sha(bytes([i])), {"i": i})
    assert cache.clear() == 3
    assert cache.stats()["entries"] == 0


@pytest.mark.char
def test_stats(cache):
    for i in range(4):
        cache.put(_sha(bytes([i])), {"i": i})
    s = cache.stats()
    assert s["entries"] == 4
    assert s["size_bytes"] > 0
    assert s["dir"].endswith("cache")


@pytest.mark.char
def test_sharding_two_levels(cache):
    """<root>/<sha[:2]>/<sha>.json — не все файлы в одной директории."""
    sha = _sha(b"x")
    cache.put(sha, {"v": 1})
    files = list(cache.root.rglob("*.json"))
    assert len(files) == 1
    assert files[0].parent.name == sha[:2]
    assert files[0].name == f"{sha}.json"