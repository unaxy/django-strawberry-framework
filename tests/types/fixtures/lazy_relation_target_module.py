"""Cross-module fixture holding the target of a ``strawberry.lazy`` relation override.

Imported fresh by name from ``tests/_idioms.py::declare_lazy_category_type``, which
declares a relation override annotated ``Annotated[..., strawberry.lazy("<this module>")]``.
The module exists because that escape hatch resolves through a real importable
module path rather than the referring module's namespace
(spec-010-foundation-0_0_4.md #"it requires a real importable module path").

Deliberately carries no ``from __future__ import annotations``: stringified
annotations are a separately supported forward-reference shape, and a module
carrying both would pin neither of them cleanly.
"""

from apps.products import models

from django_strawberry_framework import DjangoType


class LazyItemType(DjangoType):
    """The lazily referenced target type over ``Item``."""

    class Meta:
        model = models.Item
        fields = ("id", "name")
