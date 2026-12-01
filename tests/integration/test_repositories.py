"""Интеграционные тесты репозиториев Phase 2b1.

Фикстура conn — свежая SQLiteConnection в tmp.
Все тесты работают в рамках ОДНОЙ транзакции (или без — по одному INSERT).
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from fsbooks.domain.normalization import set_variants
from fsbooks.infra.db import SQLiteConnection
from fsbooks.infra.db.repositories import (
    SQLiteBookRepo, SQLiteCardRepo, SQLiteImageRepo, SQLitePageRepo,
)
from fsbooks.ports.repositories import (
    BookRepo as BookRepoProto, CardRepo as CardRepoProto,
    ImageRepo as ImageRepoProto, PageRepo as PageRepoProto,
)


@pytest.fixture(autouse=True)
def _no_variants():
    set_variants({})
    yield
    set_variants({})


@pytest.fixture()
def conn(tmp_path: Path):
    c = SQLiteConnection(tmp_path / "test.db")
    yield c
    c.close()


@pytest.fixture()
def book_repo(conn):
    return SQLiteBookRepo(conn)


@pytest.fixture()
def book_id(book_repo) -> int:
    return book_repo.upsert(
        folder="Test (1880)", name="Test", year="1880",
        doc_type="исповедка", link="", wc="W", cc="C", image_count=3,
    )


@pytest.fixture()
def image_repo(conn):
    return SQLiteImageRepo(conn)


@pytest.fixture()
def page_repo(conn):
    return SQLitePageRepo(conn)


@pytest.fixture()
def card_repo(conn):
    return SQLiteCardRepo(conn)


# ─────────────────────── Protocol compliance ────────────────────────────

@pytest.mark.char
def test_implementations_satisfy_protocols(book_repo, image_repo, page_repo,
                                           card_repo):
    assert isinstance(book_repo, BookRepoProto)
    assert isinstance(image_repo, ImageRepoProto)
    assert isinstance(page_repo, PageRepoProto)
    assert isinstance(card_repo, CardRepoProto)


# ──────────────────────────── BookRepo ──────────────────────────────────

@pytest.mark.char
def test_book_upsert_creates(book_repo):
    bid = book_repo.upsert(
        folder="A (1850)", name="A", year="1850", doc_type="метрика",
        link="http://x", wc="W", cc="C", image_count=5)
    b = book_repo.get_by_id(bid)
    assert b["folder"] == "A (1850)"
    assert b["name"] == "A"
    assert b["year"] == "1850"
    assert b["image_count"] == 5


@pytest.mark.char
def test_book_upsert_updates_existing(book_repo, book_id):
    same_id = book_repo.upsert(
        folder="Test (1880)", name="Renamed", year="1880",
        doc_type="исповедка", link="", wc="W", cc="C", image_count=99)
    assert same_id == book_id                    # id не меняется
    b = book_repo.get_by_id(book_id)
    assert b["name"] == "Renamed"
    assert b["image_count"] == 99
    assert len(book_repo.list_all()) == 1


@pytest.mark.char
def test_book_get_by_folder(book_repo, book_id):
    b = book_repo.get_by_folder("Test (1880)")
    assert b["id"] == book_id
    assert book_repo.get_by_folder("Nonexistent") is None


@pytest.mark.char
def test_book_get_by_id_not_found(book_repo):
    assert book_repo.get_by_id(9999) is None


# ──────────────────────────── ImageRepo ─────────────────────────────────

@pytest.mark.char
def test_image_bulk_insert(image_repo, book_id):
    imgs = {
        "1": {"file": "images/0001.jpg", "sha256": "abc", "size": 100,
              "status": "ok"},
        "2": {"file": "images/0002.jpg", "sha256": "def", "size": 200,
              "status": "broken"},
    }
    n = image_repo.bulk_insert(book_id, imgs)
    assert n == 2
    rows = image_repo.conn.query(
        "SELECT n, status FROM images WHERE book_id=? ORDER BY n", (book_id,))
    assert rows == [{"n": 1, "status": "ok"}, {"n": 2, "status": "broken"}]


@pytest.mark.char
def test_image_bulk_insert_idempotent(image_repo, book_id):
    imgs = {"1": {"file": "a", "sha256": "s", "size": 1, "status": "ok"}}
    image_repo.bulk_insert(book_id, imgs)
    image_repo.bulk_insert(book_id, imgs)
    n = image_repo.conn.query(
        "SELECT COUNT(*) c FROM images WHERE book_id=?", (book_id,))[0]["c"]
    assert n == 1


@pytest.mark.char
def test_image_delete_by_book(image_repo, book_id):
    image_repo.bulk_insert(book_id, {
        "1": {"file": "a", "sha256": "s", "size": 1, "status": "ok"}})
    image_repo.delete_by_book(book_id)
    n = image_repo.conn.query(
        "SELECT COUNT(*) c FROM images WHERE book_id=?", (book_id,))[0]["c"]
    assert n == 0


# ───────────────────────────── PageRepo ─────────────────────────────────

@pytest.mark.char
def test_page_bulk_insert_and_list(page_repo, book_id):
    pages = [
        {"page_id": "0001", "image_n": 1, "half": None, "file": "pages/0001.jpg"},
        {"page_id": "0037-L", "image_n": 37, "half": "L", "file": "pages/0037-L.jpg"},
        {"page_id": "0037-R", "image_n": 37, "half": "R", "file": "pages/0037-R.jpg"},
    ]
    n = page_repo.bulk_insert(book_id, pages)
    assert n == 3
    listed = page_repo.list_by_book(book_id)
    assert [p["page_id"] for p in listed] == ["0001", "0037-L", "0037-R"]


@pytest.mark.char
def test_page_bulk_insert_idempotent(page_repo, book_id):
    pages = [{"page_id": "0001", "image_n": 1, "half": None, "file": "x"}]
    page_repo.bulk_insert(book_id, pages)
    page_repo.bulk_insert(book_id, pages)
    assert page_repo.get(book_id, "0001") is not None
    n = page_repo.conn.query(
        "SELECT COUNT(*) c FROM pages WHERE book_id=?", (book_id,))[0]["c"]
    assert n == 1


@pytest.mark.char
def test_page_get(page_repo, book_id):
    page_repo.bulk_insert(book_id, [
        {"page_id": "0005-L", "image_n": 5, "half": "L",
         "file": "pages/0005-L.jpg"}])
    p = page_repo.get(book_id, "0005-L")
    assert p["image_n"] == 5
    assert p["half"] == "L"
    assert page_repo.get(book_id, "nonexistent") is None


@pytest.mark.char
def test_page_list_by_book_empty(book_id, page_repo):
    assert page_repo.list_by_book(book_id) == []


# ───────────────────────────── CardRepo ─────────────────────────────────

@pytest.mark.char
def test_card_upsert_and_get(card_repo, book_id):
    card_repo.upsert_card(
        book_id, "0001", ok=True, error="", transcription="abc",
        ts="2026-11-05T12:00:00", schema_version="1")
    c = card_repo.get(book_id, "0001")
    assert c["ok"] == 1
    assert c["transcription"] == "abc"
    assert c["schema_version"] == "1"


@pytest.mark.char
def test_card_transcription_truncated_to_200k(card_repo, book_id):
    long_text = "x" * 300_000
    card_repo.upsert_card(book_id, "0001", True, "", long_text, "", "1")
    c = card_repo.get(book_id, "0001")
    assert len(c["transcription"]) == 200_000


@pytest.mark.char
def test_card_person_v1_normalized(card_repo, book_id):
    card_repo.insert_person_v1(book_id, "0001", "Савельевъ", "Пётръ", "Ивановъ")
    rows = card_repo.get_persons_by_page(book_id, "0001")
    assert len(rows) == 1
    assert rows[0]["f"] == "Савельевъ"           # оригинал сохранён
    assert rows[0]["fn"] == "савельев"           # нормализованный
    assert rows[0]["ni"] == "петр"
    assert rows[0]["no"] == "иванов"


@pytest.mark.char
def test_card_place_normalized(card_repo, book_id):
    card_repo.insert_place(book_id, "0001", "settlement", "д. Нижняя Никиткина")
    rows = card_repo.get_places_by_page(book_id, "0001")
    assert rows[0]["value_n"] == "д нижняя никиткина"


@pytest.mark.char
def test_card_years_get(card_repo, book_id):
    card_repo.insert_year(book_id, "0001", 1880)
    card_repo.insert_year(book_id, "0001", 1881)
    assert card_repo.get_years_by_page(book_id, "0001") == [1880, 1881]


@pytest.mark.char
def test_card_delete_page_clears_all_legacy(card_repo, book_id):
    """delete_page очищает cards + persons + places + years_v одной операцией."""
    card_repo.upsert_card(book_id, "0001", True, "", "", "", "1")
    card_repo.insert_person_v1(book_id, "0001", "A", "B", "C")
    card_repo.insert_place(book_id, "0001", "settlement", "X")
    card_repo.insert_year(book_id, "0001", 1880)
    card_repo.delete_page(book_id, "0001")
    for t in ("cards", "persons", "places", "years_v"):
        n = card_repo.conn.query(
            f"SELECT COUNT(*) c FROM {t} WHERE book_id=? AND page_id=?",
            (book_id, "0001"))[0]["c"]
        assert n == 0, t


@pytest.mark.char
def test_card_delete_by_book(card_repo, book_id):
    for pid in ("0001", "0002"):
        card_repo.upsert_card(book_id, pid, True, "", "", "", "1")
        card_repo.insert_person_v1(book_id, pid, "A", "B", "C")
    card_repo.delete_by_book(book_id)
    for t in ("cards", "persons"):
        assert card_repo.conn.query(
            f"SELECT COUNT(*) c FROM {t}")[0]["c"] == 0


# ───────────────────── BookRepo.stats_for_all ──────────────────────────

@pytest.mark.char
def test_stats_for_all_aggregates(book_repo, image_repo, page_repo,
                                   card_repo, book_id):
    """stats_for_all сводит 6 таблиц за 7 запросов (FS-OPT-004)."""
    image_repo.bulk_insert(book_id, {
        "1": {"file": "a", "sha256": "", "size": 1, "status": "ok"},
        "2": {"file": "b", "sha256": "", "size": 1, "status": "ok"},
        "3": {"file": "c", "sha256": "", "size": 1, "status": "broken"},
    })
    page_repo.bulk_insert(book_id, [
        {"page_id": "0001", "image_n": 1, "half": None, "file": "pages/0001.jpg"}])
    card_repo.upsert_card(book_id, "0001", True, "", "", "", "1")

    stats = book_repo.stats_for_all()
    s = stats[book_id]
    assert s["images"] == 3
    assert s["images_ok"] == 2
    assert s["images_broken"] == 1
    assert s["pages"] == 1
    assert s["cards"] == 1
    assert s["cards_ok"] == 1
    # records/lines — пусты в Phase 2b1; review_open удалён (v6.2.0 UI-REM-1)
    assert s["records"] == 0
    assert s["flagged_lines"] == 0


@pytest.mark.char
def test_stats_for_all_empty(book_repo):
    assert book_repo.stats_for_all() == {}