# CHANGES v6.3.3 — патчи первого боевого прогона v6.3.2 (2026-11-20)

Источник: журнал багов владельца + инцидент-20.11.26.zip (карточки
0006–0008 Ефановки 1871) + полная телеметрия прогона (Kaggle:
gateway/reader/vlm; локально: indexer/client/ingest/app.log).

Хронология прогона (все времена локальные UTC+3):
- 09:41–09:54 скачаны Ефановка (1871) диапазон 6–35 (30 образов) и
  Ефановка (1872) 38 образов — обе с вейпоинта QPDP-G6Q [1..68],
  фильм 007437584 (всего 864);
- 09:55 индексация 136 страниц: 6-R/6-L по ~70 с;
- 10:09/10:11 7-R=756 с, 7-L=924 с (repetition loop, см. FIX-A);
- 10:13 ядро Kaggle перезапустилось → туннель умер → 8-L/8-R упали
  HTTP 530 и записались ошибками (пауза S-2 не включилась, FIX-B);
- 10:22 владелец вставил новый URL (S-3 отработал), force-прогон:
  7-L снова 696 с (каскад повторился, кэш не помог — фолбэк-карточка
  в кэш не кладётся, слава богу).

## FIX-A — скорость плотных страниц (структурировщик)

Диагноз по vlm_telemetry:
- 7-R: 18 строк HTR → генерация 2048 токенов (finish=length) — при
  норме ~400 токенов на такую страницу = repetition loop при t=0;
- retry_extended срабатывал 4 раза на 7-L (батч → соло 233 с →
  батч-половина → соло…), каждый — тот же цикл;
- гейтвей отдал фолбэк на 900-й секунде (timeout_vlm_s), VLM работал
  ещё ~20 мин впустую (последняя генерация 07:34:45 при отказе
  клиента в 07:11:53).

Правки (fsbooks_kaggle/services/structurer.py):
- `_looks_looped(text)`: ≥10 непустых строк с уникальных < 50% ИЛИ
  zlib-доля < 0.12 при длине ≥ 1500 — два независимых признака цикла;
- `_generate_records`: расширенный повтор при цикле — с
  `vlm.loop_temperature` (0.2) и инструкцией «записи не повторяй»;
  цикленный salvage не побеждает чистый ответ повтора
  (`or looped` в условии принятия) и не уходит в _OutputOverflow
  (salvage=None при цикле);
- бюджет `vlm.extended_retry_per_page=1` на страницу: счётчик
  _PG_TLS.extended_used, сброс в `_records_for_lines(depth==0)`;
  исчерпан → телеметрия retry_skipped(reason=budget) → сразу сплит;
- дедлайн `vlm.page_deadline_s=780`: `_PageDeadline` из точек
  «перед расширенным повтором / перед повтором-JSON / перед раундом
  сплита»; `_structure_locked` ловит: есть salvage-записи → ok=True
  частичный с заметкой, нет → ok=False с подсказкой «force позже»;
- `_sampling`/`_generate` приняли temperature=None-override (анти-
  цикловый повтор); фейки тестов с 4 аргументами валидны (kwargs
  передаётся только при антицикловом повторе);
- /health.effective + page_deadline_s / extended_retry_per_page /
  loop_temperature; приёмка 5b + чеки A.loop_guard / A.retry_budget /
  A.loop_temp.

Ожидание: 7-R/7-L類 страницы — 150–350 с (антицикловый повтор
срабатывает) или ~450 с худшим случаем (сплит), против 753–921 с.

## FIX-B — смерть туннеля не теряет страницы (индексатор)

Диагноз по client_telemetry/indexer_telemetry: 8-L (job 11) и 8-R
(job 12) получили серию 502/530 на poll (8 подряд, S-1 терпил),
submit-ретраи 530 → RuntimeError; `fail_streak_stop=5` при серии 2
(обе страницы в полёте, concurrency=2) → пауза не встала; карточки
ok=False записаны; finish state=stopped.

Правки (fsbooks/application/index_book.py, app/config.py):
- связная ошибка (`_is_connection_error`) → requeue задачи с
  attempt+1 (до `indexer.requeue_attempts=3`) БЕЗ карточки ошибки и
  БЕЗ счёта в errors; телеметрия page_requeued(attempt=N);
- `_note_result(False)` вызывается и при requeue → серия растёт →
  пауза включается (это и была недостающая деталь S-2);
- дефолт `fail_streak_stop` 5 → 2 (app/config.py, config.yaml.example,
  index_book.py): 2 подряд связных сбоя = туннель мёртв ≥ 24 с;
- карточка ошибки — только после исчерпания попыток; финальное
  сообщение при ошибках по-прежнему предлагает «только новые».

Сценарий прогона 20.11 с этими правками: пауза встала бы в 10:13,
волна бы дождалась нового URL (вставлен в 10:22) и добрала 8-L/8-R
автоматически.

## FIX-C — groupId из ссылки (диапазон 688 vs 68)

Диагноз по app.log: ссылка …XZJZ?groupId=M99K-XZX резолвилась в
waypoint арка QPDP-G6Q [1..68] («1871 г.»), groupId из URL вообще
не передавался в resolve_ark; list_book_images использовал RMS-группу
только при ПУСТОМ вейпоинт-контексте. Диапазон владельца применялся
к номерам раздела → «только сначала и 68 страниц».

Правки (fsbooks/infra/fs/client.py, app/main.py, download_book.py):
- `resolve_ark(..., group_id="")`: при непустом group_id + куке (не
  koha) ПЕРВОЙ пробуем `rms_group_by_ark(ark, group_id=...)`;
  точное совпадение id → mode="group" (книга = группа просмотрщика,
  688 образов); иначе — прежний порядок путей + warning в лог;
- `list_book_images`: явный group_id — приоритет над вейпоинтом арка
  (тот же фильтр точного совпадения; RMS-выбор по apid неточен —
  комментарий про фильм 007441021 сохранён);
- app/main.py: group_id передаётся в резолвер; в логе при добавлении
  книги — «книга = группа …: N образов» или «раздел арка wc=…»;
- download_book.py: ре-резолв тоже передаёт fs_group_id;
- web/app.js: подсказка диапазона показывает image_count книги.

## FIX-D — интерфейс (журнал багов п.2/п.3)

- web/app.js `renderIndexBooks`/`renderSearchBooks`: подпись включает
  pages/cards_ok/images_ok (+name/year), галочки переживают
  перерисовку (Set checked);
- app/main.py `/api/state`: при живой download-задаче images/images_ok
  = max(БД, job.count/job.n) — «скачано» видно во время задачи;
- activateTab + localStorage(TAB_STORAGE_KEY): F5 не сбрасывает вкладку.

## Тесты

Обновлены под новое поведение: test_index_circuit (requeue-волны,
порог 2), test_v632_index_pause (5 requeue / 2 волны), test_v631_tel_*
(версии, события), test_download_job / test_stage1_fixes (фейки
resolve_ark + group_id), test_structurer_service (fake_sampling +
temperature), test_v630_retpolicy (сброс бюджета), test_v621_ui
(activateTab), test_v631_tel_acceptance (новые ключи effective),
test_v620_nb_sync (ноутбук 6.3.3).

Новые: tests/kaggle/test_v633_loop_guard.py (детектор цикла, бюджет,
температура, дедлайн+salvage), tests/application/test_v633_requeue.py
(requeue/порог/дефолты конфигов), tests/unit/test_v633_resolve_group.py
(groupId → группа/откат), tests/regression/test_v633_ui.py (счётчики/
вкладка/подсказка/оверлей). Версионный инвариант —
tests/regression/test_v633_version_stamps.py (переименован из v632).

## Версии и совместимость

Все метки = 6.3.3 (fsbooks_kaggle VERSION/CONFIG_VERSION, gateway,
acceptance, app/main.py BACKEND_VERSION, metadata ноутбука; ноутбук↔
репо sync 0). Миграций БД нет; кэш-ключ карточек не менялся; новые
ключи cfg.json/config.yaml приходят дефолтами.
