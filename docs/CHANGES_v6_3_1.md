# CHANGES v6.3.1 (2026-11-17)

Требование владельца после релиза v6.3.0: «телеметрию я хотел добавить
не только в kaggle прогон, но и в fsbooks-backend — чтобы после ячеек
1–5 → 5b прогнать с ней 123 листа; снимем подробные логи с ячейки 5b,
а потом с 123 листа; потом ты накатаешь на основе телеметрии патчи
качества, скорости, стабильности, оптимизации». Пробелы v6.3.0:
приёмка 5b телеметрию не писала; локальный бэкенд (IndexJob,
GatewayClient, поиск) — не писал ВООБЩЕ; экспорта локальной телеметрии
не было. Гипотезы — docs/HYPOTHESES_v6_3_1.md, архитектура —
docs/ARCHITECTURE_v6_3_1.md.

## 1. Телеметрия приёмки 5b (K-TEL-005)

fsbooks_kaggle/deploy/acceptance.py → канал acceptance_telemetry.jsonl
(каталог тот же: env TELEMETRY_DIR → /kaggle/working/logs; собирается
ячейкой 9):

- `session` — снимок конфигурации ПО /health ДО чеков (version, model,
  max_len, out_style, max_tokens, batch_wait_s, kv_budget) + бюджет
  генерации; ловит рассинхрон cfg до потери часов на прогоне;
- `check` — каждый чек (id/ok/detail) в момент вынесения;
- `page` — клиентская стена страницы (отправка→ответ, глазами
  индексатора) + records/gen_s/wait_s/cyc_s/сплиты/bad_refs/error;
- `verdict` — итог, список упавших чеков, средняя генерация.

Печать «ПРИЁМКА v6.3.1» (ACCEPTANCE_VERSION в модуле).

## 2. Локальная телеметрия (K-TEL-006..008)

Новый модуль fsbooks/infra/telemetry.py — зеркало
fsbooks_kaggle/services/telemetry.py (тот же контракт: JSONL, ротация
20 МБ → .1, глотание ошибок записи, потокобезопасность) с локальным
правилом активации: env TELEMETRY_DIR → иначе no-op ДО явного
init() из app/main.py::on_startup (data/logs/telemetry). Тесты и CLI
без приложения ничего не пишут. Контракт зеркала — тестом.

- **K-TEL-006** fsbooks/application/index_book.py →
  indexer_telemetry.jsonl: `session` (режим/конкурентность/задания/
  книги/шлюз-host), `page` (ok/dur_s/dur_vlm_s/error), `breaker`
  (срабатывание рубильника связи), `finish` (state/ok/errors/wall_s);
- **K-TEL-007** fsbooks/infra/ai/gateway_http.py →
  client_telemetry.jsonl: `submit` (async|sync|cache, job_id),
  `poll_fail` (серия неудачных опросов: fails/err), `http_error`
  (where/status/body — 530/524/401/413/…), `done` (elapsed_s),
  `health_probe` (ok/version), `fallback_sync` (404/не-JSON/не-контракт);
- **K-TEL-008** fsbooks/application/search.py → search_telemetry.jsonl:
  `search` — что искали (q/f/i/o/места/годы/fuzzy), что нашли
  (rows/hits), за сколько (elapsed_ms). Основа для калибровки
  порогов K-SRCH по реальным запросам.

## 3. Экспорт (K-TEL-009)

- app/main.py: BACKEND_VERSION = "6.3.1" (отдаётся /api/state);
  on_startup — telemetry.init + event `app_start` (версия билда — по
  присланным логам видно, чем они сняты);
- эндпоинт GET /api/telemetry/export → data/logs/telemetry_local.zip
  (все jsonl + *.log*);
- UI (таб «Логи»): кнопка «Скачать телеметрию (zip)».

## 4. Ноутбук v6.3.1

- metadata kaggle_htr_version = 6.3.1; ячейка 0 — блок релиза;
- все %%writefile синхронизированы (scripts/build_nb_v631.py,
  check_nb_pkg_sync — 0 расхождений);
- 5b — телеметрия пишется автоматически (модуль), шапка ячейки
  обновлена;
- ячейка 9 — в telemetry.zip добавлен acceptance_report.json, в
  комментарии — acceptance_telemetry.jsonl и напоминание прислать
  telemetry_local.zip из локального UI.

## 5. Версионность и совместимость

- Линия: 6.3.0 → **6.3.1**. fsbooks_kaggle VERSION, gateway VERSION,
  config_version/CONFIG_VERSION = 6.3.1;
- миграций cfg.json НЕТ (новых ключей не добавлено — телеметрия
  управляется кодом и env, как в 6.3.0);
- кэш-ключ карточек v9 НЕ менялся (модели/промпты/схема не тронуты);
- локальный бэкенд и Kaggle-ноутбук совместимы в любом порядке
  (телеметрия — наблюдатель; без каталога no-op).

## 6. Приёмка (этапы 4–6 процесса владельца)

- эмуляции: «туннель умер» (серия connection-ошибок → breaker +
  finish(error) в телеметрии), HTTP 530/401 на submit, poll_fail
  серия, fallback_sync 404, битая картинка, приёмка PASS и FAIL,
  no-op без init (прогон не пишет и не падает);
- новые тесты: 38 (unit 13 + integration 10 + application 10 +
  kaggle 5 — см. test_v631_*.py);
- полная сюита песочницы: **1083 passed / 0 failed / 19 skipped**
  (в 6.3.0 на этой же машине: 1045/0/19; 19 skip — окружение:
  K1-дампы и билдеры, на базовой линии так же);
- ruamel.yaml доустановлен в песочницу (пробел окружения, на
  существующие тесты не влиял — их раньше не было в прогоне).

## 7. План прогона владельца

1. Kaggle: ячейки 1–5 (обновлённый ноутбук v6.3.1);
2. 5b — приёмка PASS (лог: logs/acceptance_telemetry.jsonl);
3. локальный FS Books v6.3.1 → «Индексация (только новые)» — 123
   листа (логи: data/logs/telemetry/*.jsonl);
4. Kaggle ячейка 9 → telemetry.zip; локальный UI «Логи» →
   «Скачать телеметрию (zip)» → telemetry_local.zip;
5. прислать оба архива — по ним патчи скорости/качества/
   стабильности/оптимизации.
