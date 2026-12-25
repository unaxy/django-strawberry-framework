"""Authored excluded-empty memberships and queryset overrides keep their logical-arm meaning.

Ordinary JSON reaches unbound public FilterSet apply consumers with native Meta output
and real target visibility. The relation-default holder preserves an independent root
universe, including a root with no shelf and one whose only shelf is hidden.

Each operator tests a row against its arms inside the statement that reads the rows: ``and`` as
a membership per arm, ``or`` as one membership in the arms' union, ``not`` as a ``NOT EXISTS``,
or as a ``NOT IN`` over an arm whose rows are read together (a slice, a rank, a grouping, a set
operation), whose answer a test on one row would change. An ``or`` arm of raw SQL, and every arm
of a composite-key model, is a membership of its own.
"""

from collections.abc import Callable
from itertools import cycle

import pytest
import strawberry
from apps.library import models
from django.db import connection, transaction
from django.db.models import Count, Exists, F, Model, OuterRef, QuerySet, Window
from django.db.models.expressions import RawSQL
from django.db.models.functions import RowNumber
from django.test.utils import CaptureQueriesContext
from django_filters import CharFilter, NumberFilter
from graphql_client import (
    JSONObject,
    SchemaMount,
    captured_sql,
    graphql_payload,
    json_at,
    json_list,
    json_str,
    statement_counts,
)
from strawberry.scalars import JSON
from test_relation_filter_defaults_api import _expected, _holder, _post
from typing_extensions import override

from django_strawberry_framework import DjangoSchema, DjangoType, strawberry_config
from django_strawberry_framework.filters import FilterSet, ListFilter, RelatedFilter
from tests._idioms import model_tables, rows_node
from tests._relation_fixtures import RpCompositeParent

pytestmark = pytest.mark.usefixtures("private_registry")

_MOUNT = SchemaMount(__name__, "graphql-filter-logic/")
urlpatterns = _MOUNT.urlpatterns


def _where(value: JSONObject) -> JSONObject:
    """Give nested empty JSON lists their public argument type at table construction."""
    return value


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("where", "names"),
    [
        pytest.param({"code_out": []}, ["Empty", "Hidden", "North"], id="flat"),
        pytest.param({"not_": {"code_out": []}}, [], id="not"),
        pytest.param(
            _where({"or_": [{"code_out": []}, {"name": {"exact": "North"}}]}),
            ["Empty", "Hidden", "North"],
            id="or",
        ),
        pytest.param(
            _where({"and_": [{"code_out": []}, {"name": {"exact": "North"}}]}),
            ["North"],
            id="and",
        ),
        pytest.param({"codes_out": []}, ["Empty", "Hidden", "North"], id="walked-flat"),
        pytest.param({"not_": {"codes_out": []}}, [], id="walked-not"),
        pytest.param(
            _where({"or_": [{"codes_out": []}, {"name": {"exact": "North"}}]}),
            ["Empty", "Hidden", "North"],
            id="walked-or",
        ),
        pytest.param({"code_out": ["North"]}, ["Empty", "Hidden"], id="nonempty-own-control"),
        pytest.param({"codes_out": ["N-1"]}, ["Empty", "Hidden"], id="nonempty-walked-control"),
    ],
)
def test_an_authored_excluded_empty_membership_is_a_real_match_all_constraint(
    where: JSONObject,
    names: list[str],
) -> None:
    """Declared exclude=True with [] complements as a real constraint on root and visible child paths."""
    north = models.Branch.objects.create(name="North")
    hidden = models.Branch.objects.create(name="Hidden")
    models.Branch.objects.create(name="Empty")
    models.Shelf.objects.create(branch=north, code="N-1", topic="general")
    models.Shelf.objects.create(branch=hidden, code="H-1", topic="secret")

    class ShelfScope(DjangoType):
        class Meta:
            model = models.Shelf
            fields = ("code", "topic")

        @classmethod
        @override
        def get_queryset(
            cls,
            queryset: QuerySet[models.Shelf],
            info: object,
        ) -> QuerySet[models.Shelf]:
            del info
            return queryset.exclude(topic="secret")

    class ShelfChild(FilterSet):
        class Meta:
            model = models.Shelf
            fields = {"code": ["exact"]}

    class BranchParent(FilterSet):
        shelves = RelatedFilter(ShelfChild, field_name="shelves")
        code_out = ListFilter(field_name="name", lookup_expr="in", exclude=True)
        codes_out = ListFilter(field_name="shelves__code", lookup_expr="in", exclude=True)

        class Meta:
            model = models.Branch
            fields = {"name": ["exact"]}

    payload = _post(_holder(BranchParent, targets=(ShelfScope,)), where)
    assert payload == _expected(names, universe=("Empty", "Hidden", "North")), payload


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("where", "codes"),
    [
        pytest.param({"worn_only": "y"}, ["W"], id="root"),
        pytest.param({"not_": {"worn_only": "y"}}, ["G"], id="not"),
        pytest.param({"or_": [{"worn_only": "y"}, {"code": {"exact": "G"}}]}, ["G", "W"], id="or"),
        pytest.param({"and_": [{"worn_only": "y"}, {"code": {"exact": "G"}}]}, [], id="and"),
        pytest.param({}, ["G", "W"], id="omitted"),
    ],
)
def test_a_consumers_queryset_override_shapes_each_logical_arm(
    where: JSONObject,
    codes: list[str],
) -> None:
    """The consumer qs property still restricts an arm even though its own filter method is identity."""
    branch = models.Branch.objects.create(name="Queryset override")
    models.Shelf.objects.create(branch=branch, code="G", condition="good")
    models.Shelf.objects.create(branch=branch, code="W", condition="worn")

    class WornOnlyShelfFilter(FilterSet):
        worn_only = CharFilter(method="keep_all")

        class Meta:
            model = models.Shelf
            fields = {"code": ["exact"]}

        def keep_all(
            self,
            queryset: QuerySet[models.Shelf],
            _name: str,
            _value: object,
        ) -> QuerySet[models.Shelf]:
            return queryset

        @property
        @override
        def qs(self) -> QuerySet[models.Shelf]:
            rows = super().qs
            if self.form.cleaned_data.get("worn_only"):
                rows = rows.filter(condition="worn")
            return rows

    payload = _post(
        _holder(WornOnlyShelfFilter, model=models.Shelf, label="code"),
        where,
        label="code",
    )
    assert payload == _expected(codes, universe=("G", "W")), payload


class _BookArms(FilterSet):
    """Ordinary column leaves beside ``method=`` filters that read a book's rows together."""

    newest = NumberFilter(method="keep_newest")
    nth_on_shelf = NumberFilter(method="keep_nth_on_shelf")
    last_on_shelf = NumberFilter(method="keep_last_on_shelf")
    genre_count = NumberFilter(method="keep_genre_count")
    either = CharFilter(method="keep_either")
    tagged = CharFilter(method="keep_tagged")
    locked = CharFilter(method="keep_locked")
    elsewhere = CharFilter(method="keep_elsewhere")
    routed = CharFilter(method="keep_routed")
    raw = CharFilter(method="keep_raw")

    class Meta:
        model = models.Book
        fields = {"title": ["exact"], "subtitle": ["exact"]}

    def keep_newest(
        self,
        rows: QuerySet[models.Book],
        _name: str,
        value: int,
    ) -> object:
        """The ``value`` newest books: a slice."""
        return rows.order_by("-pk")[: int(value)]

    def keep_nth_on_shelf(
        self,
        rows: QuerySet[models.Book],
        _name: str,
        value: int,
    ) -> object:
        """Each shelf's ``value``-th book: a window function."""
        rank = Window(RowNumber(), partition_by=F("shelf"), order_by=F("pk").asc())
        return rows.alias(rank=rank).filter(rank=value)

    def keep_last_on_shelf(
        self,
        rows: QuerySet[models.Book],
        _name: str,
        _value: int,
    ) -> object:
        """Each shelf's newest book: a ``DISTINCT ON``, which only PostgreSQL runs."""
        return rows.order_by("shelf_id", "-pk").distinct("shelf_id")

    def keep_genre_count(
        self,
        rows: QuerySet[models.Book],
        _name: str,
        value: int,
    ) -> object:
        """The books of ``value`` genres: a grouping."""
        return rows.annotate(held=Count("genres")).filter(held=value)

    def keep_either(
        self,
        rows: QuerySet[models.Book],
        _name: str,
        value: str,
    ) -> object:
        """The books titled or subtitled ``value``: a set operation."""
        # SQLite refuses an ordering inside a set operation, which Django 5.2 leaves there.
        rows = rows.order_by()
        return rows.filter(title=value).union(rows.filter(subtitle=value))

    def keep_tagged(
        self,
        rows: QuerySet[models.Book],
        _name: str,
        _value: str,
    ) -> object:
        """The books of any genre, one row per genre: a join that repeats rows."""
        return rows.filter(genres__name__gte="")

    def keep_locked(
        self,
        rows: QuerySet[models.Book],
        _name: str,
        value: str,
    ) -> object:
        """The books titled ``value``, locked: a ``FOR UPDATE``, which only PostgreSQL runs."""
        return rows.filter(title=value).select_for_update()

    def keep_elsewhere(
        self,
        _rows: object,
        _name: str,
        value: str,
    ) -> object:
        """Books of another database."""
        return models.Book.objects.using("elsewhere").filter(title=value)

    def keep_routed(
        self,
        _rows: object,
        _name: str,
        value: str,
    ) -> object:
        """The Gamma books, read afresh from the database ``value`` names, or the router's."""
        alias = None if value == "router" else value
        return models.Book.objects.using(alias).filter(title="Gamma")

    def keep_raw(
        self,
        rows: QuerySet[models.Book],
        _name: str,
        value: str,
    ) -> object:
        """Gamma, through raw SQL naming the book's table at the place ``value`` names."""
        return _RAW[value](rows)


def _raw_title(rows: QuerySet[models.Book]) -> QuerySet[models.Book]:
    return rows.annotate(low=RawSQL("lower(library_book.title)", []))


#: Where an arm can hold raw SQL that decides which books it keeps.
_RAW: dict[str, Callable[[QuerySet[models.Book]], QuerySet[models.Book]]] = {
    "extra-where": lambda rows: rows.extra(where=["library_book.title = %s"], params=["Gamma"]),
    "expression": lambda rows: _raw_title(rows).filter(low="gamma"),
    "held-membership": lambda rows: rows.filter(
        pk__in=_raw_title(models.Book.objects.all()).filter(low="gamma").values("pk"),
    ),
    "held-exists": lambda rows: rows.filter(
        Exists(_raw_title(models.Book.objects.filter(pk=OuterRef("pk"))).filter(low="gamma")),
    ),
    "slice-by-expression": lambda rows: rows.filter(title="Gamma").order_by(
        RawSQL("lower(library_book.title)", []),
    )[:1],
    "slice-by-annotation": lambda rows: _raw_title(rows).filter(title="Gamma").order_by("low")[:1],
    "slice-by-extra-select": lambda rows: (
        rows.filter(title="Gamma")
        .extra(select={"low": "lower(library_book.title)"})
        .order_by("low")[:1]
    ),
    "slice-by-extra-order": lambda rows: rows.filter(title="Gamma").extra(
        order_by=["-library_book.title"],
    )[:1],
}

#: Every book ``_shelve_books`` makes, by title.
_BOOKS = [
    "Alpha",
    "Beta",
    "Delta",
    "Gamma",
]


def _shelve_books() -> None:
    """Four books, made Alpha, Beta, Gamma, Delta: two a shelf, one ``NULL`` subtitle, one of two genres."""
    branch = models.Branch.objects.create(name="Arms")
    near = models.Shelf.objects.create(branch=branch, code="near")
    far = models.Shelf.objects.create(branch=branch, code="far")
    models.Shelf.objects.create(branch=branch, code="bare")
    drama = models.Genre.objects.create(name="drama")
    poetry = models.Genre.objects.create(name="poetry")
    for title, subtitle, shelf, genres in (
        (
            "Alpha",
            "x",
            near,
            [drama, poetry],
        ),
        (
            "Beta",
            None,
            near,
            [drama],
        ),
        (
            "Gamma",
            "y",
            far,
            [],
        ),
        (
            "Delta",
            "x",
            far,
            [poetry],
        ),
    ):
        models.Book.objects.create(title=title, subtitle=subtitle, shelf=shelf).genres.set(genres)


def _ask(
    where: JSONObject,
    filterset: type[FilterSet] = _BookArms,
    label: str = "title",
) -> tuple[list[str], str]:
    """Return the rows ``where`` keeps and the one statement that read them."""
    model = models.Book if label == "title" else models.Shelf
    schema = _holder(filterset, model=model, label=label)
    with CaptureQueriesContext(connection) as queries:
        payload = _post(schema, where, label=label)
    assert "errors" not in payload, payload
    # The mount's ``allRows`` control is the other read of the same table.
    assert statement_counts(captured_sql(queries)) == {model._meta.db_table: 2}
    filtered = [sql for sql in captured_sql(queries) if " WHERE " in sql]
    assert len(filtered) == 1, filtered
    rows = json_list(payload, "data", "rows")
    return [json_str(json_at(row, "name")) for row in rows], filtered[0]


_ALPHA: JSONObject = {"title": {"exact": "Alpha"}}
_BETA: JSONObject = {"title": {"exact": "Beta"}}
_X: JSONObject = {"subtitle": {"exact": "x"}}
_A: JSONObject = {"label": {"exact": "a"}}
_C: JSONObject = {"label": {"exact": "c"}}


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("arm", "titles"),
    [
        pytest.param(_ALPHA, ["Beta", "Delta", "Gamma"], id="column"),
        pytest.param(_X, ["Beta", "Gamma"], id="nullable-column"),
        pytest.param({"tagged": "any"}, ["Gamma"], id="repeating-join"),
        pytest.param({"not_": _X}, ["Alpha", "Delta"], id="not"),
        pytest.param({"or_": [_ALPHA, _BETA]}, ["Delta", "Gamma"], id="or"),
        pytest.param({"and_": [_ALPHA, _X]}, ["Beta", "Delta", "Gamma"], id="and"),
    ],
)
def test_not_keeps_the_rows_no_arm_row_exists_for(arm: JSONObject, titles: list[str]) -> None:
    """``not`` is a ``NOT EXISTS`` keyed on the outer row inside the arm, never a ``NOT IN``.

    A ``NULL`` subtitle does not match the arm, so ``not`` keeps its book, and an arm repeating
    a book leaves it out once.
    """
    _shelve_books()
    kept, sql = _ask({"not_": arm})
    assert kept == titles
    assert "WHERE NOT (EXISTS(" in sql, sql
    assert 'NOT ("library_book"."id" IN' not in sql, sql


@pytest.mark.django_db
@pytest.mark.parametrize("held", [False, True], ids=["alone", "held-by-the-arm"])
@pytest.mark.parametrize(
    ("leaf", "titles"),
    [
        pytest.param({"newest": 1}, ["Alpha", "Beta", "Gamma"], id="slice"),
        pytest.param({"nth_on_shelf": 1}, ["Beta", "Delta"], id="window"),
        pytest.param({"genre_count": 2}, ["Beta", "Delta", "Gamma"], id="grouping"),
        pytest.param(
            {"last_on_shelf": 1},
            ["Alpha", "Gamma"],
            id="distinct-on",
            marks=pytest.mark.pg,
        ),
    ],
)
def test_not_reads_an_arm_computed_from_many_rows_whole(
    leaf: JSONObject,
    titles: list[str],
    *,
    held: bool,
) -> None:
    """A slice, a rank, a grouping or a ``DISTINCT ON`` keeps its rows: ``not`` is a ``NOT IN``.

    A test on one book inside such an arm would make every book the newest, the first of its
    shelf; an arm holding one, here as an ``or`` arm after a title no book has, would have a
    planner compute it again for every book.
    """
    _shelve_books()
    arm: JSONObject = {"or_": [{"title": {"exact": "None"}}, leaf]} if held else leaf
    kept, sql = _ask({"not_": arm})
    assert kept == titles
    assert 'WHERE NOT ("library_book"."id" IN (SELECT ' in sql, sql
    assert "EXISTS(" not in sql, sql


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("named", "titles"),
    [("x", ["Beta", "Gamma"]), ("Beta", ["Alpha", "Delta", "Gamma"])],
)
def test_not_reads_a_set_operation_whole(named: str, titles: list[str]) -> None:
    """Django refuses a filter on a set operation, so ``not`` over a ``union()`` is a ``NOT IN``."""
    _shelve_books()
    kept, sql = _ask({"not_": {"either": named}})
    assert kept == titles
    assert "EXISTS(" not in sql, sql


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("arms", "titles"),
    [
        pytest.param([_ALPHA, _X], ["Alpha", "Delta"], id="overlapping-columns"),
        pytest.param([{"tagged": "any"}, _ALPHA], ["Alpha", "Beta", "Delta"], id="repeating-join"),
        pytest.param([{"not_": _X}, _ALPHA], ["Alpha", "Beta", "Gamma"], id="not"),
        pytest.param([{"newest": 1}, _ALPHA], ["Alpha", "Delta"], id="slice"),
        pytest.param([_BETA, {"newest": 2}], ["Beta", "Delta", "Gamma"], id="slice-last"),
        pytest.param([{"nth_on_shelf": 1}, _ALPHA], ["Alpha", "Gamma"], id="window"),
        pytest.param([{"genre_count": 1}, _ALPHA], ["Alpha", "Beta", "Delta"], id="grouping"),
        pytest.param([{"either": "y"}, _ALPHA], ["Alpha", "Gamma"], id="set-operation"),
        pytest.param([{"locked": "Gamma"}, _ALPHA], ["Alpha", "Gamma"], id="locked"),
        pytest.param([_BETA, {"locked": "Gamma"}], ["Beta", "Gamma"], id="locked-last"),
        pytest.param(
            [{"last_on_shelf": 1}, _ALPHA],
            ["Alpha", "Beta", "Delta"],
            id="distinct-on",
            marks=pytest.mark.pg,
        ),
    ],
)
def test_or_is_one_membership_in_the_union_of_its_arms(
    arms: list[JSONObject],
    titles: list[str],
) -> None:
    """``or`` keeps a book either arm holds, once, through one ``IN`` over a ``UNION ALL``."""
    _shelve_books()
    kept, sql = _ask({"or_": [*arms]})
    assert kept == titles
    assert 'WHERE "library_book"."id" IN (' in sql, sql
    assert " UNION ALL " in sql, sql
    assert " OR " not in sql, sql


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("arms", "titles"),
    [
        pytest.param([_X], ["Alpha", "Delta"], id="one"),
        pytest.param([_X, {}], ["Alpha", "Delta"], id="one-beside-an-inert-one"),
        pytest.param([{"newest": 1}], ["Delta"], id="one-slice"),
        pytest.param(
            [{"last_on_shelf": 1}],
            ["Beta", "Delta"],
            id="one-distinct-on",
            marks=pytest.mark.pg,
        ),
    ],
)
def test_or_of_one_constraining_arm_is_that_arm(arms: list[JSONObject], titles: list[str]) -> None:
    """One arm needs no union; an inert arm beside it widens nothing."""
    _shelve_books()
    kept, sql = _ask({"or_": [*arms]})
    assert kept == titles
    assert " UNION ALL " not in sql, sql


@pytest.mark.django_db
@pytest.mark.parametrize(
    "where",
    [
        pytest.param(_where({"or_": [{}, {}]}), id="or"),
        pytest.param(_where({"or_": []}), id="or-of-none"),
        pytest.param(_where({"not_": {}}), id="not"),
    ],
)
def test_an_operator_of_inert_arms_adds_no_condition(where: JSONObject) -> None:
    """An operator none of whose arms constrains keeps every book, in a statement with no test."""
    _shelve_books()
    schema = _holder(_BookArms, model=models.Book, label="title")
    with CaptureQueriesContext(connection) as queries:
        payload = _post(schema, where, label="title")
    assert payload == _expected(_BOOKS, universe=_BOOKS), payload
    assert not [sql for sql in captured_sql(queries) if " WHERE " in sql]


@pytest.mark.django_db
@pytest.mark.parametrize("last", [False, True], ids=["first", "last"])
@pytest.mark.parametrize("raw", list(_RAW))
def test_or_keeps_a_raw_sql_arm_apart_from_the_union(raw: str, *, last: bool) -> None:
    """A raw-SQL arm is a membership of its own, whichever part of the arm holds the SQL.

    The table it names is the outer row there, so a union holding it is read again for every
    book, the other arms with it.
    """
    _shelve_books()
    arms: list[JSONObject] = [{"raw": raw}, _ALPHA, _BETA]
    kept, sql = _ask({"or_": [*reversed(arms)] if last else [*arms]})
    assert kept == ["Alpha", "Beta", "Gamma"]
    assert sql.count(" UNION ALL ") == 1, sql
    assert sql.count(" OR ") == 1, sql
    union_side = next(side for side in sql.split(" OR ") if " UNION ALL " in side)
    assert "library_book.title" not in union_side, sql


@pytest.mark.django_db
def test_or_of_only_raw_sql_arms_is_a_membership_each() -> None:
    """With no arm left for a union, ``or`` is its raw-SQL arms alone."""
    _shelve_books()
    kept, sql = _ask({"or_": [{"raw": "extra-where"}, {"raw": "expression"}]})
    assert kept == ["Gamma"]
    assert " UNION ALL " not in sql, sql


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize(
    ("where", "labels"),
    [
        pytest.param({"or_": [_A, _C]}, ["a", "c"], id="or"),
        pytest.param({"or_": [_A, {"code": {"exact": "Y"}}]}, ["a", "b", "d"], id="or-columns"),
        pytest.param({"or_": [_A]}, ["a"], id="or-of-one"),
        pytest.param({"not_": {"or_": [_A, _C]}}, ["b", "d"], id="not-or"),
        pytest.param({"not_": _A}, ["b", "c", "d"], id="not"),
        pytest.param({"and_": [_A, {"code": {"exact": "X"}}]}, ["a"], id="and"),
    ],
)
def test_logical_arms_of_a_composite_key_model_keep_their_rows(
    where: JSONObject,
    labels: list[str],
) -> None:
    """Each ``or`` arm of a composite-key model is a membership of its own, in a set of key pairs.

    Django 5.2 tests such a membership on SQLite inside the subquery, a test a union does not
    read, so one membership in a union would keep every row.
    """

    class CompositeArms(FilterSet):
        class Meta:
            model = RpCompositeParent
            fields = {"label": ["exact"], "code": ["exact"]}

    with model_tables(RpCompositeParent):
        for label, tenant, code in (
            ("a", 1, "X"),
            ("b", 1, "Y"),
            ("c", 2, "X"),
            ("d", 2, "Y"),
        ):
            RpCompositeParent.objects.create(tenant_id=tenant, code=code, label=label)
        schema = _holder(CompositeArms, model=RpCompositeParent, label="label")
        with CaptureQueriesContext(connection) as queries:
            payload = _post(schema, where, label="label")
    assert payload == _expected(
        labels,
        universe=[
            "a",
            "b",
            "c",
            "d",
        ],
    ), payload
    assert not [sql for sql in captured_sql(queries) if " UNION ALL " in sql]


class _ReplicaRouter:
    """Django's documented primary/replica router, its replicas taking turns instead of chance."""

    def __init__(self) -> None:
        self._replicas = cycle(["replica-one", "replica-two"])

    def db_for_read(self, _model: type[Model], **_hints: object) -> str:
        return next(self._replicas)

    def db_for_write(self, _model: type[Model], **_hints: object) -> str:
        return "default"

    def allow_relation(self, _one: Model, _other: Model, **_hints: object) -> bool:
        return True


@strawberry.type
class _Fine:
    """The one query field a schema of mutations needs."""

    ready: bool = True


def _write_kept(way: str, where: JSONObject, using: str) -> list[str]:
    """Write to the books ``where`` keeps on ``using`` (empty: the router's) and return which."""

    def write(info: strawberry.Info[object, object], where: JSON) -> list[str]:
        kept = _BookArms.apply_sync(where, models.Book.objects.using(using or None), info)
        if way == "lock":
            with transaction.atomic(using="default"):
                return sorted(book.title for book in kept.select_for_update())
        every = models.Book.objects.using("default")
        if way == "update":
            kept.update(subtitle="written")
            return sorted(every.filter(subtitle="written").values_list("title", flat=True))
        kept.delete()
        left = every.values_list("title", flat=True)
        return sorted({*_BOOKS} - {*left})

    mutation = type("Mutation", (), {"write": strawberry.mutation(resolver=write)})
    schema = DjangoSchema(
        query=_Fine,
        mutation=strawberry.type(mutation),
        config=strawberry_config(),
    )
    with _MOUNT.serving(schema, DATABASE_ROUTERS=[_ReplicaRouter()]):
        payload = graphql_payload(
            "mutation($where: JSON!) { write(where: $where) }",
            variables={"where": where},
            url="/graphql-filter-logic/",
        )
    assert "errors" not in payload, payload
    return [json_str(title) for title in json_list(payload, "data", "write")]


@pytest.mark.django_db
@pytest.mark.parametrize("using", ["", "default"], ids=["routed", "pinned"])
@pytest.mark.parametrize("way", ["update", "delete", "lock"])
@pytest.mark.parametrize(
    ("where", "titles"),
    [
        pytest.param({"or_": [_ALPHA, _BETA]}, ["Alpha", "Beta"], id="or"),
        pytest.param({"or_": [{"newest": 1}, _ALPHA]}, ["Alpha", "Delta"], id="or-slice"),
        pytest.param({"or_": [{"locked": "Gamma"}, _ALPHA]}, ["Alpha", "Gamma"], id="or-locked"),
        pytest.param(
            {"or_": [{"last_on_shelf": 1}, _ALPHA]},
            ["Alpha", "Beta", "Delta"],
            id="or-distinct-on",
            marks=pytest.mark.pg,
        ),
        pytest.param(
            {"or_": [{"routed": "router"}, _ALPHA]},
            ["Alpha", "Gamma"],
            id="or-routed-arm",
        ),
        pytest.param(
            {"or_": [_ALPHA, {"routed": "default"}]},
            ["Alpha", "Gamma"],
            id="or-pinned-arm",
        ),
        pytest.param({"not_": _ALPHA}, ["Beta", "Delta", "Gamma"], id="not"),
        pytest.param({"not_": {"newest": 1}}, ["Alpha", "Beta", "Gamma"], id="not-slice"),
        pytest.param(
            {"not_": {"routed": "router"}},
            ["Alpha", "Beta", "Delta"],
            id="not-routed-arm",
        ),
        pytest.param(
            {"not_": {"routed": "default"}},
            ["Alpha", "Beta", "Delta"],
            id="not-pinned-arm",
        ),
    ],
)
def test_a_write_reaches_the_kept_rows_behind_a_replica_router(
    where: JSONObject,
    titles: list[str],
    way: str,
    using: str,
) -> None:
    """The rows a filter keeps stay the router's to place: a write takes them to the primary.

    Each read asks the router again and may be sent to another replica, so an arm pinned to an
    answer it gave while the filter was composed is refused by the primary's statement.
    """
    _shelve_books()
    assert _write_kept(way, where, using) == titles


@pytest.mark.django_db
@pytest.mark.parametrize("arms", [501, 750])
def test_or_answers_more_arms_than_one_union_takes(arms: int) -> None:
    """SQLite takes 500 terms in one compound statement, so more arms are more unions."""
    _shelve_books()
    absent: list[JSONObject] = [
        {"title": {"exact": f"absent-{number}"}} for number in range(arms - 2)
    ]
    kept, sql = _ask({"or_": [_ALPHA, *absent, _X]})
    assert kept == ["Alpha", "Delta"]
    assert sql.count(" UNION ALL ") == arms - 2, sql
    # A union takes a plain arm as it is, not one subquery down.
    assert sql.count("SELECT ") == arms + 1, sql
    assert sql.count(" OR ") == 1, sql


@pytest.mark.django_db
@pytest.mark.parametrize(
    "where",
    [
        {"not_": {"elsewhere": "Alpha"}},
        {"or_": [{"not_": {"elsewhere": "Alpha"}}, _X]},
        {"or_": [{"elsewhere": "Alpha"}, _X]},
        {"or_": [_X, {"elsewhere": "Alpha"}]},
        {"or_": [_X, _ALPHA, {"elsewhere": "Alpha"}]},
    ],
    ids=[
        "not",
        "not-in-or",
        "or-first",
        "or-second",
        "or-third",
    ],
)
def test_an_arm_of_another_databases_rows_is_refused(where: JSONObject) -> None:
    """Django's refusal of a subquery over another database stands: its keys name other rows."""
    _shelve_books()
    payload = _post(_holder(_BookArms, model=models.Book, label="title"), where, label="title")
    message = json_str(json_at(payload, "errors", 0, "message"))
    assert message.startswith("Subqueries aren't allowed across different databases."), payload


class _ShelfArms(FilterSet):
    """Shelves by a test on their books."""

    books = RelatedFilter(_BookArms, field_name="books")

    class Meta:
        model = models.Shelf
        fields = {"code": ["exact"]}


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("test", "codes"),
    [
        pytest.param({"some": {"not_": _X}}, ["far", "near"], id="some-not"),
        pytest.param({"none": {"not_": _X}}, ["bare"], id="none-not"),
        pytest.param({"every": {"not_": _ALPHA}}, ["bare", "far"], id="every-not"),
        pytest.param({"some": {"or_": [_ALPHA, {"newest": 1}]}}, ["far", "near"], id="some-or"),
        pytest.param({"none": {"or_": [_ALPHA, _BETA]}}, ["bare", "far"], id="none-or"),
        pytest.param({"every": {"or_": [_X, _BETA]}}, ["bare", "near"], id="every-or"),
        pytest.param({"every": {"not_": {"nth_on_shelf": 2}}}, ["bare"], id="every-not-window"),
    ],
)
def test_logical_arms_compose_inside_a_relation_test(test: JSONObject, codes: list[str]) -> None:
    """``some`` / ``none`` / ``every`` count the books their child's logical arms keep."""
    _shelve_books()
    rows_node(models.Book)
    kept, _sql = _ask({"books": test}, _ShelfArms, "code")
    assert kept == codes


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("quantifier", "codes"),
    [("some", ["bare", "far"]), ("none", ["near"]), ("every", ["far", "near"])],
)
def test_not_of_a_relation_test_is_a_not_exists(quantifier: str, codes: list[str]) -> None:
    """The one-row limit of the ``EXISTS`` a relation test compiles to is no slice of the arm."""
    _shelve_books()
    rows_node(models.Book)
    kept, sql = _ask({"not_": {"books": {quantifier: _ALPHA}}}, _ShelfArms, "code")
    assert kept == codes
    assert "WHERE NOT (EXISTS(" in sql, sql


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("quantifier", "codes"),
    [("some", ["far", "near"]), ("none", ["bare"]), ("every", ["bare", "near"])],
)
def test_not_of_unpinned_rows_is_a_not_exists_inside_a_relation_test(
    quantifier: str,
    codes: list[str],
) -> None:
    """Rows no alias pins are read where the outer statement runs, whatever alias pins that."""
    _shelve_books()
    rows_node(models.Book)
    where: JSONObject = {"books": {quantifier: {"not_": {"routed": "router"}}}}
    kept, sql = _ask(where, _ShelfArms, "code")
    assert kept == codes
    assert "NOT (EXISTS(" in sql, sql
    assert "NOT IN" not in sql, sql
    assert 'NOT (U0."id" IN' not in sql, sql
