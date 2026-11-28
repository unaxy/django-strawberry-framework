"""Ordering cases, project expressions and context helpers the live list-field suites share.

``test_query/test_list_field_api.py`` (sync view) and
``test_query/test_list_field_async_api.py`` (async view) drive the same
``DjangoListField`` / ``DjangoConnectionField`` ordering, context and degradation
contracts over HTTP; the definitions both suites read identically live here once.
Importable through the ``pythonpath = examples/fakeshop`` seam, like
``graphql_client.py``.
"""

from __future__ import annotations

import datetime
from collections.abc import Callable
from dataclasses import dataclass
from typing import TYPE_CHECKING, TypeAlias

import strawberry
from apps.library import models as library_models
from apps.library import schema as library_schema
from django.db import connection, models
from django.db.backends.base.base import BaseDatabaseWrapper
from django.db.models.expressions import CombinedExpression, Func, OrderBy, RawSQL
from django.db.models.functions import Cast, Coalesce, Length, Lower, Random
from django.db.models.lookups import Exact, GreaterThan, IsNull, Lookup, Transform
from django.db.models.query_utils import RegisterLookupMixin
from django.db.models.sql.compiler import SQLCompiler
from django.http import HttpRequest, HttpResponse
from django.utils.functional import cached_property
from graphql_client import (
    middleware_without_debug_toolbar,
    read_attr,
)
from strawberry.django.context import StrawberryDjangoContext
from typing_extensions import override

from django_strawberry_framework import (
    DjangoConnection,
    DjangoConnectionField,
    DjangoListField,
    strawberry_config,
)
from django_strawberry_framework.schema import DjangoSchema

if TYPE_CHECKING:
    from django.db.models.sql.compiler import _AsSqlType


ListResolver: TypeAlias = Callable[[object, strawberry.Info[object, object]], object]


ERROR_POLICY_PASS_THROUGH = {"DEBUG": True, "MIDDLEWARE": middleware_without_debug_toolbar()}


def list_resolver(resolver: ListResolver) -> ListResolver:
    return resolver


#: Django spells a random order ``RAND()`` on SQLite and MySQL and ``RANDOM()`` on
#: PostgreSQL (``django/db/models/functions/math.py::Random``), so the prefix is
#: what an emitted-order assertion can read on every tier this suite runs under.
#: Neither the table nor a column here contains it.
RANDOM_ORDER_SQL = "RAND"


def seed_three_shelves_with_genres_and_tags() -> None:
    """Three shelves, each with one book in one genre, and each branch with one tag."""
    for name in ("Alpha", "Bravo", "Charlie"):
        branch = library_models.Branch.objects.create(name=name, city="Boston")
        shelf = library_models.Shelf.objects.create(code=f"{name}-1", branch=branch)
        book = library_models.Book.objects.create(title=f"{name} book", shelf=shelf)
        book.genres.add(library_models.Genre.objects.create(name=f"{name} genre"))
        _ = library_models.TaggedItem.objects.create(
            tag=f"{name.lower()}-tag",
            content_object=branch,
        )


class ProjectFunc(Func):
    """A project expression that emits its own SQL regardless of the column it holds."""

    function = "RANDOM"

    @override
    def as_sql(
        self,
        compiler: SQLCompiler,
        connection: BaseDatabaseWrapper,
        function: str | None = None,
        template: str | None = None,
        arg_joiner: str | None = None,
        **extra_context: object,
    ) -> _AsSqlType:
        return "RANDOM()", ()


class ProjectTransform(Transform):
    """A project transform registered on a built-in field, emitting its own SQL."""

    lookup_name = "jitter"

    @cached_property
    @override
    def output_field(self) -> models.FloatField[float, float]:
        return models.FloatField()

    @override
    def as_sql(
        self,
        compiler: SQLCompiler,
        connection: BaseDatabaseWrapper,
        function: str | None = None,
        template: str | None = None,
        arg_joiner: str | None = None,
        **extra_context: object,
    ) -> _AsSqlType:
        return "RANDOM()", ()


class ProjectF(models.F):
    """A reference subclass that resolves to SQL of its own instead of to the name it holds."""

    @override
    def resolve_expression(self, *args: object, **kwargs: object) -> Random:
        return Random()


class ProjectName(str):
    """A string subclass Django reads as an expression because it carries the method."""

    def resolve_expression(self, *_args: object, **_kwargs: object) -> Random:
        return Random()

    def asc(self) -> OrderBy:
        return OrderBy(Random())


BranchOrdering: TypeAlias = Callable[
    [models.QuerySet[library_models.Branch]],
    models.QuerySet[library_models.Branch],
]


#: ``(target, lookup class, registered name or None for the class's own)``: the project
#: classes a row registers with ``register_lookup`` for the length of its request.
LookupRegistration: TypeAlias = tuple[
    type[RegisterLookupMixin],
    type[Lookup | Transform],
    str | None,
]


class Shuffle(Transform):
    """A project transform compiling to a random value, whatever it is applied to."""

    lookup_name = "shuffle"
    template = "RANDOM()"


class VolatileGreaterThan(GreaterThan):
    """A project ``gt`` whose comparison is a coin toss."""

    @override
    def as_sql(self, compiler: SQLCompiler, connection: BaseDatabaseWrapper) -> _AsSqlType:
        return "RANDOM() > 0.5", ()


class VolatileIsNull(IsNull):
    """A project ``isnull`` whose test is a coin toss."""

    @override
    def as_sql(self, compiler: SQLCompiler, connection: BaseDatabaseWrapper) -> _AsSqlType:
        return "RANDOM() > 0.5", ()


class VolatileExact(Exact):
    """A project ``exact`` whose comparison is a coin toss."""

    @override
    def as_sql(self, compiler: SQLCompiler, connection: BaseDatabaseWrapper) -> _AsSqlType:
        return "RANDOM() > 0.5", ()


class CastToRandomText(models.TextField[str, str]):
    """A project field whose cast type smuggles a random value into ``CAST``."""

    @override
    def cast_db_type(self, connection: BaseDatabaseWrapper) -> str:
        return "TEXT) || RANDOM() || (''"


class RandomPlaceholderInteger(models.IntegerField[int, int]):
    """A project field whose placeholder adds a random value to every literal it holds.

    Django 5.2 compiles a literal through ``get_placeholder``; 6.1 deprecates that
    hook for ``get_placeholder_sql``, and defining both keeps either release from
    warning.
    """

    def get_placeholder(
        self,
        _value: object,
        _compiler: SQLCompiler,
        _connection: BaseDatabaseWrapper,
    ) -> str:
        return "(RANDOM() + %s)"

    def get_placeholder_sql(
        self,
        value: object,
        _compiler: SQLCompiler,
        _connection: BaseDatabaseWrapper,
    ) -> tuple[str, list[object]]:
        return "(RANDOM() + %s)", [value]


#: A readable date the ``__year`` rows apply Django's own transforms to; ``Branch``
#: has no date column, and a literal reads the same in every row.
STAMP = models.Value(datetime.date(2020, 1, 1))


#: The interval the date arithmetic rows add to ``STAMP``.
ONE_DAY = datetime.timedelta(days=1)


#: What each backend compiles date arithmetic to: SQLite's registered helper
#: functions, and Postgres's own interval arithmetic over the two operands.
DATE_DIFFERENCE_SQL = (
    "DJANGO_TIMESTAMP_DIFF(" if connection.vendor == "sqlite" else "INTERVAL '1 DAY'"
)


DATE_PLUS_DURATION_SQL = "DJANGO_FORMAT_DTDELTA(" if connection.vendor == "sqlite" else " + "


class ProjectLabelText(models.TextField[str, str]):
    """A project text field that keeps Django's own value preparation."""


def project_label() -> models.ExpressionWrapper[models.F]:
    """``Branch.name``, read through a project field class."""
    return models.ExpressionWrapper(models.F("name"), output_field=ProjectLabelText())


def branch_case(condition: models.Q, then: object = None) -> models.Case:
    """A conditional sort over ``condition``, picking ``then`` (or 0) when it holds."""
    return models.Case(
        models.When(condition, then=models.Value(0) if then is None else then),
        default=models.Value(1),
    )


def bare_condition() -> models.Q:
    """A ``Q`` whose only child is a conditional expression rather than a ``(lookup, value)``."""
    return models.Q(
        models.ExpressionWrapper(models.Q(city="Boston"), output_field=models.BooleanField()),
    )


def random_connector() -> CombinedExpression:
    """An exact ``CombinedExpression`` whose operator text carries a random value."""
    return CombinedExpression(
        models.Value(1),
        "+ RANDOM() +",
        models.Value(2),
        output_field=models.FloatField(),
    )


#: The orderings the offset guard must refuse with ``order_required``: each compiles to
#: SQL this package cannot certify, so a positive offset over it pages a shuffle.
#: ``(id, ordering, registrations)``.
GUARD_REFUSED_ORDERINGS: tuple[
    tuple[str, BranchOrdering, tuple[LookupRegistration, ...]],
    ...,
] = (
    (
        "string-transform-after-an-annotation",
        lambda qs: qs.annotate(sort_key=Lower("name")).order_by("sort_key__shuffle", "name"),
        ((models.TextField, Shuffle, None),),
    ),
    (
        "string-approved-transform-after-an-annotation",
        lambda qs: qs.annotate(stamp=STAMP).order_by("stamp__year", "name"),
        (),
    ),
    (
        "f-transform-after-an-annotation",
        lambda qs: qs.alias(sort_key=Lower("name")).order_by(
            models.F("sort_key__shuffle"),
            "name",
        ),
        ((models.TextField, Shuffle, None),),
    ),
    (
        "f-transform-after-a-column",
        lambda qs: qs.order_by(models.F("name__shuffle"), "name"),
        ((models.TextField, Shuffle, None),),
    ),
    (
        "f-transform-read-on-the-annotation-not-its-field",
        lambda qs: qs.alias(sort_key=Lower("name")).order_by(models.F("sort_key__lower"), "name"),
        ((models.TextField, Lower, None), (Lower, Shuffle, "lower")),
    ),
    (
        "predicate-value-f-transform",
        lambda qs: qs.alias(sort_key=Lower("name")).order_by(
            branch_case(models.Q(name=models.F("sort_key__shuffle"))),
            "name",
        ),
        ((models.TextField, Shuffle, None),),
    ),
    (
        "lookup-read-on-the-annotation-not-its-field",
        lambda qs: qs.alias(k=Lower("name")).order_by(branch_case(models.Q(k__gt="m")), "name"),
        ((Lower, VolatileGreaterThan, "gt"),),
    ),
    (
        "exact-none-compiles-isnull",
        lambda qs: qs.order_by(branch_case(models.Q(isil=None)), "name"),
        ((models.TextField, VolatileIsNull, "isnull"),),
    ),
    (
        "exact-none-compiles-the-transformed-isnull",
        lambda qs: qs.order_by(branch_case(models.Q(isil__lower=None)), "name"),
        ((models.TextField, Lower, None), (Lower, VolatileIsNull, "isnull")),
    ),
    (
        "bare-condition-implicit-exact",
        lambda qs: qs.order_by(branch_case(bare_condition()), "name"),
        ((models.BooleanField, VolatileExact, "exact"),),
    ),
    (
        "annotated-predicate-over-a-random-alias",
        lambda qs: (
            qs.alias(r=Random()).annotate(k=branch_case(models.Q(r__gt=0.5))).order_by("k", "name")
        ),
        (),
    ),
    (
        "annotated-negated-predicate-over-a-random-alias",
        lambda qs: (
            qs.alias(r=Random())
            .annotate(k=branch_case(~models.Q(r__gt=0.5)))
            .order_by("k", "name")
        ),
        (),
    ),
    (
        "annotated-predicate-over-raw-sql",
        lambda qs: qs.annotate(k=branch_case(models.Q(name=RawSQL("RANDOM()", [])))).order_by(
            "k",
            "name",
        ),
        (),
    ),
    (
        "annotated-unlisted-lookup",
        lambda qs: qs.annotate(k=branch_case(models.Q(name__iexact="bravo"))).order_by(
            "k",
            "name",
        ),
        (),
    ),
    (
        "direct-unlisted-lookup",
        lambda qs: qs.order_by(branch_case(models.Q(name__iexact="bravo")), "name"),
        (),
    ),
    (
        "annotated-aggregate-filter-over-raw-sql",
        lambda qs: qs.annotate(
            k=models.Count("shelves", filter=models.Q(shelves__code=RawSQL("RANDOM()", []))),
        ).order_by("k", "name"),
        (),
    ),
    (
        "function-template-override",
        lambda qs: qs.order_by(Lower("name", template="RANDOM()"), "name"),
        (),
    ),
    (
        "annotated-function-template-override",
        lambda qs: qs.annotate(k=Lower("name", template="RANDOM()")).order_by("k", "name"),
        (),
    ),
    (
        "coalesce-template-override",
        lambda qs: qs.order_by(Coalesce("name", "city", template="RANDOM()"), "name"),
        (),
    ),
    (
        "annotated-coalesce-template-override",
        lambda qs: qs.annotate(k=Coalesce("name", "city", template="RANDOM()")).order_by(
            "k",
            "name",
        ),
        (),
    ),
    (
        "annotated-aggregate-template-override",
        lambda qs: qs.annotate(k=models.Count("*", template="RANDOM()")).order_by("k", "name"),
        (),
    ),
    ("operator-override", lambda qs: qs.order_by(random_connector(), "name"), ()),
    (
        "annotated-operator-override",
        lambda qs: qs.annotate(k=random_connector()).order_by("k", "name"),
        (),
    ),
    (
        "cast-to-a-project-field",
        lambda qs: qs.order_by(Cast("name", output_field=CastToRandomText()), "name"),
        (),
    ),
    (
        "annotated-cast-to-a-project-field",
        lambda qs: qs.annotate(k=Cast("name", output_field=CastToRandomText())).order_by(
            "k",
            "name",
        ),
        (),
    ),
    (
        "value-of-a-project-field",
        lambda qs: qs.order_by(
            models.Value(1, output_field=RandomPlaceholderInteger()),
            "name",
        ),
        (),
    ),
    (
        "annotated-value-of-a-project-field",
        lambda qs: qs.annotate(
            k=models.Value(1, output_field=RandomPlaceholderInteger()),
        ).order_by("k", "name"),
        (),
    ),
    (
        "direct-negation-null-compensation",
        lambda qs: qs.order_by(branch_case(~models.Q(isil="x")), "name"),
        ((models.TextField, VolatileIsNull, "isnull"),),
    ),
    (
        "direct-negation-nullable-rhs-column",
        lambda qs: qs.order_by(branch_case(~models.Q(name=models.F("isil"))), "name"),
        ((models.TextField, VolatileIsNull, "isnull"),),
    ),
    (
        "direct-project-field-null-rewrite",
        lambda qs: qs.alias(label=project_label()).order_by(
            branch_case(models.Q(label=None)),
            "name",
        ),
        ((ProjectLabelText, VolatileIsNull, "isnull"),),
    ),
    (
        "join-promoted-by-an-earlier-term",
        lambda qs: qs.filter(shelves__code="A").order_by(
            branch_case(models.Q(shelves__code="a")),
            branch_case(~models.Q(shelves__code="x")),
            "name",
        ),
        ((models.TextField, VolatileIsNull, "isnull"),),
    ),
    (
        "f-naming-an-extra-alias-that-shadows-a-field",
        lambda qs: qs.extra(select={"name": "RANDOM()"}).order_by(models.F("name").asc(), "id"),
        (),
    ),
)


#: The annotated twins of the project-class rows above. ``annotate`` resolves the
#: project class into the query graph at once, so the guard reads it as a node of
#: the returned query rather than as a spelling. ``(id, ordering, registrations)``.
ANNOTATED_REFUSED_ORDERINGS: tuple[
    tuple[str, BranchOrdering, tuple[LookupRegistration, ...]],
    ...,
] = (
    (
        "annotated-f-transform-after-an-annotation",
        lambda qs: (
            qs.alias(sort_key=Lower("name"))
            .annotate(k=models.F("sort_key__shuffle"))
            .order_by("k", "name")
        ),
        ((models.TextField, Shuffle, None),),
    ),
    (
        "annotated-predicate-value-f-transform",
        lambda qs: (
            qs.alias(sort_key=Lower("name"))
            .annotate(k=branch_case(models.Q(name=models.F("sort_key__shuffle"))))
            .order_by("k", "name")
        ),
        ((models.TextField, Shuffle, None),),
    ),
    (
        "annotated-lookup-on-the-annotation",
        lambda qs: (
            qs.alias(k=Lower("name"))
            .annotate(o=branch_case(models.Q(k__gt="m")))
            .order_by("o", "name")
        ),
        ((Lower, VolatileGreaterThan, "gt"),),
    ),
    (
        "annotated-exact-none-compiles-isnull",
        lambda qs: qs.annotate(o=branch_case(models.Q(isil=None))).order_by("o", "name"),
        ((models.TextField, VolatileIsNull, "isnull"),),
    ),
    (
        "annotated-bare-condition-implicit-exact",
        lambda qs: qs.annotate(o=branch_case(bare_condition())).order_by("o", "name"),
        ((models.BooleanField, VolatileExact, "exact"),),
    ),
    (
        "annotated-negation-null-compensation",
        lambda qs: qs.annotate(k=branch_case(~models.Q(isil="x"))).order_by("k", "name"),
        ((models.TextField, VolatileIsNull, "isnull"),),
    ),
    (
        "annotated-negation-nullable-rhs-column",
        lambda qs: qs.annotate(k=branch_case(~models.Q(name=models.F("isil")))).order_by(
            "k",
            "name",
        ),
        ((models.TextField, VolatileIsNull, "isnull"),),
    ),
    (
        "annotated-project-field-null-rewrite",
        lambda qs: (
            qs.alias(label=project_label())
            .annotate(k=branch_case(models.Q(label=None)))
            .order_by("k", "name")
        ),
        ((ProjectLabelText, VolatileIsNull, "isnull"),),
    ),
)


#: The orderings the offset guard must certify: each is the readable twin of a
#: refusal above, or the form a resolved annotation takes of a direct spelling the
#: guard accepts. ``(id, ordering, registrations, fragment the statement must hold)``:
#: an annotated term is ordered by its select position, so its fragment is the
#: select's.
GUARD_ACCEPTED_ORDERINGS: tuple[
    tuple[str, BranchOrdering, tuple[LookupRegistration, ...], str],
    ...,
] = (
    (
        "direct-conditional",
        lambda qs: qs.order_by(branch_case(models.Q(city="Boston")), "name"),
        (),
        "CASE WHEN",
    ),
    (
        "annotated-conditional",
        lambda qs: qs.annotate(k=branch_case(models.Q(city="Boston"))).order_by("k", "name"),
        (),
        "CASE WHEN",
    ),
    (
        "direct-negated-conditional",
        lambda qs: qs.order_by(branch_case(~models.Q(city="Boston")), "name"),
        (),
        "NOT (",
    ),
    (
        "annotated-negated-conditional",
        lambda qs: qs.annotate(k=branch_case(~models.Q(city="Boston"))).order_by("k", "name"),
        (),
        "NOT (",
    ),
    (
        "annotated-filtered-aggregate",
        lambda qs: qs.annotate(
            k=models.Count("shelves", filter=models.Q(shelves__code="Alpha-1")),
        ).order_by("k", "name"),
        (),
        "COUNT(",
    ),
    (
        "direct-year-predicate",
        lambda qs: qs.alias(stamp=STAMP).order_by(
            branch_case(models.Q(stamp__year=2020)),
            "name",
        ),
        (),
        "CASE WHEN",
    ),
    (
        "annotated-year-predicate",
        lambda qs: (
            qs.alias(stamp=STAMP)
            .annotate(k=branch_case(models.Q(stamp__year=2020)))
            .order_by("k", "name")
        ),
        (),
        "CASE WHEN",
    ),
    (
        "direct-expression-list",
        lambda qs: qs.order_by(branch_case(models.Q(name__in=[Lower("name"), "x"])), "name"),
        (),
        " IN (",
    ),
    (
        "annotated-expression-list",
        lambda qs: qs.annotate(k=branch_case(models.Q(name__in=[Lower("name"), "x"]))).order_by(
            "k",
            "name",
        ),
        (),
        " IN (",
    ),
    (
        "direct-predicate-value-f-transform",
        lambda qs: qs.alias(stamp=STAMP).order_by(
            branch_case(models.Q(id__gt=models.F("stamp__year"))),
            "name",
        ),
        (),
        "CASE WHEN",
    ),
    (
        "annotated-predicate-value-f-transform",
        lambda qs: (
            qs.alias(stamp=STAMP)
            .annotate(k=branch_case(models.Q(id__gt=models.F("stamp__year"))))
            .order_by("k", "name")
        ),
        (),
        "CASE WHEN",
    ),
    (
        "direct-result-f-transform",
        lambda qs: qs.alias(stamp=STAMP).order_by(
            branch_case(models.Q(city="Boston"), then=models.F("stamp__year")),
            "name",
        ),
        (),
        "CASE WHEN",
    ),
    (
        "annotated-result-f-transform",
        lambda qs: (
            qs.alias(stamp=STAMP)
            .annotate(k=branch_case(models.Q(city="Boston"), then=models.F("stamp__year")))
            .order_by("k", "name")
        ),
        (),
        "CASE WHEN",
    ),
    (
        "direct-f-transform",
        lambda qs: qs.alias(stamp=STAMP).order_by(models.F("stamp__year"), "name"),
        (),
        "ORDER BY",
    ),
    (
        "annotated-f-transform",
        lambda qs: qs.alias(stamp=STAMP, year=models.F("stamp__year")).order_by("year", "name"),
        (),
        "ORDER BY",
    ),
    (
        "whole-annotation-name-over-its-head",
        lambda qs: qs.alias(a=Random()).annotate(a__b=Lower("name")).order_by("a__b", "name"),
        (),
        "LOWER(",
    ),
    (
        "f-whole-annotation-name-over-its-head",
        lambda qs: qs.alias(a=Random(), a__b=Lower("name")).order_by(
            models.F("a__b"),
            "name",
        ),
        (),
        "LOWER(",
    ),
    (
        "direct-f-approved-column-transform",
        lambda qs: qs.order_by(models.F("name__lower"), "name"),
        ((models.TextField, Lower, None),),
        "LOWER(",
    ),
    (
        "annotated-f-approved-column-transform",
        lambda qs: qs.alias(k=models.F("name__lower")).order_by("k", "name"),
        ((models.TextField, Lower, None),),
        "LOWER(",
    ),
    (
        "stock-operator",
        lambda qs: qs.order_by(
            models.ExpressionWrapper(Length("name") + 1, output_field=models.IntegerField()),
            "name",
        ),
        (),
        "LENGTH(",
    ),
    (
        "annotated-stock-operator",
        lambda qs: qs.annotate(
            k=models.ExpressionWrapper(Length("name") + 1, output_field=models.IntegerField()),
        ).order_by("k", "name"),
        (),
        "LENGTH(",
    ),
    (
        "exact-none-over-the-stock-isnull",
        lambda qs: qs.order_by(branch_case(models.Q(isil=None)), "name"),
        (),
        "IS NULL",
    ),
    (
        "direct-negation-over-a-nullable-column",
        lambda qs: qs.order_by(branch_case(~models.Q(isil="x")), "name"),
        (),
        "IS NOT NULL",
    ),
    (
        "annotated-negation-over-a-nullable-column",
        lambda qs: qs.annotate(k=branch_case(~models.Q(isil="x"))).order_by("k", "name"),
        (),
        "IS NOT NULL",
    ),
    (
        "direct-date-difference",
        lambda qs: qs.alias(start=STAMP, finish=STAMP).order_by(
            models.F("start") - models.F("finish"),
            "name",
        ),
        (),
        DATE_DIFFERENCE_SQL,
    ),
    (
        "annotated-date-difference",
        lambda qs: (
            qs.alias(start=STAMP, finish=STAMP)
            .annotate(k=models.F("start") - models.F("finish"))
            .order_by("k", "name")
        ),
        (),
        DATE_DIFFERENCE_SQL,
    ),
    (
        "direct-date-plus-duration",
        lambda qs: qs.alias(start=STAMP).order_by(
            models.F("start") + models.Value(ONE_DAY),
            "name",
        ),
        (),
        DATE_PLUS_DURATION_SQL,
    ),
    (
        "annotated-date-plus-duration",
        lambda qs: (
            qs.alias(start=STAMP)
            .annotate(k=models.F("start") + models.Value(ONE_DAY))
            .order_by("k", "name")
        ),
        (),
        DATE_PLUS_DURATION_SQL,
    ),
    (
        "direct-project-field-comparison",
        lambda qs: qs.alias(label=project_label()).order_by(
            branch_case(models.Q(label="Alpha")),
            "name",
        ),
        ((ProjectLabelText, VolatileIsNull, "isnull"),),
        "CASE WHEN",
    ),
    (
        "annotated-project-field-comparison",
        lambda qs: (
            qs.alias(label=project_label())
            .annotate(k=branch_case(models.Q(label="Alpha")))
            .order_by("k", "name")
        ),
        ((ProjectLabelText, VolatileIsNull, "isnull"),),
        "CASE WHEN",
    ),
)


def prefetched_shelves(
    root: object,
    _info: strawberry.Info[object, object],
) -> models.QuerySet[library_models.Shelf]:
    """Hand back the holder's branch's shelves, which the parent query prefetched."""
    branch = read_attr(root, "branch")
    assert isinstance(branch, library_models.Branch)
    return branch.shelves.all()


@dataclass
class MarkedContext(StrawberryDjangoContext):
    """The stock Django context carrying one attribute a consumer set before execution."""

    consumer_marker: object = None


class FrozenContext:
    """A context that refuses every attribute write or delete after construction."""

    def __init__(self, request: HttpRequest, response: HttpResponse) -> None:
        object.__setattr__(self, "request", request)
        object.__setattr__(self, "response", response)

    @override
    def __setattr__(self, name: str, value: object) -> None:
        raise AttributeError(f"frozen context refuses write to {name!r}")

    @override
    def __delattr__(self, name: str) -> None:
        raise AttributeError(f"frozen context refuses delete of {name!r}")


def build_context_schema() -> DjangoSchema:
    @strawberry.type
    class _ContextQuery:
        branches: list[library_schema.BranchType] = DjangoListField(library_schema.BranchType)
        genres: DjangoConnection[library_schema.GenreType] = DjangoConnectionField(
            library_schema.GenreType,
        )

    return DjangoSchema(query=_ContextQuery, config=strawberry_config())


#: ``(id, control query, ordered query)`` - one entry per collection surface
#: whose ordering could leave a trace on the consumer's context.
ORDERED_CONTEXT_REQUESTS: tuple[tuple[str, str, str], ...] = (
    (
        "list",
        "{ branches(limit: 1) { name } }",
        "{ branches(orderBy: [{ city: ASC }], offset: 1, limit: 1) { name } }",
    ),
    (
        "connection",
        "{ genres { edges { node { name } } } }",
        "{ genres(orderBy: [{ name: ASC }]) { edges { node { name } } } }",
    ),
)


def degrading_branch_manager() -> models.Manager[library_models.Branch]:
    def _all(_self: models.Manager[library_models.Branch]) -> list[str]:
        return ["secret"]

    manager = type("ListManager", (models.Manager,), {"all": _all})()
    manager.model = library_models.Branch
    manager._db = None
    return manager
