# HANDOFF · ЭТАП 2 — архитектура стенда тестирования HTR/VLM

Памятка для следующей сессии: всё, что нужно помнить о проекте и
требованиях пользователя к Этапу 2. Этап 1 (аудит+фиксы) завершён,
код НЕ трогаем на Этапе 2 (кроме лёгких тестов — они разрешены).

## Требования пользователя (дословный смысл)

1. **Этап 2 — БЕЗ написания кода продукта**: создаётся архитектура
   будущего стенда для тестирования анализа рукописей.
2. **Датасеты:** несколько; НА ОДИН ДАТАСЕТ — не более **100 листов**
   для анализа, в крайнем случае **200**.
3. **Технологии выбирать по источникам 2026 года:** Reddit, GitHub,
   русско-сообщества ИИ-аналитиков, Хабр. Тема: **АНАЛИЗ РУССКИХ
   СКОРОПИСЕЙ — метрические книги, исповедные ведомости, ревизские сказки**.
4. **Железо:** анализ НЕ локально, на **Kaggle, 2×T4** (Turing, compute
   capability 7.5, vLLM работает — TECH.md §4.1 опровергнут на практике:
   Qwen3-VL-8B-AWQ поднимается, 14.5 tok/s, ~42 с/страница).
5. **Тяжёлые веса НЕ скачивать на этом этапе** — их будут ставить другие
   ИИ, когда архитектура стенда будет создана.
6. **Легковесные тесты разрешены** (код на этом этапе можно).
7. **Итог Этапа 2:** оптимальная схема тестового стенда, на котором
   можно обкатать и выбрать лучшие технологии.

## Контекст проекта (после Этапа 1)

- Репо: `/home/z/my-project/repo` (извлечён из repomix, git-базлайн
  закоммичен). Отчёт Этапа 1: `REPORT_STAGE1_AUDIT.md`.
- Существующий Kaggle-конвейер v3: `fsbooks_kaggle/` — reader
  (CRNN achimrabus + EAST+TRBA manuscript-ocr, GPU 1) + structurer
  (Qwen3-VL-8B-AWQ через vLLM, GPU 0) + gateway (FastAPI, cache по
  составному ключу sha×mode×doc_type×profile [исправлено], durable
  jobs, X-API-Key). Работает E2E: 25 строк HTR → 7 записей с ФИО
  (метрическая книга 1863, FamilySearch).
- Локально: fs_books (FastAPI) — скачивание FamilySearch → нарезка →
  индексация через туннель → SQLite+FTS5 → поиск → очередь ручной проверки.
- Открытая проблема №1: **HTR-QUALITY-001** — CRNN плохо читает
  FamilySearch (avg_conf 0.67, «Греодив мисяцъ» вместо «четвер мѣсяцъ»).
- Замер RUKOPYS (укр., чужой домен): CRNN CER 0.276, TrOCR Kansallisarkisto
  0.632 — НЕ показатель для русского архива; нужен Digital Peter.
- bench/: скрипты прогона (run_htr.py — чинить метрики уже не нужно,
  сделано на Этапе 1).

## Рекомендации внешнего ИИ (Pasted Content 1794037827569) — проверять, не копировать

- Кандидаты Reader: `Kansallisarkisto/cyrillic-large-handwritten` (P0,
  CER 4.06%, но **нормализует ѣ→е, і→и** — считать ДВА CER:
  diplomatic + normalized), Manuscript-OCR EAST+TRBA (P0, дореформенная
  письменность), Metrika PP-OCRv6 cyrillic medium/tiny (P1), текущий CRNN
  (контрольный), cyrillic-trocr (P2).
- Детекция строк отдельным этапом: RF-DETR, PP-OCRv6 Det (P0),
  PP-DocLayout_plus-L, EAST, Kraken/blla (P2). Референс-архитектура:
  nafrec (Kansallisarkisto-AI): RF-DETR → классификатор алфавита →
  TrOCR/PP-OCR → ALTO/PAGE XML.
- VLM: Qwen3.5-4B первым (P0), Qwen3-VL-4B/8B-AWQ (текущий эталон),
  Gemma 4 E4B (независимое семейство), PaddleOCR-VL (page-level),
  Qwen3.5-9B только как upper bound на маленькой выборке.
- Датасеты: **Digital Peter** (ai-forever/Peter; качать через
  `snapshot_download`, НЕ `load_dataset` — dataset scripts выпилены;
  в prepare.py репо есть битые алиасы PonomarevDA/digital_peter,
  ShTED/Peter), **YAT-19** (102 619 изображений 1834–1899, но разметка
  АВТОМАТИЧЕСКАЯ PP-OCRv6, 70–80% пригодности — псевдоразметка, НЕ gold;
  качать metadata.csv → выбрать 200–500 похожих страниц),
  **HWR200** (современный почерк, группировать по автору+тексту при
  сплитах), IDP-forms (короткие поля), School Notebooks RU, RUKOPYS
  (украинский — только для отладки архитектуры).
- Ограничение пользователя «≤100 листов на датасет» → совместимо:
  gold-тест из СВОИХ страниц FamilySearch 100–200 стр. + подвыборки
  чужих датасетов по 100 стр.
- 4 уровня тестирования: (1) Oracle HTR — готовые GT-строки без
  детекции; (2) детекция отдельно (P/R/F1/IoU/merge/split/порядок);
  (3) полный конвейер; (4) VLM-структурирование (Oracle text vs Real OCR
  text vs прямое чтение страницы).
- Метрики: CER_diplomatic + CER_normalized (отдельно!), WER, exact-line,
  точность имён/чисел/возрастов, JSON-valid %, records P/R/F1,
  hallucination rate, страниц/мин, peak VRAM, bootstrap CI по страницам.
- TrOCR: сравнить `no_repeat_ngram_size=0` vs дефолт (Polyscriptor:
  beam=4, max_length=128, повторные n-граммы подавляют кириллицу).
- Kaggle-гигиена: каждый notebook с `nvidia-smi` в начале; CRNN на CPU;
  Kansallisarkisto batch_size=1 + fp16 + inference_mode; Qwen3.5-4B
  4-bit первым; T4 = FP16 (не BF16); не ставить vLLM/SGLang ради
  «ускорения» до рабочего transformers-инференса; результаты — JSONL с
  model_id+revision, image_hash, doc/page/line id, preprocessing,
  параметрами генерации, версиями библиотек, GPU, метриками, временем,
  peak VRAM.

## Что уже отложено в Этап 2 из Этапа 1 (см. REPORT_STAGE1_AUDIT.md §5)

- VLM-батчинг `/structure/batch` + `max_num_seqs: 4` (~2.5–3×
  пропускной способности — главный рычаг).
- Батчинг transcribe CRNN (OPT-009, 2–4× чтения).
- In-flight дедуп по sha в gateway.

## Чек-лист Этапа 2

1. WebSearch: Reddit (r/LocalLLaMA, r/computervision, r/OCR), GitHub
   (trending HTR 2025–2026, nafrec, manuscript-ocr, polyscriptor),
   Хабр (PP-OCRv6, PaddleOCR-VL, vLLM бенчи 2026), Kaggle (RUKOPYS
   write-ups). Проверить КАЖДУЮ рекомендацию внешнего ИИ на первоисточник.
2. Выбрать датасеты под лимит 100/200 листов.
3. Спроектировать матрицу экспериментов (детекторы × читатели × VLM ×
   preprocessing) и 4 уровня метрик.
4. Схема ноутбуков Kaggle (00_env_audit … 07_report).
5. Легковесные тесты без тяжёлых весов (разрешены).
6. Итог: оптимальная схема стенда + что ставить первым на живых T4.