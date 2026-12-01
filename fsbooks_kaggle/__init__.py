"""fsbooks_kaggle — пакет сервисов Kaggle (HTR + Qwen3-VL) v4.

Раскладка (PLAN.md §3.1):
  • config        — CFG + PROFILES (правит пользователь);
  • services/*    — Reader v4 (GPU 1: Surya 0.13.1 + TrOCR-cyr, reader_surya)
                    и legacy Reader v3 (CRNN+TRBA, reader); Structurer (GPU 0);
  • gateway/*     — сборка карточки v3 + /ocr + /health (+ cache/queue — 4b/4c);
  • deploy/*      — spawn/healthwait/stop (runner), smoke, tunnel;
  • cli           — python -m fsbooks_kaggle {serve|pilot|smoke|stop}.

Зависимости:
  • чистый Python: config, *_logic, assemble — тестируются локально;
  • тяжёлые (torch, surya-ocr, transformers, vllm, cv2) — импортируются
    ЛЕНИВО, только при первом использовании.

Версионирование: при обновлении — bumped VERSION + запушен новый Kaggle Dataset.
"""
VERSION = "6.3.3"