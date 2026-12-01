# ОТЧЁТ · ЭТАП 1 — аудит кода, баги, оптимизации, тесты

**Дата:** 2026-11-07 · **Проект:** ii-arhivy-v2 (FS Books) · **Метод:** три
независимых глубоких аудита (fsbooks/, fsbooks_kaggle/, app/+bench/) с
перекрёстной верификацией каждой находки исполнением кода, регрессионные
тесты до правок (красные) → фиксы → зелёный прогон.

**Итог:**
- найдено **43 проблемы** (12 критичных/высоких, 18 средних, 13 низких);
- **исправлено 30** (все критичные и высокие + дешёвые средние/низкие);
- **+19 регрессионных тестов** (`tests/regression/test_stage1_fixes.py`),
  2 characterization-теста перевёрнуты (осознанное изменение поведения);
- тестовый набор: **468 → 487 passed, 0 failed** (2.5 с);
- ruff на затронутых файлах: 107 → 41 (остаток — предсуществующий стиль).

---

## 1. КРИТИЧНЫЕ НАХОДКИ (исправлены)

### FIX-1 · `RamSearchIndex.dirty` без сеттера → 7×AttributeError
- **Где:** `fsbooks/infra/search/ram_index.py:25`; вызовы `app/main.py:232,
  252, 348, 399, 466, 514, 562`
- **Суть:** миграция на фасады объявила `dirty` property БЕЗ сеттера, а
  app/main.py в 7 местах пишет `SEARCH.dirty = True`. Проверено
  исполнением: `AttributeError`. Последствия: `POST /api/config`,
  `/api/config/patch`, `/api/books/add`, `/api/review/resolve`,
  `/api/db/rebuild` возвращали **500 ПОСЛЕ успешного выполнения действия**
  (конфиг сохранён, вердикт записан — UI показывает ошибку при успехе);
  `PrepareJob` умирал после нарезки; `IndexJob.on_finish` глушился →
  **регрессия FS-BUG-002: поиск отдавал устаревшие результаты до рестарта**.
- **Фикс:** добавлен `@dirty.setter` (обратная совместимость) + все 7 мест
  переведены на канонический `SEARCH.mark_dirty()`.
- **Тест:** `test_ram_index_dirty_setter`, `test_api_config_post_returns_ok`,
  `test_api_db_rebuild_returns_ok`.

### K-BUG-1 · Общий deadline на весь /ocr/batch — тихая потеря VLM
- **Где:** `fsbooks_kaggle/gateway/app.py:416` (старая строка)
- **Суть:** один `deadline = t0 + 1620с` назначался ВСЕМ страницам батча;
  pipeline пропускает VLM, когда страница стартует позже. При ~42 с/стр и
  2 воркерах после ~75-й страницы каждая получала карточку **без records**
  («бюджет страницы исчерпан чтением»). Пилот на 300 страниц терял VLM
  на ~225 страницах — «сессия отработала», результат — мусор.
- **Фикс:** per-item deadline в момент сабмита:
  `EXEC.submit(pipeline, data, deadline=time.time() + budget)`.
- **Тест:** `test_batch_per_item_deadline` (FakeTime, детерминированно).

### K-BUG-2 · Ключ кэша = только sha256 картинки
- **Где:** `gateway/app.py` (get/put), `gateway/cache.py`
- **Суть:** смена `mode` (htr→htr+vlm), `doc_type` или промпта
  (`profile`) возвращала **СТАРУЮ карточку**: первая индексация в htr
  (VLM лежал) навсегда кэшировала «без records»; правка профиля в
  fs_books не меняла результат.
- **Фикс:** составной ключ `sha256(image + CACHE_KEY_VERSION + mode +
  doc_type + profile)` — 64 hex, совместим с шардированием; версия
  `CACHE_KEY_VERSION` бампается при смене моделей.
- **Тесты:** `test_cache_key_includes_mode`, `test_cache_key_same_mode_hits`,
  обновлён `test_ocr_first_call_pipeline_runs`.

---

## 2. ВЫСОКИЕ (исправлены)

| ID | Где | Суть | Фикс |
|---|---|---|---|
| FIX-2 (POLICY-CHANGE-2 исполнен) | `domain/review_policy.py:114` | инвертированное условие `not vlm_ok AND has_records` — ветка «VLM не разобрал страницу — записи пусты» недостижима; страницы с полностью проваленным VLM **молча терялись** для ручной проверки | `and not has_records`; 2 characterization-теста перевёрнуты |
| FIX-3 | `application/index_book.py` | исключение вне `one()` (сбор задач, `f.result()`, `_save_card` внутри except) убивало поток: статус вечно `running`, `on_finish` не вызван | `run()` обёрнут в try/except → `state="error"` + идемпотентный `_notify_finish` |
| FIX-4 | `application/index_book.py:192` | ретрай при BadJSON уходил на шлюз **без** `doc_type/mode/profile/page_id/book` → другой конвейер, другой ключ кэша, `KeyError` на `resp["text"]` | ретрай с теми же аргументами + `resp.get("text","")` |
| FIX-5 | `infra/db/connection.py:93` | `except Exception` пропускал KeyboardInterrupt/SystemExit → rollback пропущен, «хвост» частичной транзакции **тихо коммитился** следующим `execute()` любого потока (проверено исполнением) | `except BaseException` |
| FIX-8 | `application/rebuild_db.py` | «фантомные книги»: папка удалена/переименована → строки books/pages/cards/lines/review остаются навсегда (ни одного `DELETE FROM books` в пакете) | каскадное удаление книг, чьих папок нет (11 таблиц, одна транзакция), `stats["deleted_books"]` |
| K-RACE-1 | `gateway/app.py:136,296`, `gateway/cache.py:52` | детерминированные tmp-имена: конкурентная запись одной страницы/ключа (дубль в батче, ретрай при таймауте) → интерливинг двух JSON → **битая карточка/кэш** | уникальный tmp: `{pid}-{thread}-{uuid6}` во всех трёх местах |
| FIX-10 (app) | `app/main.py:358,378` | TOCTOU `busy()`→`start_book_job()`: двойной клик «Докачать» запускал ДВЕ джобы → параллельная запись одних `images/NNNN.jpg` + `manifest.json` с потерей sha-записей → лишние скачивания → риск бана FamilySearch | атомарный `Jobs.start_if_free()` (проверка+регистрация под одним локом) |
| FIX-9 (app) | `app/main.py:389` | `stop` не передавался в `prepare_book` — кнопка «Стоп» не останавливала перенарезку (десятки минут CPU) | `prepare_book(..., stop=stop)` |

---

## 3. СРЕДНИЕ (исправлены)

| ID | Где | Суть | Фикс |
|---|---|---|---|
| FIX-3 (app) | `app/main.py:429` | индексацию можно было запустить во время перенарезки той же книги — IndexJob читал `pages/*.jpg`, которые prepare перезаписывал → битые карточки | 409 при занятой книге |
| FIX-11 (app) | `app/main.py:584` | `/api/logs/tail?lines=0` → `[-0:]` = **весь лог** (до 2 МБ) в ответе; отрицательные — то же | clamp `max(1, min(lines, 5000))` |
| FIX-12 (app) | `app/main.py:322` | один битый `manifest.json` любой книги ронял весь `/api/fs/check` в 500 | try/except + continue |
| PERF-1 | `application/search.py:29` | FTS жёстко обрезался `limit=200` строк СУММАРНО → страницы с совпадениями дальше 200-й строки **молча выпадали** из выдачи (false negatives) | `limit=max(200, max_results*3)`; замер: на книге 400 стр. запрос «крестьянин» находил 32 страницы вместо 241 (−209!) |
| K-BUG-3 | `gateway/app.py:511` | `GET /jobs` без auth отдаёт `card_json` (полные транскрипции) через **публичный** cloudflare-туннель; `?limit=10^6` дампит всю очередь | листинг без `card`, лимит ≤1000 |
| K-BUG-4 | `services/reader.py:427`, `services/structurer.py:389` | исключение в фоновом потоке загрузки (сеть/веса/ImportError) → STATE.ready=False навсегда → `/read` вечно «загружается», runner ждёт **1800 с** (30 мин сессии Kaggle) | try/except → `STATE.error` + `ready=True` (честный статус) |
| K-BUG-5 | `fsbooks_kaggle/cli.py::cmd_pilot` | все страницы одним POST (сотни МБ в памяти, фиксированный timeout 7200, потеря результатов при таймауте) | чанки по 10 страниц, таймаут от размера чанка, сбой чанка не роняет прогон |
| K-BUG-6 | `services/reader.py:293`, `config.py:108` | фикс FS-BUG-018 требовал `min_h=25`, но дефолт оставался 10 — шумовые полосы 10–15px становились «строками» (HPP-фолбэк) | дефолты 25 |
| K-BUG-7 | `gateway/app.py::init_env` | гонка ленивой инициализации — два первых параллельных запроса создавали два EXEC/два JobsDB | `_INIT_LOCK` |
| K-BUG-9 | `gateway/app.py` | `sub` использовался как путь без санитизации (`../../foo` писал вне OUT) | `safe_name(sub)` |
| B-BUG-4/5/11 | `bench/run_htr.py` | метрики: упавшая строка TrOCR считалась CER=1.0 (завышение среднего), пустой ref — CER=0.0 («идеально»), пустая выборка — `StatisticsError` после записи пустого results.json, мёртвый импорт `Charlet` | None-семантика + защиты |
| B-BUG-6 | `bench/generate_synthetic.py` | `source_lines` перезапускались с 1 для каждой записи — GT VLM-бенчмарка был некорректен | глобальный счётчик строк |
| OPT-003 | `infra/fs/http.py`, `infra/ai/gateway_http.py` | каждый образ FamilySearch = 2–3 **новых** TCP+TLS (≈ +200–600 мс; 600 образов ≈ +2–6 мин/книгу); каждый /ocr — новый коннект к туннелю | `requests.Session` keep-alive в обоих клиентах |
| RACE-4 | `domain/normalization.py:71` | `_enabled` писался вне лока → гонка с `norm()` при горячей правке конфига | обе записи под `_lock` |
| BUG-7 (fs) | `infra/fs/client.py:58` | `errorCode` строкой `"15"` не распознавался как бан | `str(...) == "15"` |
| BUG-10 (fs) | `domain/card.py:173` | `bool("false")` → ok=True из чужих карточек | строгий парсинг |
| BUG-6 (fs) | `repositories_v21.py:263` | `if book_id:` — 0 молча «без фильтра» | `is not None` |
| BUG-9 (fs) | `application/download_book.py:153` | паузы `time.sleep` не реагировали на «Стоп» (до 8 с), бессмысленная пауза после последнего образа | `stop.wait()` + пропуск финальной паузы |
| ERR-2 | `repositories_v21.py:339` | сбой FTS (вкл. `database is locked`) логировался как info и маскировался | `log.warning` |
| K-BUG-14 | `gateway/app.py` | `reset_vlm_cache()` заявлен, но не вызывался — после сбоя /structure кэш живости врал до 60 с | вызов в except |

---

## 4. ЗАМЕРЫ (bench/results/stage1_bench.json)

| Эксперимент | Результат |
|---|---|
| FTS-полнота (400 стр., 10 000 строк, слово «крестьянин») | старое limit=200: **32 страницы**; новое: **241 страница**; потеря — 209 страниц; латентность 0.9 → 3.2 мс |
| HTTP keep-alive (локальный TCP, 60 запросов) | 1.1× (0.86 → 0.81 мс); на FamilySearch с TLS-хендшейком ожидаемо **~2–6 мин экономии на книгу из 600 образов** |
| Полная пересборка БД, 200 стр./5 000 строк | **0.17 с** — оценка аудита «минуты» не подтвердилась: OPT-001 (инкрементальность) **приоритет понижен** |
| Тестовый набор | 468 → **487 passed** (2.5 с), из них 19 — новые регрессионные |

---

## 5. ОТЛОЖЕНО (осознанно, с планом)

1. **OPT-001 инкрементальная пересборка** — замер показал 0.17 с на 200
   стр.: боли нет до ~десятков тысяч строк. Возвращаться при библиотеке
   10+ книг. Как: чекпоинт `(book_id, page_id) → (mtime, size)` карточки;
   пропускать неизменившиеся в `rebuild_db._rebuild_cards`.
2. **VLM-батчинг** (`/structure/batch`, `max_num_seqs: 4`, один
   `LLM.chat([диалоги])`) — главный рычаг пропускной способности Kaggle
   (**~2.5–3×**, 500 стр.: 5.8 ч → ~2.5 ч, +3 ч сессии). Отложено в
   **Этап 2** — это архитектура стенда, требует vLLM на живых T4.
3. **Батчинг transcribe CRNN** (OPT-009, 2–4× чтения): pad до max ширины,
   один forward + один `.cpu().numpy()` на страницу. ML-код — менять без
   GPU-проверки рискованно; кандидат №1 для Этапа 2.
4. **In-flight дедуп по sha** (`{sha: future}` под локом) + выравнивание
   `timeout_sec`: дефолт конфига 1680 ≥ 1620 бюджета — уже согласовано,
   но ретраи при таймауте всё ещё дублируют GPU-работу. Средний риск.
5. **`/api/state` каждые 3 с** — 7–8 агрегатов + YAML-парсинг на тик.
   Кэш статистики по флагу «была запись» + `partial index ON lines(book_id)
   WHERE flag=1` + кэш конфига по mtime. Проявляется на больших базах.
6. **JobsDB рост** (`card_json` при каждом cache-hit): для cache-hit
   писать job без карточки (`cached=1`). Квота Kaggle 20 ГБ.
7. **STYLE-долг:** ruff по репо ~360 замечаний (E702/E701/SIM105/B904…)
   — предсуществующие; `ruff check --fix` чинит 276 безопасно за один
   запуск. mypy strict: 92 ошибки (CI не запускает mypy — только ruff+pytest).
8. **KW-FUTURE-1:** FastAPI `@app.on_event` deprecated → lifespan
   (main.py, reader, structurer, gateway). Предупреждения, не блокер.
9. **PERF-4 (fsbooks):** LIKE-фолбэк при нуле FTS-строк — full scan по
   lines. Семантика (подстрока vs префикс) оставлена как есть: на
   локальных объёмах ~мс; при росте — ограничить по `COUNT(*)`.
10. **RACE-2 (fsbooks):** один RLock сериализует чтения с транзакциями
    (WAL-конкурентность чтений не используется). На измеренных объёмах
    (пересборка 0.17 с) не болит; при росте — read-only соединение.

---

## 6. КАК ПРОВЕРИТЬ

```bash
cd repo && .venv/bin/python -m pytest -m "not contract and not e2e"
# 487 passed
.venv/bin/python -m pytest tests/regression/ -v   # 19 новых, каждый с ID бага
.venv/bin/python /home/z/my-project/scripts/bench_stage1.py  # замеры
```

Каждый фикшен снабжён комментарием `FIX-*`/`K-BUG-*`/`B-BUG-*` (аудит
2026-11-07) — привязка к находкам аудита. Регрессионные тесты описаны в
`tests/regression/test_stage1_fixes.py`.