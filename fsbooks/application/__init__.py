"""Application: use-cases, оркестрация ports и domain.

Правило слоёв (PLAN.md §2.1):
  • application импортирует domain и ports, но НЕ infra;
  • репозитории и соединение передаются из composition root;
  • use-case сам открывает conn.transaction() — атомарность одна на вызов.
"""