# -*- coding: utf-8 -*-
"""SQLite-схема FS Books. Baseline v2.1 (Phase 2a).

Скопирована 1:1 из app/db.py::_SCHEMA. Все будущие изменения схемы —
ТОЛЬКО через migrations.py (ALTER TABLE / CREATE INDEX), не правкой этого
файла — иначе старые БД потеряют новые колонки. Правило: SCHEMA = «то, что
должно быть после всех миграций», миграции догоняют существующие БД.

Не изменяй этот файл в Phase 2b+ для добавления колонок — добавляй миграцию.
"""

SCHEMA = """
CREATE TABLE IF NOT EXISTS books(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  folder TEXT UNIQUE, name TEXT, year TEXT, doc_type TEXT,
  link TEXT, wc TEXT, cc TEXT, image_count INTEGER DEFAULT 0,
  created_at TEXT
);
CREATE TABLE IF NOT EXISTS images(
  book_id INTEGER, n INTEGER, file TEXT, sha256 TEXT, size INTEGER,
  status TEXT, PRIMARY KEY(book_id, n)
);
CREATE TABLE IF NOT EXISTS pages(
  book_id INTEGER, page_id TEXT, image_n INTEGER, half TEXT, file TEXT,
  PRIMARY KEY(book_id, page_id)
);
CREATE TABLE IF NOT EXISTS cards(
  book_id INTEGER, page_id TEXT, ok INTEGER, error TEXT,
  transcription TEXT, ts TEXT, schema_version TEXT DEFAULT '1',
  PRIMARY KEY(book_id, page_id)
);
CREATE TABLE IF NOT EXISTS persons(
  book_id INTEGER, page_id TEXT,
  f TEXT, i TEXT, o TEXT, fn TEXT, ni TEXT, no TEXT
);
CREATE TABLE IF NOT EXISTS places(
  book_id INTEGER, page_id TEXT, kind TEXT, value TEXT, value_n TEXT
);
CREATE TABLE IF NOT EXISTS years_v(
  book_id INTEGER, page_id TEXT, value INTEGER
);
-- ───────────────────────────── v2.1 ─────────────────────────────
CREATE TABLE IF NOT EXISTS lines(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  book_id INTEGER, page_id TEXT, line_n INTEGER,
  text TEXT, text_n TEXT,
  conf REAL, conf_b REAL, disagreement REAL,
  bbox TEXT, flag INTEGER DEFAULT 0, flag_reasons TEXT
);
CREATE INDEX IF NOT EXISTS idx_lines_page ON lines(book_id, page_id);
CREATE TABLE IF NOT EXISTS records(
  book_id INTEGER, page_id TEXT, rec_n INTEGER,
  household_no TEXT, settlement TEXT, event_type TEXT, date TEXT,
  source_lines TEXT, flag INTEGER DEFAULT 0,
  PRIMARY KEY(book_id, page_id, rec_n)
);
CREATE TABLE IF NOT EXISTS persons2(
  book_id INTEGER, page_id TEXT, rec_n INTEGER, pos INTEGER,
  f TEXT, i TEXT, o TEXT, fn TEXT, ni TEXT, no TEXT,
  age INTEGER, age_prev INTEGER, relation TEXT, role TEXT,
  source_lines TEXT, flag INTEGER DEFAULT 0,
  PRIMARY KEY(book_id, page_id, rec_n, pos)
);
CREATE TABLE IF NOT EXISTS review_queue(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  book_id INTEGER, page_id TEXT, kind TEXT, ref_n INTEGER,
  priority INTEGER DEFAULT 2, reasons TEXT,
  status TEXT DEFAULT 'open',
  created_at TEXT, resolved_at TEXT, note TEXT,
  UNIQUE(book_id, page_id, kind, ref_n)
);
CREATE INDEX IF NOT EXISTS idx_review_status ON review_queue(status, priority);
CREATE VIRTUAL TABLE IF NOT EXISTS fts_lines USING fts5(text_n);
CREATE INDEX IF NOT EXISTS idx_persons_b ON persons(book_id, page_id);
CREATE INDEX IF NOT EXISTS idx_places_b ON places(book_id, page_id);
CREATE INDEX IF NOT EXISTS idx_years_b ON years_v(book_id, page_id);
"""