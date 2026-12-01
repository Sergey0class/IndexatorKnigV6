# -*- coding: utf-8 -*-
"""v6.1.1: регрессионные тесты фиксов аудита 2026-11-14 (категория A).

Каждый тест привязан к пункту аудита и воспроизводит сценарий бага
ДО фикса (см. scripts/audit_v61/verify_review.py в раскладке песочницы):
  HTR-01 — _top_edge_angle отдавал 90.0° для горизонтальных квадов →
           crop_line_quad поворачивал строку на бок и резал края;
  BUG-01 — дубли rec_n после слияния чанков плотной страницы →
           sqlite3.IntegrityError при ингесте;
  BUG-02 — /api/config обновлял только фасад app.normalize, а искали
           через fsbooks.domain.normalization (split-brain);
  BUG-03 — висячие задачи "line" в review_queue для дубликатов шва на -R;
  BUG-04 — _disk_busy читал JOBS.book_jobs без JOBS._lock (гонка с
           BookDiskWatcher);
  BUG-05 — validate_records пропускал bool/дробный float в age →
           ValidationError Person2 на всей странице.
"""
from __future__ import annotations

import math
import sqlite3
import threading
from pathlib import Path

import pytest

pytest.importorskip("PIL")
pytest.importorskip("numpy")

from PIL import Image, ImageDraw  # noqa: E402

from fsbooks_kaggle.services import reader_kansa as rk  # noqa: E402
from fsbooks_kaggle.services import structurer as st  # noqa: E402
from fsbooks_kaggle.services import structurer_logic as sl  # noqa: E402


# ═════════════════════════ HTR-01: сентинел угла ════════════════════════

def test_top_edge_angle_horizontal_box_is_zero():
    """box_corners любого axis-aligned bbox (100% боксов rfdetr) — строго
    горизонтальный квад: угол 0.0, а не 90.0."""
    assert rk._top_edge_angle(rk.box_corners([100.0, 200.0, 600.0, 240.0])) \
        == 0.0


def test_top_edge_angle_horizontal_quad_is_zero():
    quad = [(100.0, 200.0), (600.0, 200.0), (600.0, 240.0), (100.0, 240.0)]
    assert rk._top_edge_angle(quad) == 0.0


def test_top_edge_angle_tilted_unchanged():
    """Наклон 2° по-прежнему детектируется (фикс не сломал deskew-кропы)."""
    t = math.radians(2.0)
    tilted = [(100.0, 200.0), (600.0, 200.0 + 500 * math.tan(t)),
              (600.0, 240.0 + 500 * math.tan(t)), (100.0, 240.0)]
    assert rk._top_edge_angle(tilted) == pytest.approx(2.0)


def test_crop_line_quad_keeps_horizontal_line_intact():
    """Сквозной сценарий HTR-01: горизонтальная строка с метками у ЛЕВОГО
    и ПРАВОГО краёв не должна терять контент (раньше rotate(90) без
    expand отрезал края: 8323 → 3080 тёмных пикселей)."""
    img = Image.new("RGB", (600, 240), (255, 255, 255))
    dr = ImageDraw.Draw(img)
    dr.rectangle([20, 100, 80, 140], fill=(0, 0, 0))     # левая метка
    dr.rectangle([260, 100, 340, 140], fill=(0, 0, 0))   # центральная
    dr.rectangle([520, 100, 580, 140], fill=(0, 0, 0))   # правая метка

    def dark(im: Image.Image) -> int:
        return sum(1 for p in im.convert("L").getdata() if p < 100)

    ref = dark(img.crop((10, 90, 590, 150)))
    crop = rk.crop_line_quad(img, [rk.box_corners([10.0, 90.0, 590.0, 150.0])],
                             pad_y=0.10, pad_x=0.02)
    assert crop is not None
    assert dark(crop) >= 0.95 * ref, (
        f"кроп потерял контент: {ref} → {dark(crop)}")


# ═══════════════ BUG-01: нумерация записей после чанков ═════════════════

def _dense_lines(n=80):
    return [{"n": i, "text": f"строка {i}", "flag": False,
             "bbox_norm": [0.05, 0.012 * i, 0.9, 0.012 * i + 0.01]}
            for i in range(1, n + 1)]


def test_structure_locked_chunking_renumbers_records(monkeypatch):
    """Плотная страница (> 65 строк) → 2 чанка → итоговые записи имеют
    СКВОЗНУЮ нумерацию 1..N (раньше: [1, 2, 3, 2] — дубль rec_n)."""
    calls: list[int] = []

    def fake_gen(doc_type, profile, lines, image_b64):
        calls.append(len(lines))
        if len(calls) == 1:
            recs = {"records": [
                {"n": 1, "source_lines": [1, 2],
                 "persons": [{"f": "A", "source_lines": [1]}]},
                {"n": 2, "source_lines": [30, 31],
                 "persons": [{"f": "B", "source_lines": [30]}]},
                {"n": 3, "source_lines": [41, 42],
                 "persons": [{"f": "C", "source_lines": [41]}]},
            ]}
        else:
            recs = {"records": [
                {"n": 3, "source_lines": [41, 42],
                 "persons": [{"f": "C", "source_lines": [41]}]},
                {"n": 4, "source_lines": [60, 61],
                 "persons": [{"f": "D", "source_lines": [60]}]},
            ]}
        return recs, "structured_outputs", ""

    monkeypatch.setattr(st, "_generate_records", fake_gen)
    monkeypatch.setattr(st, "_crop_image_to_lines", lambda b64, ls: b64)

    body = st.StructureIn(image_b64="", doc_type="исповедка",
                          lines=_dense_lines(80))
    res = st._structure_locked(body, t0=0.0)

    assert res["ok"] is True
    assert len(calls) == 2
    ns = [r["n"] for r in res["records"]]
    assert ns == [1, 2, 3, 4], f"дубли/пропуски rec_n: {ns}"

    # и этот список реально вставляется в SQLite со схемой продакшена
    from fsbooks.infra.db.schema import SCHEMA
    mem = sqlite3.connect(":memory:")
    mem.executescript(SCHEMA)
    mem.execute("INSERT INTO books(folder,name,year,doc_type,link,wc,cc,"
                "image_count,created_at) VALUES('B','B','1880','исповедка',"
                "'','','',0,datetime('now'))")
    for r in res["records"]:
        mem.execute(
            "INSERT INTO records(book_id,page_id,rec_n,source_lines,flag)"
            " VALUES(1,'P',?,? ,0)", (r["n"], str(r.get("source_lines"))))
    assert mem.execute("SELECT COUNT(*) FROM records").fetchone()[0] == 4
    mem.close()


# ═════════════ BUG-02: hot-reload нормализации через API ════════════════

@pytest.fixture()
def app_client(tmp_path, monkeypatch):
    import app.config as cfgmod

    monkeypatch.setattr(cfgmod, "CONFIG_PATH", tmp_path / "config.yaml")
    monkeypatch.setattr(cfgmod, "SECRETS_PATH", tmp_path / "secrets.yaml")
    monkeypatch.setenv("FS_BOOKS_DATA", str(tmp_path / "data"))
    import app.main as main_mod
    monkeypatch.setattr(main_mod, "DB", None)
    from fastapi.testclient import TestClient
    with TestClient(main_mod.app) as tc:
        yield tc, main_mod


def test_api_config_patch_updates_domain_normalization(app_client):
    """BUG-02: сразу после PATCH /api/config правило синонима действует в
    fsbooks.domain.normalization (именно им ищут репозитории и поиск)."""
    import fsbooks.domain.normalization as domain
    tc, _main = app_client
    try:
        r = tc.post("/api/config/patch", json={"updates": {
            "normalization": {"enabled": True,
                              "variants": [["степан", "тестсиноним"]]}}})
        assert r.status_code == 200, r.text
        assert r.json()["ok"] is True
        assert domain.norm("тестсиноним") == "степан"
        # и фасад тоже (совместимость старого кода)
        from app.normalize import norm as facade_norm
        assert facade_norm("тестсиноним") == "степан"
    finally:
        domain.set_variants({"enabled": True, "variants": []})
        from app.normalize import set_variants as facade_set
        facade_set({"enabled": True, "variants": []})


def test_api_config_post_updates_domain_normalization(app_client):
    """BUG-02: полный POST /api/config с normalization тоже доезжает до
    domain-модуля без рестарта/пересборки."""
    import fsbooks.domain.normalization as domain
    tc, _main = app_client
    try:
        text = ("normalization:\n  enabled: true\n  variants:\n"
                "    - [иван, иоанн]\n")
        r = tc.post("/api/config", json={"text": text})
        assert r.status_code == 200, r.text
        assert domain.norm("иоанн") == "иван"
    finally:
        domain.set_variants({"enabled": True, "variants": []})
        from app.normalize import set_variants as facade_set
        facade_set({"enabled": True, "variants": []})


# ═════════ BUG-03: дубликаты шва не порят флаги строк (v6.2.0: линия
# флагов вместо очереди ревью) ═════════════════════════════════════════

def test_ingest_right_page_no_dangling_review_for_seam_dup(tmp_path):
    """-R страница: дубликат шва (погашен) с низким conf НЕ попадает в
    lines (и во флаги); обычная неуверенная строка — флагуется
    (v6.2.0 UI-REM-1: вместо review_queue — гибридный lines.flag)."""
    from fsbooks.application.ingest_card import (
        IngestRepos, ingest_card,
    )
    from fsbooks.infra.db import SQLiteConnection
    from fsbooks.infra.db.repositories import SQLiteCardRepo
    from fsbooks.infra.db.repositories_v21 import (
        SQLiteLineRepo, SQLitePerson2Repo, SQLiteRecordRepo,
    )

    conn = SQLiteConnection(tmp_path / "t.db")
    repos = IngestRepos(
        card=SQLiteCardRepo(conn), line=SQLiteLineRepo(conn),
        record=SQLiteRecordRepo(conn), person2=SQLitePerson2Repo(conn))
    bid = conn.execute(
        "INSERT INTO books(folder,name,year,doc_type,link,wc,cc,image_count,"
        "created_at) VALUES('T','T','1880','исповедка','','','',0,"
        "datetime('now'))").lastrowid

    def _card(pid: str, lines: list[dict]) -> dict:
        return {"page_id": pid, "book": "T", "ok": True, "error": "",
                "ts": "2026-11-14T00:00:00", "model": "m", "duration_s": 1.0,
                "schema_version": "2.1",
                "data": {"transcription": "x", "raw_lines": lines,
                         "records": [], "persons": [], "settlements": [],
                         "years": [], "meta": {"page_quality": {}},
                         "review": []}}

    seam = "деревня Нижняя Никиткина"
    card_l = _card("0001-L", [
        {"n": 1, "text": seam, "conf": 0.93, "conf_b": None,
         "disagreement": None, "bbox_norm": [0.70, 0.10, 0.97, 0.15],
         "flag": False, "flag_reasons": []}])
    card_r = _card("0001-R", [
        # дубликат шва: неуверенный (conf 0.30 → был бы флаг) — гасится
        {"n": 1, "text": seam, "conf": 0.30, "conf_b": None,
         "disagreement": None, "bbox_norm": [0.02, 0.10, 0.30, 0.15],
         "flag": False, "flag_reasons": []},
        # обычная строка — без флага
        {"n": 2, "text": "строка обычная", "conf": 0.95, "conf_b": None,
         "disagreement": None, "bbox_norm": [0.10, 0.20, 0.90, 0.25],
         "flag": False, "flag_reasons": []},
        # НЕ у шва, но неуверенная → флаг + задача ревью остаются
        {"n": 3, "text": "тёмное пятно", "conf": 0.20, "conf_b": None,
         "disagreement": None, "bbox_norm": [0.40, 0.40, 0.90, 0.45],
         "flag": False, "flag_reasons": []}])
    ingest_card(conn, bid, "0001-L", card_l, repos)
    ingest_card(conn, bid, "0001-R", card_r, repos)

    lines_r = {r["line_n"] for r in conn.query(
        "SELECT line_n FROM lines WHERE book_id=? AND page_id='0001-R'",
        (bid,))}
    flags_r = {r["line_n"] for r in conn.query(
        "SELECT line_n FROM lines WHERE book_id=? AND page_id='0001-R'"
        " AND flag=1", (bid,))}
    assert lines_r == {2, 3}, "дубликат шва должен быть погашен"
    # погашенный дубликат шва (n=1) не флагуется — его нет в lines вовсе;
    # неуверенная строка вне шва (n=3, conf 0.20) — флаг (v6.2.0: гибрид
    # пишется в lines.flag вместо удалённой очереди проверки)
    assert 1 not in lines_r
    assert flags_r == {3}, "флаговая строка вне шва должна нести флаг"
    conn.close()


# ═════════════ BUG-04: гонка _disk_busy × JOBS.book_jobs ════════════════

def test_disk_busy_survives_concurrent_book_jobs_mutation(monkeypatch):
    """_disk_busy под одновременной регистрацией задач не падает с
    RuntimeError 'dictionary changed size during iteration'."""
    import app.main as main_mod

    class FakeJOBS:
        index_job = None
        book_jobs: dict[int, dict] = {}
        _lock = threading.Lock()

    fake = FakeJOBS()
    monkeypatch.setattr(main_mod, "JOBS", fake)

    stop = threading.Event()

    def inserter():
        i = 0
        while not stop.is_set():
            with fake._lock:
                fake.book_jobs[i] = {"prepare": threading.Thread(
                    target=lambda: None)}
            i += 1

    th = threading.Thread(target=inserter)
    th.start()
    try:
        for _ in range(3000):
            main_mod._disk_busy()          # не должно бросить
    finally:
        stop.set()
        th.join()


def test_disk_busy_reflects_live_and_dead_jobs(monkeypatch):
    """Функционально: живая задача → True; мёртвая/пустая → False."""
    import app.main as main_mod

    class FakeJOBS:
        index_job = None
        book_jobs: dict[int, dict] = {}
        _lock = threading.Lock()

    fake = FakeJOBS()
    monkeypatch.setattr(main_mod, "JOBS", fake)
    assert main_mod._disk_busy() is False

    hold = threading.Event()
    live = threading.Thread(target=hold.wait)
    live.start()
    fake.book_jobs[7] = {"prepare": live}
    assert main_mod._disk_busy() is True
    hold.set()
    live.join()
    assert main_mod._disk_busy() is False


# ═════════════ BUG-05: валидация возраста в записях ═════════════════════

def test_validate_records_age_bool_dropped():
    data = {"records": [{"n": 1, "source_lines": [1], "persons": [
        {"f": "A", "source_lines": [1], "age": True}]}]}
    recs, _notes = sl.validate_records(data, 5)
    assert recs[0]["persons"][0]["age"] is None


def test_validate_records_age_fractional_dropped_with_note():
    data = {"records": [{"n": 1, "source_lines": [1], "persons": [
        {"f": "A", "source_lines": [1], "age": 12.5, "age_prev": 0.5}]}]}
    recs, notes = sl.validate_records(data, 5)
    p = recs[0]["persons"][0]
    assert p["age"] is None and p["age_prev"] is None
    assert any("нецелый возраст" in n for n in notes)


def test_validate_records_age_nan_inf_dropped():
    data = {"records": [{"n": 1, "source_lines": [1], "persons": [
        {"f": "A", "source_lines": [1], "age": float("nan")}]}]}
    recs, notes = sl.validate_records(data, 5)
    assert recs[0]["persons"][0]["age"] is None
    assert any("нецелый возраст" in n for n in notes)


def test_validate_records_age_integer_float_coerced():
    data = {"records": [{"n": 1, "source_lines": [1], "persons": [
        {"f": "A", "source_lines": [1], "age": 12.0}]}]}
    recs, _notes = sl.validate_records(data, 5)
    age = recs[0]["persons"][0]["age"]
    assert age == 12 and isinstance(age, int)


def test_validate_records_output_satisfies_person2():
    """Сквозной контракт: после validate_records люди проходят Person2
    (age: int | None) без ValidationError — страница ингестится."""
    from fsbooks.domain.card import Person2

    data = {"records": [{"n": 1, "source_lines": [1], "persons": [
        {"f": "A", "source_lines": [1], "age": True, "age_prev": 12.5},
        {"f": "B", "source_lines": [1], "age": 33, "age_prev": 32.0}]}]}
    recs, _notes = sl.validate_records(data, 5)
    for p in recs[0]["persons"]:
        m = Person2(**p)                    # не должно бросить
        assert m.age in (None, 33)
        assert m.age_prev in (None, 32)
