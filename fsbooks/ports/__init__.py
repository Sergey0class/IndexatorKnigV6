"""Порты: Protocol-интерфейсы между domain/application и infra.

Правило слоёв (PLAN.md §2.1): application зависит ТОЛЬКО от ports, не от infra.
Проверяется контрактными тестами (tests/contract/*) и AST-тестами импортов.
"""