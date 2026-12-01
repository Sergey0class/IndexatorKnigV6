# АРХИТЕКТУРА v6.3.1 — сквозная тихая телеметрия (этап 2)

Цель: по присланным владельцем логам восстановить всё, что происходило
на ячейке 5b и на прогоне 123 листов, БЕЗ обращения к живой системе.
Принцип: телеметрия — наблюдатель, не участник (контракт K-TEL v6.3.0).

## 1. Каналы (итоговая карта)

| Канал (файл) | Сторона | Модуль-писатель | События |
|---|---|---|---|
| vlm_telemetry.jsonl | Kaggle | services/structurer.py | engine_call, engine_batch, cycle, page, retry_skipped, retry_extended (без изменений, v6.3.0) |
| reader_telemetry.jsonl | Kaggle | services/reader_kansa.py | page, page_error (без изменений) |
| gateway_telemetry.jsonl | Kaggle | gateway/app.py | page, pair_gate (без изменений) |
| **acceptance_telemetry.jsonl** | Kaggle | **deploy/acceptance.py (НОВОЕ)** | session, check, page, verdict |
| **indexer_telemetry.jsonl** | локально | **application/index_book.py (НОВОЕ)** | session, page, breaker, finish |
| **client_telemetry.jsonl** | локально | **infra/ai/gateway_http.py (НОВОЕ)** | submit, poll_fail, http_error, done, health_probe, fallback_sync |
| **search_telemetry.jsonl** | локально | **application/search.py (НОВОЕ)** | search |

Kaggle-каналы пишутся в /kaggle/working/logs (как v6.3.0), локальные —
в `<data_dir>/logs/telemetry/` (data_dir из config.yaml, у владельца —
`data/`). Обе стороны собираются в zip: Kaggle — ячейка 9 ноутбука,
локально — эндпоинт `/api/telemetry/export` + кнопка в UI «Логи».

## 2. Разрешение каталога (разные правила — сознательно)

- **fsbooks_kaggle/services/telemetry.py** (Kaggle): env TELEMETRY_DIR →
  иначе /kaggle/working/logs (на Kagglie существует → телеметрия активна
  всегда). Без изменений.
- **fsbooks/infra/telemetry.py** (локальное ЗЕРКАЛО + init): env
  TELEMETRY_DIR → иначе БЕЗ инициализации no-op. Активируется вызовом
  `telemetry.init(dir)` из app/main.py::on_startup (data/logs/telemetry).
  Причина: путь данных знает только приложение (config.yaml), а модули
  fsbooks.* читают конфиг через инъекцию; тесты и CLI без init ничего
  не пишут — нулевое загрязнение.

Контракт обоих модулей идентичен: get_writer(name) → синглтон;
log(event, **fields) — append JSONL с ротацией 20 МБ → .1 (env
TELEMETRY_MAX_BYTES); любое исключение записи ГЛОТАЕТСЯ; collect_paths().
Зеркало проверяется контрактым тестом (одинаковый публичный API).

## 3. Схемы событий (новые)

### acceptance_telemetry.jsonl (5b)
- `session` {version, gateway, book, n_pages, gen_budget_s, health:
  {version, model, max_len, out_style, max_tokens, batch_wait_s,
  kv_budget}} — в начале, после A-группы;
- `check` {id, ok, detail} — КАЖДЫЙ чек в момент вынесения;
- `page` {page_id, ok, wall_s, records, gen_s, wait_s, error} —
  клиентская стена страницы (submit→ответ), из параллельного прогона;
- `verdict` {verdict, failed[], wall_s, avg_gen_s, n_checks} — итог.

### indexer_telemetry.jsonl (123 листа)
- `session` {backend_version, mode, ai_mode, concurrency, retries,
  books[], n_tasks, gateway_host} — один раз на запуск индексации;
- `page` {page_id, book, ok, dur_s, error} — по каждой странице
  (dur_s = клиентская стена от старта one() до сохранения карточки);
- `breaker` {streak, msg} — сработал рубильник связи;
- `finish` {state, ok, errors, wall_s} — итог потока.

### client_telemetry.jsonl (GatewayClient)
- `submit` {page_id, book, mode: async|sync|cache, job_id?} — отправка;
- `poll_fail` {page_id, job_id, fails, err} — неудачный опрос (туннель
  мигнул; серия видна по grows fails);
- `http_error` {page_id, where: async|poll|sync, status, body} —
  не-200 ответ (530/524/401/413/…);
- `done` {page_id, elapsed_s, mode} — результат получен;
- `health_probe` {ok, version, msg} — проверка шлюза;
- `fallback_sync` {page_id, reason} — переход на синхронный путь.

### search_telemetry.jsonl
- `search` {q, f, i, o, place, uezd, gubernia, year_from, year_to,
  text, fuzzy, elapsed_ms, rows, hits} — один на запрос; значения
  полей — как прислал UI (короткие строки, без транскрипций).

## 4. Точки внедрения (минимальные разрезы)

1. index_book.py: `_TEL.log("session"/...)` в _run_inner (старт),
   one() (успех/ошибка), _note_result (breaker), финал (_run_inner хвост).
2. gateway_http.py: health(), _ocr_async() (submit/poll_fail/done/
   http_error/fallback), ocr() sync-путь (submit/done/http_error).
3. search.py: один хук в конце do_search (обёрнут в try — тишина).
4. app/main.py: on_startup → telemetry.init(); /api/telemetry/export;
   BACKEND_VERSION в /api/state.
5. web/ (index.html+app.js): кнопка «Скачать телеметрию (zip)».
6. acceptance.py: session после A, check в _Checks.add, page в
   параллельном прогоне (таймирование вокруг fut.result), verdict в
   _finish.
7. Версии: fsbooks_kaggle VERSION/CONFIG_VERSION/config_version →
   6.3.1; gateway VERSION → 6.3.1; metadata ноутбука kaggle_htr_version
   → 6.3.1. Миграций cfg.json НЕТ (новых ключей не добавлено —
   телеметрия управляется кодом/env, как в 6.3.0).

## 5. Совместимость и безопасность

- Кэш-ключ карточек v9 НЕ меняется (модели/промпты не тронуты).
- Локальный модуль — новое имя fsbooks.infra.telemetry; импорт
  ленивый (никаких новых зависимостей; stdlib only).
- Телеметрия записи: no-op → конвейер работает как прежде; это
  проверяется прогоном всей сюиты (1055+ тестов) и новыми тестами.
- Ноутбук v6.3.1: ячейки 5b и 9 обновлены (телеметрия приёмки пишется
  автоматически; ячейка 9 добавляет acceptance_report.json в zip).
