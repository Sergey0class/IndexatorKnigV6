"""Домен: чистая логика без внешних зависимостей.

Правило слоёв (PLAN.md §2.1): этот пакет не импортирует app.*, fsbooks.infra.*,
fsbooks.application.*, fsbooks.presentation.*, а также fastapi/sqlite3/requests.
Проверяется тестом tests/domain/test_normalization.py::test_domain_layer_isolation.
"""