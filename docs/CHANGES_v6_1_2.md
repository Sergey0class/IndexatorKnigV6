# CHANGES v6.1.2 — K-DISK: устранение ENOSPC (квота /kaggle/working)

Дата: 2026-11-14. База: fsbooks-backend **v6.1.1** (849 тестов). Результат:
**882 passed / 0 failed** (+23 теста контракта K-DISK в
`tests/kaggle/test_models_local.py`, +4 контракта билдеров в
`tests/v61/test_v612_builders.py`, +5 регрессии билдеров в
`tests/kaggle/test_builders_v612.py`, +1 guard порядка ячеек в
`tests/v61/test_v61_notebook.py`). Кэш-ключ карточек: **v9 без изменений**
(качество распознавания не менялось ни на строчку). Версия пакета:
6.1.1 → **6.1.2** (`VERSION` в `__init__.py` и `/health` шлюза).

Инцидент: при чистой установке v6.1.1 на Kaggle `[Errno 28] No space left
on device` — скачивание cloudflared упало, потому что pip-стек (pylibs
~5 ГБ + rfdetr_env ~2,5 ГБ) и HF-кэш моделей (~11 ГБ) целиком жили в
`/kaggle/working` (квота ~20 ГБ): 19,5 из 20 ГБ занято до первого
запроса, любое письмо поверх — ENOSPC.

Решение (K-DISK): тяжёлые СТАТИЧНЫЕ артефакты — в приватные Kaggle
Datasets (лимит 200 ГБ), тяжёлый РАНТАЙМ — в `/kaggle/tmp` (диск сессии,
не сохраняется, не квотируется в working), в `/kaggle/working` — только
лёгкое (< 1 ГБ: pkg, cfg, БД, кэш карточек, логи, out).

Фикс-2 (вечер 2026-11-14, отчёт пользователя «ModuleNotFoundError:
No module named 'fsbooks_kaggle'» в ячейке конфига): ячейка была
выполнена раньше `%%writefile`-блока раздела 2 (выборочный запуск или
Run All, оборванный на установке). Порядок ячеек в ноутбуке не менялся
(он идентичен v6.1.1), но криптичная ошибка заменена честной
инструкцией: ячейки конфига/smoke/запуска теперь проверяют наличие
`/kaggle/working/pkg/fsbooks_kaggle/__init__.py` (и `_sites` для
smoke/запуска — рестарт сессии чистит `/kaggle/tmp`) и падают
`SystemExit`-ом с указанием «выполни раздел 2 или Run All с верхней
ячейки». Регрессионный тест:
`tests/v61/test_v61_notebook.py::test_cells_guard_out_of_order`;
строка в таблице диагностики README-kaggle.md.

## Правила K-DISK (закреплены тестами)

| # | Правило | Тест |
|---|---|---|
| K-DISK-1 | Полный фолбэк: датасет не приаттачен / repo_id нет в манифесте / каталог пуст → резолвер возвращает исходный repo_id, загрузчик качает с HF-hub как в v6.1.1 | `test_models_local.py` (нет датасета; нет записи; пустой каталог; 0-байт файл) |
| K-DISK-2 | Манифест ищется по env `FSBOOKS_ASSETS` (абсолютный путь) → иначе `/kaggle/input/*/manifest.json` с полем `dataset == "fsbooks-assets"` | `test_models_local.py` (env-путь; автопоиск по маркеру; битый JSON глотается) |
| K-DISK-3 | Каталоги датасета read-only: резолвер только читает, ничего не пишет в `/kaggle/input` | контракт функций (возврат Path, отсутствие записывающих вызовов) |

## Изменения по файлам

### Новый `fsbooks_kaggle/deploy/models_local.py` (24-й модуль пакета)

Резолвер repo_id → локальный каталог датасета `fsbooks-assets`:
`find_assets_root()` (K-DISK-2), `assets_manifest()`, `local_model_dir()`,
`resolve_model()`, `local_surya_det()`, `local_rfdetr_pth()`,
`local_cloudflared()`, `assets_summary()` (строка для логов/вывода ячейки
установки). Каталог возвращается ТОЛЬКО если существует и непуст — иначе
фолбэк HF (K-DISK-1). Имена локальных каталогов сохраняют подстроки
«qwen3-vl»/«awq» — на них завязаны `_is_awq`/`_is_qwen3_vl` structurer'а
и фильтрация AWQ на sm<80.

Подтверждено по исходникам (в песочнице): transformers `from_pretrained`
и vLLM `LLM(model=…)` нативно принимают локальный каталог со снапшотом;
surya 0.13.1 `DetectionPredictor(checkpoint=…)` — S3DownloaderMixin
пропускает не-s3 пути в `from_pretrained` без сети; rfdetr 1.9.4
`pretrain_weights` принимает локальный `.pth`.

### `config.py`: `runtime_dir()` + FSBOOKS_RUNTIME

Новая функция `runtime_dir()`: корень тяжёлого рантайма (pylibs/,
rfdetr_env/, hf_cache/) из env `FSBOOKS_RUNTIME`, по умолчанию =
`work_dir()` (обратная совместимость: без env поведение ровно v6.1.1,
все существующие тесты с FSBOOKS_KAGGLE_WORK продолжают работать).
`_ensure_user_site()` собран по `runtime_dir()`.

### `deploy/runner.py`: pylibs из RUNTIME

`service_pythonpath()` и поиск site-packages — из `runtime_dir()`; в env
сервисов добавлен `HF_HOME` в runtime (кэш не в working).

### `services/reader_kansa.py`: модели из датасета

kansa и TrOCR-кросс — через `resolve_model()`; чекпоинт surya-детектора —
`local_surya_det()` в `DetectionPredictor(checkpoint=…)`; пути RFDETR —
в runtime. Пустой каталог датасета → честный фолбэк HF (K-DISK-1).

### `services/rfdetr_worker.py`: env RFDETR_LOCAL_PTH

Воркер второго детектора принимает путь к `.pth` из env
`RFDETR_LOCAL_PTH` (пускается ридером из `local_rfdetr_pth()`), фолбэк —
прежнее поведение с загрузкой с HF.

### `services/structurer.py`: лестница VLM из датасета

`_llm_kwargs()` резолвит каждый кандидат лестницы (8B-AWQ → 4B-AWQ →
Qwen3-VL-4B → Qwen3-VL-2B) через `resolve_model()`; guard кэша
`vllm_ok.json` дополнительно проверяет, что путь модели существует
(мёртвый путь из прошлой сессии — не «ок»).

### `gateway/app.py`: VERSION 6.1.2

Версия в `/health` синхронизирована с пакетом.

### `kaggle/kaggle_htr_v6.ipynb` (42 ячейки, +1 writefile models_local)

* ячейка 1b «Установка»: `RUNTIME=/kaggle/tmp`, `FSBOOKS_RUNTIME`,
  `HF_HOME` в transient-кэш; wheels-датасет `fsbooks-wheels`
  (автопоиск по маркеру `fsbooks-wheels.json`) → `pip --no-index
  --find-links` offline (~3–5 мин); без датасета — PyPI как раньше;
  в конце — сводка `assets_summary()` (что нашлось в fsbooks-assets);
* ячейка запуска: `FSBOOKS_RUNTIME` + `HF_HOME` явно в `env_base`
  сервисов (согласованы с ядром даже после рестарта без ячейки 1b);
  cloudflared — из датасета `fsbooks-assets` (копия в /kaggle/tmp,
  chmod +x), фолбэк — скачивание тоже в /kaggle/tmp, НЕ в working;
* шапка ноутбука: K-DISK-блок с раскладкой диска.

### Новые билдер-ноутбуки (поставка kaggle-pkg, копия в download/)

* `fsbooks_build_models_v612.ipynb` — собирает датасет `fsbooks-assets`:
  kansa-large, TrOCR-cyrillic, Qwen3-VL-4B/2B (fp16, T4-лестница),
  surya-детектор text_detection/2025_02_28 (по manifest с
  models.datalab.to), rfdetr_text_seg_model_202510.pth, cloudflared,
  `manifest.json` + валидация каждой записи. AWQ (cyankiwi 8B/4B) —
  опционально `INCLUDE_AWQ = True` (sm80+; на Kaggle таких GPU нет);
* `fsbooks_build_wheels_v612.ipynb` — собирает датасет `fsbooks-wheels`:
  `pip download` полного графа pylibs-стека и rfdetr_env (те же пины,
  что в ячейке 1b), маркер `fsbooks-wheels.json`, MUST-валидация
  ключевых пакетов (vllm/torch/transformers×2/surya/rfdetr/timm…).

Контракт «билдеры ↔ рабочий ноутбук» зафиксирован тестами
(`test_v612_builders.py`): манифест билдера покрывает fp16-хвост
лестницы VLM + kansa + TrOCR; мок-датасет по манифесту резолвится
`models_local` полностью; каждая pip-спека установочной ячейки скачана
билдером wheels (иначе `--no-index` упал бы «No matching distribution»).

## Что НЕ менялось

Распознавание (ридер, VLM-промпты, фильтры, геометрия), контракт `/ocr`,
кэш-ключ v9, БД, профили, бекенд fs_books. Датасеты — ускорение и
разгрузка квоты: без них конвейер работает как v6.1.1 (PyPI + HF-кэш в
/kaggle/tmp вместо /kaggle/working).

## Квоты Kaggle после v6.1.2

| Место | Было (v6.1.1) | Стало (v6.1.2) |
|---|---|---|
| `/kaggle/working` (квота ~20 ГБ, сохраняется) | ~19,5 ГБ | < 1 ГБ (pkg, cfg, БД, кэш, логи, out) |
| `/kaggle/tmp` (диск сессии, не сохраняется) | — | pylibs ~5 ГБ + rfdetr_env ~2,5 ГБ + hf_cache (фолбэк) |
| Private datasets (лимит 200 ГБ) | — | fsbooks-assets ~16,5 ГБ + fsbooks-wheels ~7 ГБ |
