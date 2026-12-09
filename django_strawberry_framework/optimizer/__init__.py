"""Optimizer subsystem - selection-driven queryset planning via ``DjangoOptimizerExtension`` (N+1 prevention).

Re-exports ``DjangoOptimizerExtension`` and the framework-wide ``logger`` declared in
``django_strawberry_framework/_logger.py``. ``OptimizationPlan`` and
``plan_optimizations`` stay internal, in ``optimizer.plans`` and ``optimizer.walker``.
"""

from django_strawberry_framework import logger

from .extension import DjangoOptimizerExtension

__all__ = ("DjangoOptimizerExtension", "logger")
