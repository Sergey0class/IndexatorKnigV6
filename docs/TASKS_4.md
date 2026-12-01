# TASKS_4 · реестр Phase 0–3 (refactor + characterization)

Продолжение TASKS_3 (fix1/fix2). Ошибки из fix2 не переоткрываются
(они закрыты), здесь — новые находки в процессе refactor.

**Правило:** characterization фиксирует ТЕКУЩЕЕ поведение; найденные баги
не чинятся в момент их обнаружения (правило Phase 0 PLAN.md §4). Фикс — в
соответствующей фазе (обычно переезд в fsbooks.application.*).

---

## CHAR-FIND (characterization обнаружила)

### CHAR-FIND-1 · `card_filename("")` → `.json` (не `"_.json"`)
- **Где:** `app/downloader.py::card_filename`
- **Поведение:** для пустого `page_id` возвращает `.json` (скрытый файл).
- **Риск:** низкий — `page_id` не бывает пустым в рабочем коде.
- **Закрыто:** `tests/unit/test_filenames.py::test_card_filename_nonstandard` фиксирует; обсуждение в `domain/card.py::parse_card` — `Card.page_id=""` добавляет diagnostic error в `error`.
- **Фикс:** не требуется.

### CHAR-FIND-2 · `parse_model_json("[1,2,3]")` → ранний отказ
- **Где:** `app/indexer.py::parse_model_json` → `fsbooks/domain/card.py::extract_json`
- **Поведение:** `[1,2,3]` не содержит `{…}` → `BadJSON("нет JSON-объекта")`.
- **Риск:** нет; ветка `isinstance(data, dict)` в extract_json — dead code после успешного extract.
- **Закрыто:** pragma `# pragma: no cover # CHAR-FIND-2: dead (extract {..} -> dict)` на raise в `extract_json`.
- **Фикс:** не требуется.

### CHAR-FIND-3 · `_has_low_conf` docstring vs код
- **Где:** `app/db.py::_has_low_conf`/`_has_high_disag` (до Phase 2e)
- **Поведение:** docstring «0.42 < 0.6», код `< 0.45`; docstring «> 0.3», код `> 0.35`.
- **Риск:** UI показывал «hard» реже, чем планировал ноутбук (`conf_min=0.6`, `disag_max=0.3`).
- **Закрыто:** `domain/review_policy.py::ReviewPolicy` — пороги конфигурируемы; дефолт = текущее (0.45/0.35). См. `POLICY-CHANGE-1`.
- **Фикс:** в Phase 2e конфигурация из `config.yaml.indexer`; дефолт — текущее.

### CHAR-FIND-4 · `persons2.i` без ё («Петръ» вместо «Пётръ»)
- **Где:** цепочка от ноутбука → `parse_card` → `persons2`.
- **Поведение:** в фикстуре `v21_ok_simple.json` `i: "Пётръ"`; в БД `persons2.i = "Петръ"`. Возможные причины: pydantic-нормализация, или исходная карточка шла без ё.
- **Риск:** низкий — поиск идёт по `ni/no` (ё→е нормализовано).
- **Закрыто:** `tests/application/test_review.py::test_list_decorates_record_what` не проверяет ё; проверяет фамилию и возрасты.
- **Фикс:** проверить в `application/search` (Phase 2d2, уже зелёный — `ni` работает). Если нужно — отдельная задача в бэклоге.

### CHAR-FIND-6 · `DownloadJob.message` не отражает реальность (FS-BUG-014)
- **Где:** `app/downloader.py::DownloadJob.run()`, финальный подсчёт.
- **Поведение (было):** свежая книга, все образы скачаны → `state=done`, но `message = "скачано полностью: 0/3"` (а не `3/3`). Файлы и манифест — правильные.
- **Причина:** `images` в `run()` — снапшот манифеста **до** `_fetch_one`; `_fetch_one` пишет в **свежий** `load_manifest`, обратной синхронизации нет.
- **Риск:** UI показывал неверный счётчик после скачивания с нуля.
- **Закрыто:** `tests/integration/test_download_job.py::test_fs_bug_014_fixed` — assert `"3/3"` И манифест 3/3.
- **Фикс (Phase 3b, POLICY-CHANGE-5):** `fsbooks.application.download_book.DownloadJob` — единый `m = storage.load()` в `run()`, `_fetch_one(m, ...)` обновляет `m["images"]` (тот же объект), финальный подсчёт по свежему `m["images"]`. `app/downloader.py` — тонкий фасад над новой реализацией.
- **Статус:** ✅ FIXED

---

## POLICY-CHANGE (сознательные изменения поведения при переезде)

### POLICY-CHANGE-1 · hard-пороги из config.yaml
- **Где:** `fsbooks/domain/review_policy.py::ReviewPolicy`
- **Сейчас:** дефолт = текущее (0.45/0.35).
- **План:** в Phase 2e composition root читает `config.yaml.indexer.hard_conf/hard_disag`. Дефолт = текущее — characterization остаётся зелёной.

### POLICY-CHANGE-2 · page-ревью при провале VLM
- **Где:** `fsbooks/domain/review_policy.py::decide_page`
- **Сейчас:** инвертированное `has_records` (как `app/db.py`) → ветка недостижима.
- **План:** заменить на `not has_records and not vlm_ok` в 2e. Тест `test_page_vlm_failed_without_records_silent` превратится в «сработала».

### POLICY-CHANGE-3 · гибрид флага строки
- **Где:** `fsbooks/application/ingest_card.py::_line_decision`
- **Сейчас:** `flag = card.flag OR decide_line.flag`; `priority = calc.priority`; `reasons = card.reasons если card.flag`. Characterization `test_equivalent_to_app_db` пройдена (на текущих фикстурах).
- **Причина:** ноутбук ставит `flag=True, reasons=["смазанный снимок"]`, conf/disag — в норме. `decide_line` без `blur` не видит причину. ИЛИ сохраняет флаг.
- **Тест:** `test_card_flag_preserved_when_blur_unknown`.

### POLICY-CHANGE-4 · флаг записи/человека — use-case, не репозиторий
- **Где:** `fsbooks/application/ingest_card.py` + `domain/card.py::Record.flag/Person2.flag`
- **Сейчас:** `Record.flag` / `Person2.flag` вычисляет **use-case** (он видит `line_decisions`); репо пишет `1 if flag else 0`.
- **Причина:** репо не знает `line_decisions`; «эвристика в репо» давала неверные флаги.
- **Тест:** `test_equivalent_to_app_db[v21_ok_simple]` (records.flag == 1).

### POLICY-CHANGE-5 · FS-BUG-014 (фикс в 3b)
- **Где:** `fsbooks/application/download_book.py` (создаётся в 3b)
- **Сейчас:** characterization `test_fs_bug_014_manifest_vs_message` фиксирует `"0/3"`.
- **План:** 3b обновит `m` в одном месте (без snapshot). Characterization обновится — `"3/3"`. Явно документируем.

---

## Что закрыто в Phase 0–3

### Phase 0 (12 char-тестов app/*)
- `tests/unit/*` (normalize, links, filenames, ranges, parse_model_json) — 32 шт
- `tests/integration/test_ingest.py` — 6 шт
- `tests/integration/test_search.py` — 7 шт
- `tests/integration/test_review.py` — 4 шт
- `tests/integration/test_sync_from_disk.py` — 3 шт

### Phase 1 (domain/* — 4 модуля, 62 теста)
- `fsbooks/domain/{normalization,search_query,card,review_policy}.py` — 100 %
- `tests/domain/*` — 62 шт

### Phase 2 (infra + application + фасады, ~140 тестов)
- `fsbooks/infra/db/*` — connection/schema/migrations/repositories/repositories_v21
- `fsbooks/application/*` — ingest_card, rebuild_db, review, search
- `fsbooks/infra/{search,storage}/*` — ram_index, manifest
- `fsbooks/ports/*` — connection, repositories, repositories_v21, search, storage
- Фасады: `app/{db,search,review}.py` (Phase 2e)
- `tests/{unit,integration,application}/*` — все зелёные; characterization через фасады = контракт fsbooks

### Phase 3a (prepare_pages)
- `fsbooks/application/prepare_pages.py` — 100 %
- `fsbooks/infra/storage/manifest.py`
- `app/prepare.py` → фасад

### Phase 3-char-download (17 тестов app/downloader.py::DownloadJob)
- 16 — покрывают всё поведение на FakeFSClient
- 1 — FS-BUG-014 (документирует баг)

---

## Бэклог (после Phase 3)

- **Phase 3b**: `ports/fs.py` + `infra/fs/` + `application/download_book.py` + фасад + фикс FS-BUG-014.
- **Phase 3c**: `ports/ocr.py` + `infra/ai/gateway_http.py` + `application/index_book.py` + фасад.
- **Phase 4**: Kaggle v3 — пакет `fsbooks_kaggle` (PLAN.md §3.1–3.5), туннель, cache по sha256, durable queue.
- **Phase 5**: приёмка, доки, новые TASKS_5.

---

## Из TASKS_3 — что осталось в бэклоге

См. TASKS_3.md §«Карта работ — бэклог». Ничего не потеряно.

---

## Phase 4a1–4a3 · заметки

### KW-FUTURE-1 · FastAPI `@app.on_event("startup")` deprecated
- **Где:** `fsbooks_kaggle/services/reader.py`, `structurer.py`, `gateway/app.py`
- **Поведение:** работает, но FastAPI выдаёт `DeprecationWarning` — рекомендуют `lifespan`.
- **План:** переехать на `lifespan` в Phase 3d (когда `main.py` → `presentation/api/`) — единым паттерном для всех FastAPI-приложений (и `main.py`, и kaggle-сервисы).
- **Сейчас:** warnings, не блокеры.

### KW-FUTURE-2 · Starlette TestClient warning про `httpx2`
- **Где:** `starlette.testclient` (внешняя зависимость)
- **Поведение:** `StarletteDeprecationWarning: Using httpx with starlette.testclient is deprecated; install httpx2 instead.`
- **План:** никаких действий. `httpx` (0.28) работает. Это опечатка/будущий апдейт Starlette, не наш код. `TASKS_4.md` — запись только для истории.

### KW-FUTURE-3 · reader/structurer characterization не покрывает ML
- **Где:** `services/reader.py` (32 %), `services/structurer.py` (33 %)
- **Что не покрыто:** `ReaderA` (torch), `ReaderB` (manuscript-ocr), `init_engine` (vllm), `_generate` (vllm). Всё — smoke на Kaggle.
- **Почему так:** characterization держит **контракт HTTP** (`/read`, `/structure`, `/health`) — этого достаточно, чтобы Phase 4b/4c (cache/queue) перестраивались без регрессий. ML-часть проверяется **твоим** прогоном smoke.

---

---

## Phase 4b · кэш по sha256

- **Где:** `fsbooks_kaggle/gateway/cache.py` + патч `gateway/app.py`.
- **Что:**
  - `ShaCache` — файлы `<cache>/<sha[:2]>/<sha>.json` (двухуровневое шардирование).
  - `GET /ocr`, `POST /ocr/batch`: `sha256(image_b64)` -> cache.get -> hit: мгновенный ответ (GPU не трогаем); miss: `pipeline` -> cache.put.
  - `force: bool` в `OcrIn`/`BatchIn` — обход кэша (переиндексация).
  - `image_sha256` в карточке v3 (`schema_version="3"`).
  - `GET /cache/stats` — `entries`, `size_bytes`, `dir`.
  - `POST /cache/clear` — X-API-Key.
  - `STATS["cache_hits"]` в `/health`.
  - Cache-hit перезаписывает `<out>/<sub>/<page>.json` (для UI), но НЕ пишет `pages.jsonl`/`metrics.jsonl` (иначе повторные вызовы считались бы заново).
  - `page_id`/`book` при cache-hit — из запроса (cache хранит данные, адресация — параметр).
- **Тесты:** `tests/kaggle/test_cache.py` (9) + `test_gateway_cache.py` (10).
- **Известная проблема (починено в Phase 4e):** cache возвращал старые карточки после правок `reader`/`structurer` -> `cmd_pilot` теперь передаёт `force=True`.

## Phase 4c · durable audit-trail jobs

- **Где:** `fsbooks_kaggle/gateway/queue.py` + патч `app.py`.
- **Что:**
  - `JobsDB` (SQLite `/kaggle/working/queue.db`, таблица `jobs`).
  - `/ocr` и `/ocr/batch` пишут: `queued` → `running` → `done`/`error`.
  - Cache-hit тоже создаёт `done`-job (аудит «карточка была»).
  - `GET /jobs` — список (status, limit), `stats` — счётчики.
  - `POST /jobs/requeue` — {id} или {all_errors}, X-API-Key.
  - `POST /jobs/clear` — очистить (опционально, если нужно).
  - `/health` — `jobs.stats`.
  - На старте `_JOBS.recover_running()`: `running` → `error`,
    `error='crashed (session ended)'` — честная картина умерших.
- **Что НЕ в 4c:** фоновый worker, тянущий из `queued`
  (auto-requeue после рестарта) — **4c2** в бэклоге. Причина:
  fs_books **уже** имеет `IndexJob.retries` + `checkpoint
  index/*.json` — второй safety net PLAN.md §3.3. Worker плодит
  race conditions и требует отдельного проектирования.
- **Тесты:** `tests/kaggle/test_jobs_db.py` (12) +
  `test_gateway_jobs.py` (10).

---

## Phase 4d · Kaggle smoke passed (2026-11-05)

**Первый живой smoke на Kaggle T4×2 прошёл**:

| Компонент | Результат |
|---|---|
| `reader` | `ok: true`, `load_s: 11.8`, `reader_b: true` (CRNN + manuscript-ocr) |
| `vlm` | `ok: true`, **`cyankiwi/Qwen3-VL-8B-Instruct-AWQ-4bit`**, `tok_per_s: 14.5`, `image_req_ok: true`, `load_s: 128.8` |

### TECH.md §4.1 опровергнут практикой

**Было:** «vLLM × Qwen3-VL × Turing — not planned, GGUF+llama.cpp».

**Стало:** vLLM 0.10+ **подтянул Triton-ядра для Turing** (`qwen_vl_triton_warmup.py`), FlashInfer сделал graceful fallback. **8B-AWQ взлетел на T4** с `enforce_eager=True`, `max_model_len=8192`, `gpu_memory_utilization=0.9`, KV-cache 3.26 GiB (concurrency 2.89x). Это **лучше GGUF+llama.cpp** (нативная интеграция с HF + structured output).

### Что исправлено в репо (phase4d)

| # | Где | Что |
|---|---|---|
| 1 | `reader.py::ReaderA` | symbols.txt: KALDI-парсер через `rsplit(" ", 1)` (пробел — легитимный символ) |
| 2 | `reader.py::load_models` | `_ensure_crnn_weights`: автоскачивание `best_model.pt` + `symbols.txt` + `model_config.json` при отсутствии |
| 3 | `structurer.py::_chat` | `LLM.chat()` в vLLM 0.10+ возвращает `list[RequestOutput]` → нормализация `out[0]` |
| 4 | `structurer.py::smoke/_generate` | `.outputs[0]` вместо `.outputs[0].outputs[0]` (vLLM 0.10 API) |
| 5 | `kaggle_htr_v3.ipynb` | `sys.path.insert('/kaggle/working/pkg')` в config-ячейке (pip install -e не обновляет sys.path) |

### Известные ограничения (не критично)

- **`smoke_reader.n_lines: 1`** на синтетике (3 полосы). HPP слил строки. На реальных страницах EAST даст нормальную сегментацию.
- **`vram_gb: 0.09` / `0.0`** в smoke — `torch.cuda.max_memory_allocated()` в main-процессе не видит EngineCore subprocess. Косметический баг.
- **FlashInfer warning** (`compute capability 7.5`) — vLLM сделал fallback, всё работает. `VLLM_USE_FLASHINFER_SAMPLER=0` уберёт.

### Что осталось проверить (следующая сессия)

- **serve + pilot** на реальных страницах (нужен Dataset со страницами из fs_books).
- **`/ocr` end-to-end**: reader → VLM → assemble → checkpoint.
- **cache + queue** на живой сессии: force-переиндексация, `/jobs`.

### Что НЕ нужно больше

- **GGUF + llama.cpp** — отпадает. vLLM+Turing работает с Qwen3-VL.
- **Каскад на GLM-4.1V** — пока не нужен; 8B справляется. Если качество не хватит — вернёмся.
- **Fallback на 4B** — пока не нужен.
---

## Phase 4e · Фиксация Kaggle-сессии 2026-11-05

**Итог:** E2E на реальной рукописи (метрическая книга 1863, FamilySearch).
Страница: 25 строк HTR → **7 записей**, **7 persons** с именами
(«Косьма Марфа Головцвъ», «Петро Слободь», «Марина Илiя»).

### Новые баги

| ID | Суть | Фикс |
|---|---|---|
| **FS-BUG-015** | `_walk_fragments`: `RecursionError` по backrefs (Line.parent→Block→Page) | `seen` (id-set) + `max_depth=64` |
| **FS-BUG-016** | `_walk_fragments`: `text`/`polygon` на разных уровнях → 0 фрагментов | `parent_poly` — наследование polygon с Line к TextSpan |
| **FS-BUG-017** | CRNN плох на FamilySearch; TRBA лучше (Iюль, Ѳеофиль, Гоаннъ) | swap A↔B в `do_read`, `prefer_reader_b=true` |
| **FS-BUG-018** | `hpp_lines`: `thr=0.06*peak` → 1 сплошная полоса | adaptive + морфология + split-by-columns + `min_h=25` |

### vLLM 0.33 API

- `LLM.chat()` → `[[RequestOutput]]` (вложенные списки) → `while isinstance(out, list): out = out[0]`.
- `.outputs[0]` — это `CompletionOutput`, не `RequestOutput`.
- Фикс: `.outputs[0].text`, `.outputs[0].token_ids`.

### Kaggle Persistence

- `pip install --user` + `PYTHONUSERBASE=/kaggle/working/pylibs` → пакеты в `pylibs/lib/pythonX.Y/site-packages/`.
- `sys.path.insert` не наследуется subprocess → нужен `PYTHONPATH`.
- `config.py::_ensure_user_site()` + `deploy/runner.py::build_env()` — оба находят pylibs.

### Cache

- Cache возвращал старые карточки после правок.
- `cmd_pilot` → `force=True`.
- Вручную: `POST /cache/clear` (X-API-Key).

### Работает на Kaggle T4×2

- Reader A (CRNN): 247 классов, cuda, 43 MB.
- Reader B (EAST+TRBA): 329 фрагментов → 25 строк.
- VLM Qwen3-VL-8B-AWQ: `ok:true`, `tok_per_s 14.5`, ~42 с/страница.
- Gateway: cache + queue + jobs + `/health`.
- Assemble v3: `schema_version: "3"`.
- **TECH.md §4.1 опровергнут** — Qwen3-VL работает на Turing.
- **E2E**: 7 записей из 3 страниц.

### Открытая задача

**HTR-QUALITY-001** — CRNN (Transkribus) плохо читает FamilySearch:
`avg_conf 0.67`, «Греодив мисяцъ» вместо «четвер мѣсяцъ». Fine-tune CRNN
на 50–100 строках — главный рычаг следующего круга (TECH.md §7).

### Бэклог (TASKS_5)

- phase3d: `main.py` → `presentation/api/*`
- phase4d: named cloudflare tunnel
- phase4c2: auto-requeue worker
- HTR-QUALITY-001: fine-tune CRNN
- K-QUALITY-003: deskew/Sauvola
- K-QUALITY-004: кросс-страничные записи

---

## Phase 5 · Внешний аудит (2026-11-05)

Аудит: REVIEW_2026-11-05.md (234 строки). Исправлено в 5a/5b/5c:

| ID | Где | Суть | Фикс |
|---|---|---|---|
| FS-BUG-019 (критич.) | gateway/assemble.py:96 | duration_s = round(t0,1), t0=time.time() → эпоха ~1.79e9 | round(time.time()-t0, 1) |
| FS-BUG-020 (выс.) | structurer.py:212 | fallback _generate .outputs[0].outputs[0].text (vLLM ≤0.9) | .outputs[0].text везде |
| FS-BUG-021 (выс.) | download_book.py:211 | SeriesBan → sleep(720) глыбой | self.stop.wait(timeout=...) |
| FS-BUG-022 (сред.) | download_book.py:212 | After-ban без min_bytes | if len(data) < min_bytes: raise |
| FS-BUG-023 (выс.) | reader_logic.py:196 | hpp_lines adaptiveThreshold(255-g, C=+15) инвертировал фон | BINARY_INV на g |
| FS-BUG-024 (низк.) | reader.py:451 | F821: Path не импортирован | from pathlib import Path |

### Оптимизации (аудит)
- OPT-001 (85×): инкрементальная пересборка по mtime+size.
- OPT-002 (−42 %): multi-VALUES INSERT + RETURNING.
- OPT-003 (~100–300 мс): Session keep-alive.
- OPT-009 (1.3×): батчинг transcribe + один probs.cpu().numpy().
- OPT-007 (300 мс): RLock на транзакцию.

### PASS 2 (стенд)
- Reader C: Kansallisarkisto/cyrillic-large-handwritten (CER 4.06 %, 2.44 ГБ).
- VLM: Qwen3-VL-4B-Instruct (~2× быстрее).
- Deskew обязателен.
- Sauvola вредит CRNN (97.7 %).
- Upscale — без выигрыша.

---

## Phase 5f · Первый локальный HTR-замер (2026-11-05, RUKOPYS)

| Модель | CER mean | CER median | с/строка (CPU) |
|---|---|---|---|
| CRNN (achimrabus) | 0.2763 | 0.2500 | 0.12 |
| TrOCR (Kansallisarkisto) | 0.6325 (5 строк) | 0.5814 | 46 |

**Выводы:**
- RUKOPYS — плохой домен: украинский + современный почерк, обе модели обучены на исторической кириллице.
- TrOCR на RUKOPYS ХУЖЕ CRNN (63 % vs 28 %) — авторегрессия галлюцинирует на «чужом» алфавите.
- TrOCR ~400× медленнее CRNN на CPU (0.5–1 с/строка на T4 vs 0.05 с).
- **Цифры RUKOPYS НЕ говорят, какая модель лучше для FamilySearch.** Нужен Digital Peter (историческая русская кириллица) + реальные сканы.

**Следующий шаг** — Kaggle ench_kaggle.py: CRNN / Kansallisarkisto / TRBA / PP-OCRv6 на Digital Peter test-74 (982 MB, качается внутри Kaggle) + RUKOPYS held-out (train[100:150]). Два CER (diplomatic + normalized), bootstrap CI.

## Phase 5f · Локальный HTR (RUKOPYS, 2026-11-05)

| Модель | CER mean | CER median | с/стр (CPU) |
|---|---|---|---|
| CRNN | 0.2763 | 0.2500 | 0.12 |
| TrOCR | 0.6325 | 0.5814 | 46 |

RUKOPYS — украинский, вне домена обеих моделей. Цифры НЕ сравнивают модели. Нужен Digital Peter на Kaggle.
---

## Phase 6 · Этап 1: внешний аудит + массовые фиксы (2026-11-07)

Полный отчёт: **[REPORT_STAGE1_AUDIT.md](REPORT_STAGE1_AUDIT.md)**.
Найдено 43 проблемы, исправлено 30. Тесты: 468 → **487 passed**
(+19 регрессионных в `tests/regression/test_stage1_fixes.py`).

### Исправлено (ключевое)

| ID | Где | Суть |
|---|---|---|
| FIX-1 | ram_index.py + app/main.py×7 | `SEARCH.dirty = True` → AttributeError → 500 ПОСЛЕ успешного действия (5 эндпоинтов); on_finish глушился → устаревший поиск (регрессия FS-BUG-002) |
| FIX-2 | review_policy.py:114 | POLICY-CHANGE-2 ИСПОЛНЕН: инвертированное условие page-ревью при провале VLM (страницы молча терялись) |
| FIX-3/4 | index_book.py | run() crash-proof (state=error вместо вечного running) + ретрай BadJSON с полными параметрами |
| FIX-5 | connection.py | rollback при BaseException (KI/SystemExit) — раньше «хвост» коммитился чужим execute() |
| FIX-8 | rebuild_db.py | фантомные книги удаляются каскадом (11 таблиц) |
| K-BUG-1 | gateway/app.py | per-item deadline в /ocr/batch (раньше VLM тихо отваливался после ~75-й страницы батча) |
| K-BUG-2 | gateway/app.py + cache.py | составной ключ кэша sha×mode×doc_type×profile (раньше смена промпта/режима возвращала СТАРУЮ карточку) |
| K-RACE-1 | gateway + cache | уникальные tmp-имена (конкурентная запись портила JSON) |
| K-BUG-3 | gateway | /jobs без card_json + лимит ≤1000 (утечка транскрипций через публичный туннель) |
| K-BUG-4 | reader/structurer | crash-proof startup-потоков (30-мин stall спавна) |
| K-BUG-5/6/7/9/14 | cli/config/gateway | чанки пилота, min_line_h=25, лок init_env, санитизация sub, reset_vlm_cache |
| FIX-9/10/11/12 | app/main.py | stop→prepare_book, атомарный start_if_free, clamp logs/tail, толерантный fs/check |
| PERF-1 | search.py | FTS limit max(200, max_results×3): на 400-стр. книге находилось 32 стр. вместо 241 (замер) |
| OPT-003 | fs/http.py + gateway_http.py | requests.Session keep-alive (~2–6 мин на книгу FamilySearch) |
| B-BUG-4/5/6/11 | bench/ | метрики CER: пустой ref ≠ 0.0, падение ≠ 1.0, пустые списки, source_lines GT |

### Замеры (bench/results/stage1_bench.json)

- FTS: −209 потерянных страниц на частотном слове (400-стр. книга).
- Полная пересборка 200 стр. = 0.17 с → **OPT-001 приоритет понижен**
  (оценка аудита «минуты» не подтвердилась замером).

### Отложено (Этап 2 / бэклог) — см. REPORT_STAGE1_AUDIT.md §5

VLM-батчинг (~2.5–3× пропускной способности — главный рычаг Kaggle),
батчинг transcribe CRNN (OPT-009), in-flight дедуп sha, /api/state-кэш,
JobsDB card_json при cache-hit, ruff-долг (~360, 276 автофиксабельно),
mypy-долг (92), FastAPI lifespan.