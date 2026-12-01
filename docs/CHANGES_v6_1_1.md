# CHANGES v6.1.1 — патч по итогам консервативного технического аудита v6.1.0

Дата: 2026-11-14. База: fsbooks-backend **v6.1.0** (834 теста). Результат:
**849 passed / 0 failed** (+15 регрессионных тестов v6.1.1). Кэш-ключ
карточек: v8 → **v9**. Версия пакета: 6.1.0 → **6.1.1** (в `/health` шлюза
теперь честные 6.1.1 вместо забытых 5.3.2 — BUG-06, часть про VERSION).

Основание: внешнее ревью «Консервативный технический аудит FS Books»
(2026-11-14, приоритет — качество HTR русской исторической рукописи).
Политика внедрения (решение пользователя): дообучение — нет; рисковые
эксперименты/гипотезы — нет; принимаются только исправления, которые
воспроизводятся и проверяются в песочнице на 100 %.

## Верификация ревью

Каждое утверждение аудита проверено запуском кода на подлинной базе v6.1.0
(скрипт `scripts/audit_v61/verify_review.py` в раскладке песочницы; отчёт —
`verify_results.json`). Итог: **27 из 27 проверок подтверждены** — все
13 пунктов аудита (HTR-01…07, BUG-01…06) существуют ровно в описанном виде.

| Пункт | Приоритет | Категория | Верификация в песочнице | Решение |
|---|---|---|---|---|
| HTR-01 | P0 | A | `_top_edge_angle(box_corners(bbox)) == 90.0`; кроп горизонтальной строки терял 63% контента (8323→3080 тёмных пикселей) | **исправлен** |
| BUG-01 | P0 | A | 2-чанковая сборка давала n = [1, 2, 3, 2]; дубль (book_id,page_id,rec_n) роняет вставку `sqlite3.IntegrityError` | **исправлен** |
| BUG-02 | P1 | A | `app.normalize.set_variants(...)` меняет `app.normalize.norm`, но НЕ `fsbooks.domain.normalization.norm` (используют app/db.py, repositories, search, lexicon, ingest_card) | **исправлен** |
| BUG-03 | P1 | A | функционально: -R страница с дубликатом шва (conf 0.30) → в review_queue задача ('line', 1) при том, что lines(-R) = {2} | **исправлен** |
| BUG-05 | P1 | A | `validate_records` пропускал age=True и age=12.5; `Person2(age=12.5)` → ValidationError; `Person2(age=True).age == 1` | **исправлен** |
| BUG-04 | P2 | A | статически: `_disk_busy` без `_lock`; гонка: RuntimeError «dictionary changed size during iteration» пойман на теле функции за <5000 итераций | **исправлен** |
| HTR-04 | P1 | A/C | `norm_txt("Пётръ Фёдоровъ") == 'п тр ф доров'` ('ё'→пробел); `Семья == Семя` | **отложен**: добавление ё→е в ARCHAIC может сместить пинningовую метрику (19 канон-замен) на дампах K1 — первый кандидат после прогона `test_v6_acceptance.py` на K1 |
| HTR-02 | P1 | C | контракт: профили требуют «включая ъ, ѣ, і», лейблы kansa нормализованы (ѣ→е, і→и), промпт запрещает правку | **отложен**: проверка орфографически-сохраняющей модели (crnn-ctc-russian) — отдельный GPU-пилот |
| HTR-03 | P1 | C/D | гейтинг `conf_k < 0.60` только «снизу», потолок 10 строк; num_beams 1 vs 4 — несопоставимые шкалы confidence | **отложен**: калибровка порогов и no_repeat_ngram_size — только по замерам на GT |
| HTR-05 | P2 | C | `is_latin_stamp` съедает «X», «XI», «IV», «No 15», «1863 X» | **отложен**: на K1 фильтр дал 103 срабатывания и 0,00% потери кириллицы; римские цифры месяцев — проверить на корпусе метрик |
| HTR-06 | P1 | C | retry с расширенным max_tokens только при `data is None` (частичный salvage теряет хвост); кроп чанка vs полностраничные bbox_norm | **отложен**: изменение логики повторного вызова VLM — только с замерами latency/качества на GPU |
| HTR-07 | P2 | C | encode_image перекодирует JPEG q=88 даже без ресайза; цепочка q=92→q=88→…; deskew rotate без expand | **отложен**: влияние на CER и payload мерить на реальных сканах |
| BUG-06 | P3 | C | gateway VERSION 5.3.2; reader_surya не знает cross.mode="selective" (читает conf_min вместо gate_min, conf=None сортируется как лучший); YEAR_RE без 1500-х; SETTLE_RE без ѣ/ѵ; FTS-hits привязаны к ti=0 | **отложен**, кроме синхронизации VERSION шлюза (безопасно, сделано в v6.1.1) |

## Исправления (категория A, все — с регрессионными тестами)

### 1. HTR-01 — сентинел угла верхней кромки (P0)

`fsbooks_kaggle/services/reader_kansa.py :: _top_edge_angle`

Сентинел `best = 0.0` совпадал с углом горизонтального ребра: условие
`best == 0.0` срабатывало и на «ребро ещё не найдено», и на «ребро строго
горизонтально», поэтому вертикальное ребро (90°) перезаписывало честный 0°.
Для ЛЮБОГО строго горизонтального квада — 100% боксов rfdetr
(`box_corners`), ровные строки surya, синтетика smoke() — функция
возвращала 90.0°, и `crop_line_quad` ставил строку на бок
(`rotate(90)` без `expand=True`), отрезая левую и правую части.

Фикс: `best: float | None = None`; `if best is None or abs(ang) < abs(best)`;
`return 0.0 if best is None else best`. Наклонённые квады (2°) не
изменились. Тесты: `test_v611_fixes.py` (горизонтальный бокс/квад → 0.0;
наклон 2° сохранён; кроп горизонтальной строки сохраняет ≥95% контента).

### 2. BUG-01 — перенумерация записей после слияния чанков (P0)

`fsbooks_kaggle/services/structurer.py :: _structure_locked`

`validate_records` нумерует записи ЛОКАЛЬНО для каждого чанка (n = 1..k).
После слияния двух чанков плотной страницы (> 65 строк) номера
дублировались ([1, 2, 3, 2]) и вставка в SQLite падала
(`UNIQUE constraint failed: records.book_id, records.page_id, records.rec_n`)
— транзакция ingest_card откатывалась, страница оставалась без записей,
людей и задач ревью. Тест `test_structure_locked_chunking_merges_and_dedups`
проверял только source_lines и порядок людей — дубль n не ловился.

Фикс: после сборки итогового списка записи перенумеровываются 1..N.
Тесты: `test_structure_locked_chunking_renumbers_records` (ns == [1..4] +
реальная вставка в SQLite со схемой продакшена).

### 3. BUG-02 — hot-reload нормализации через Web API (P1)

`app/main.py :: api_config_post, api_config_patch`

Эндпоинты вызывали `from .normalize import set_variants` — обновлялся
только устаревший фасад `app/normalize.py`, тогда как все активные
потребители (app/db.py, fsbooks/application/{search,lexicon,ingest_card},
fsbooks/domain/search_query, fsbooks/infra/db/repositories*) используют
`fsbooks.domain.normalization`. Правки синонимов/отключения нормализации
не действовали до рестарта или «Пересобрать базу» вопреки ответу API.

Фикс: оба эндпоинта обновляют `fsbooks.domain.normalization.set_variants`
и для совместимости — фасад. Тесты: через TestClient — сразу после
PATCH/POST правило синонима видно в domain.norm.

### 4. BUG-03 — висячие задачи ревью для дубликатов шва (P1)

`fsbooks/application/ingest_card.py :: _run`

Строка 196 гасила дубли у шва в локальную переменную `raw_lines` (и только
она писалась в lines), но построение `line_decisions` (строка 203) и
очередь ревью (строка 226) итерировали исходный `card.data.raw_lines` —
для удалённого флагового дубля возникала задача «line» на несуществующий
line_n, а decide_record учитывал флаги строки, которой нет.

Фикс: обе конструкции используют отфильтрованный `raw_lines`. Тесты:
`test_ingest_right_page_no_dangling_review_for_seam_dup` — дубликат шва
не создаёт висячую задачу, обычная флаговая строка — создаёт.

### 5. BUG-05 — валидация целочисленного возраста (P1)

`fsbooks_kaggle/services/structurer_logic.py :: validate_records`

`isinstance(val, (int, float))` пропускал bool (True → возраст 1 в
Person2) и нецелые float (12.5, NaN, inf → ValidationError на ВСЕЙ
странице при ингесте, т.к. Person2(age: int | None) в pydantic v2).

Фикс: `_int_age()` — bool и нецелые/неконечные float сбрасываются в None
(исходное число попадает в notes, чтобы рецензент видел), целочисленные
float (12.0) приводятся к int. Тесты: bool/12.5/NaN → None (+note),
12.0 → 12, выход проходит Person2 без ValidationError.

### 6. BUG-04 — блокировка JOBS в _disk_busy (P2)

`app/main.py :: _disk_busy`

Фоновый поток BookDiskWatcher вызывал `_disk_busy()`, итерирующий
`JOBS.book_jobs` без блокировки, тогда как `Jobs.start_if_free` /
`start_book_job` мутируют его под `JOBS._lock` → RuntimeError
«dictionary changed size during iteration» в потоке ватчера.

Фикс: снапшот ссылок на потоки снимается под `with JOBS._lock`.
Тесты: 3000 вызовов под одновременной регистрацией задач (без исключений);
живая задача → True, завершённая/пустая → False.

## Сопутствующее (гигиена релиза)

* `fsbooks_kaggle/gateway/app.py`: `CACHE_KEY_VERSION` v8 → **v9** —
  фикс HTR-01 меняет кропы (карточки с повёрнутыми строками невалидны),
  фикс BUG-01 — нумерацию записей плотных страниц. Старые карточки
  пересоберутся автоматически.
* `fsbooks_kaggle/gateway/app.py`: `VERSION` 5.3.2 → **6.1.1** —
  информационная строка `/health` и баннера (дисплей-логика не менялась;
  пины тестов обновлены). Остальные пункты BUG-06 (min_lines_east,
  reader_surya selective, YEAR_RE/SETTLE_RE, FTS ti=0) — отложены.
* Ноутбук `kaggle_htr_v6.ipynb` пересобран поверх v6.1.0 (принцип
  патчноута): 23 `%%writefile`-ячейки байт-идентичны файлам репозитория,
  ячейки запуска не менялись, metadata.kaggle_htr_version = 6.1.1,
  шапка дополнена разделом v6.1.1.
* Удалён мусорный артефакт `scripts/Текстовый документ.txt`.

## Что сознательно НЕ менялось (см. раздел VII аудита)

Модели и веса (cyrillic-large-handwritten, trocr-handwritten-cyrillic,
rfdetr, Qwen3-VL, surya 0.13.1); параметры декодирования (num_beams,
length_penalty, max_new_tokens, temperature); пороги уверенности
(0.60/0.85/10/0.45/0.35); геометрические пороги (det_side, min_line_h,
pad_y/pad_x, rfdetr.max_size/threshold, IOU_DEDUP, CONTAIN, deskew 0.5°,
min_angle_deg 0.15, grow 0.30, band_k 0.55); фильтры и нормализация
(classify_pencil, is_latin_stamp, canonize_page_fix, правило 'ь' и даже
'ё'→'е' в norm_txt — до проверки 19 канонизаций на дампах K1); JPEG-качество
и `expand=True` в deskew. Дообучение и экспериментальные модели — отклонены
до появления эталонных транскрипций и GPU-пилота.

## Как проверялось

1. Бейзлайн v6.1.0: **834 passed** (pytest, полная база).
2. Верификация ревью: 27/27 подтверждено (`scripts/audit_v61/`).
3. Фиксы + 15 регрессионных тестов: **849 passed / 0 failed**.
4. Ноутбук v6.1.1: 41 ячейка, 23 модульных ячейки байт-идентичны репо,
   VERSION 6.1.1, кэш v9 — проверено `tests/v61/test_v61_notebook.py`.
5. Поставка «скачал и запустил»: оба zip распакованы в чистую папку,
   тесты запущены из распаковки, `run.py` поднят, health-check отвечает.
