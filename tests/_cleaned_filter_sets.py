"""Shared consumer filter declarations and rows for scalar range and list form contracts."""

import contextlib
import datetime
import uuid
from collections.abc import Generator
from decimal import Decimal
from typing import TYPE_CHECKING

import django_filters
from apps.scalars import models as scalar_models
from django.db.backends.base.base import BaseDatabaseWrapper
from django.db.models import Field, Lookup
from django.db.models.sql.compiler import SQLCompiler
from django.test.utils import register_lookup
from typing_extensions import override

from django_strawberry_framework.filters import FilterSet, ListFilter, RangeFilter
from django_strawberry_framework.filters.base import _lookup_operand, _model_lookup_operand

if TYPE_CHECKING:
    from django.db.models.sql.compiler import _AsSqlType


class PackageCleanedScalarSet(FilterSet):
    price_span = RangeFilter(field_name="price", lookup_expr="range")
    occurred_at_span = RangeFilter(field_name="occurred_at", lookup_expr="range")
    external_id_span = RangeFilter(field_name="external_id", lookup_expr="range")
    signed_big_span = RangeFilter(field_name="signed_big", lookup_expr="range")
    price_in = ListFilter(field_name="price", lookup_expr="in")
    occurred_at_in = ListFilter(field_name="occurred_at", lookup_expr="in")
    external_id_in = ListFilter(field_name="external_id", lookup_expr="in")
    signed_big_in = ListFilter(field_name="signed_big", lookup_expr="in")

    class Meta:
        model = scalar_models.ScalarSpecimen
        fields = ("label",)


class PlainCleanedScalarSet(django_filters.FilterSet):
    price_span = RangeFilter(field_name="price", lookup_expr="range")
    occurred_at_span = RangeFilter(field_name="occurred_at", lookup_expr="range")
    external_id_span = RangeFilter(field_name="external_id", lookup_expr="range")
    signed_big_span = RangeFilter(field_name="signed_big", lookup_expr="range")
    price_in = ListFilter(field_name="price", lookup_expr="in")
    occurred_at_in = ListFilter(field_name="occurred_at", lookup_expr="in")
    external_id_in = ListFilter(field_name="external_id", lookup_expr="in")
    signed_big_in = ListFilter(field_name="signed_big", lookup_expr="in")

    class Meta:
        model = scalar_models.ScalarSpecimen
        fields = ("label",)


KEPT_EXTERNAL_ID = uuid.UUID("6f1c2a3e-0b4d-4e5f-8a9b-1c2d3e4f5a6b")


def cleaned_specimen(label: str, *, kept: bool) -> scalar_models.ScalarSpecimen:
    """Create a specimen whose price, timestamp, id and integer each match only when ``kept``."""
    return scalar_models.ScalarSpecimen.objects.create(
        label=label,
        price=Decimal("10.5") if kept else Decimal(99),
        occurred_on=datetime.date(2026, 1, 2),
        occurred_at=datetime.datetime(
            2026 if kept else 2020,
            1,
            2,
            3,
            4,
            5,
            tzinfo=datetime.timezone.utc,
        ),
        occurred_time=datetime.time(3, 4, 5),
        external_id=KEPT_EXTERNAL_ID if kept else uuid.uuid4(),
        signed_big=7 if kept else 900,
    )


def priced_filter_class() -> type[FilterSet]:
    """A specimen filterset reaching a bounded and an unbounded decimal column.

    Generated ``exact`` / ``in`` / ``range`` / ``gt`` / ``lt`` leaves on ``price`` (a
    ``DecimalField(20, 4)``), the package's declared ``ListFilter`` / ``RangeFilter`` on
    it, and a ``NumberFilter`` over ``loose_price``, an annotation whose output field is a
    ``DecimalField`` with no ``max_digits``.
    """

    class PricedSpecimenFilter(FilterSet):
        prices_among = ListFilter(field_name="price", lookup_expr="in")
        price_span = RangeFilter(field_name="price", lookup_expr="range")
        loose_price = django_filters.NumberFilter(field_name="loose_price")

        class Meta:
            model = scalar_models.ScalarSpecimen
            fields = {
                "price": [
                    "exact",
                    "in",
                    "range",
                    "gt",
                    "lt",
                ],
            }

    return PricedSpecimenFilter


@contextlib.contextmanager
def registered_lookup(
    field_class: type[Field[object, object]],
    lookup: type[Lookup],
) -> Generator[None]:
    """Register ``lookup`` on ``field_class`` while open, then drop the operands it resolved.

    ``filters/base.py`` caches each column's resolved lookup operand for the process; an
    entry written under the registration would outlive it into the next test on the
    worker.
    """
    try:
        with register_lookup(field_class, lookup):
            yield
    finally:
        _lookup_operand.cache_clear()
        _model_lookup_operand.cache_clear()


class DivisibleBy(Lookup):
    """A project lookup on integer columns, as Django's custom-lookup guide writes one."""

    lookup_name = "divisible_by"

    @override
    def as_sql(self, compiler: SQLCompiler, connection: BaseDatabaseWrapper) -> "_AsSqlType":
        lhs, lhs_params = self.process_lhs(compiler, connection)
        rhs, rhs_params = self.process_rhs(compiler, connection)
        return f"{lhs} %% {rhs} = 0", (*lhs_params, *rhs_params)
