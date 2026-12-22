"""Live keyset ordering over consumer visibility hooks and a multi-column ForeignObject.

A holder isolates a Periodical type with and without a row-hiding hook, so the
same flat/nested order input proves nullable-value refusal and identity-hook
acceptance. The shipped Periodical type cannot switch its visibility contract
within one request, so these consumer declarations run on the test mount.

For the accepted ForeignObject carrier order, the shipped ShelfLabel link has a
relation carrier and a hiding Shelf target. The existing LnkPairChild fixture
supplies two non-null scalar carriers instead, with the same real Django query,
connection pipeline and HTTP view. Its fixture table lifecycle remains explicit.

A consumer ``get_queryset`` order is the page's effective order too: a JSON
column is refused by name, and a relation itself, a related path through an
optional or multivalued relation or a ``GenericForeignKey``, or an annotation alias
as no anchorable column, beside controls ordering the same holders by a scalar
column, annotated or not. On a multi-table child the primary key is the parent link:
the pk tiebreaker the connection appends, and a ``pk`` term, page as that column, and
a relation primary key declared in ``Meta.cursor_field`` as ``pk`` or by its attname
(a parent link, a one-to-one key) anchors the declared order.
"""

import datetime
import uuid
from collections.abc import Mapping

import pytest
import strawberry
from apps.library.models import (
    Issue,
    LendingDesk,
    MembershipCard,
    Patron,
    PatronProfile,
    Periodical,
    TaggedItem,
)
from apps.scalars.models import ScalarSpecimen
from django.contrib.contenttypes.models import ContentType
from django.db import connection
from django.db.models import Count, F, Model, QuerySet
from django.test.utils import CaptureQueriesContext
from graphql_client import (
    JSONObject,
    SchemaMount,
    json_at,
    json_int,
    json_list,
    json_object,
    json_str,
)
from strategy_schemas import make_django_type

from django_strawberry_framework import (
    DjangoConnectionField,
    DjangoSchema,
    DjangoType,
    finalize_django_types,
    strawberry_config,
)
from django_strawberry_framework.orders import OrderSet, RelatedOrder
from tests.optimizer._link_models import LnkPairChild, link_fixture_tables

pytestmark = pytest.mark.usefixtures("private_registry")


_MOUNT = SchemaMount(__name__, "graphql-keyset-order/")
urlpatterns = _MOUNT.urlpatterns


_post = _MOUNT.payload


def _names(page: JSONObject) -> list[str]:
    return [json_str(edge, "node", "name") for edge in json_list(page, "edges")]


def _related_order_query(spelling: str) -> str:
    """One-row ``issues`` page ordered by the periodical's name (``flat`` or ``nested``), then number."""
    term = "periodicalName: ASC" if spelling == "flat" else "periodical: { name: ASC }"
    return (
        "query ($after: String) { issues(first: 1, after: $after, orderBy: [{ "
        + term
        + " }, { number: DESC }]) { edges { node { title } } "
        + "pageInfo { hasNextPage endCursor } } }"
    )


def _related_order_schema(*, hides: bool) -> DjangoSchema:
    """A keyset ``issues`` connection ordering through ``periodical``, whose type hides ``secret``.

    ``hides=False`` declares the periodical type with no ``get_queryset`` at all.
    """
    attrs: dict[str, object] = {}
    if hides:

        def _hide_secret(
            _cls: type[DjangoType],
            queryset: QuerySet[Periodical],
            _info: object,
            **_kwargs: object,
        ) -> QuerySet[Periodical]:
            return queryset.exclude(name="secret")

        attrs["get_queryset"] = classmethod(_hide_secret)
    make_django_type("OrderedPeriodicalNode", Periodical, ("id", "name"), namespace_extra=attrs)

    class PeriodicalNameOrder(OrderSet):
        class Meta:
            model = Periodical
            fields = ["name"]

    class IssuePeriodicalOrder(OrderSet):
        periodical = RelatedOrder(PeriodicalNameOrder, field_name="periodical")

        class Meta:
            model = Issue
            fields = ["number", "periodical__name"]

    issue_type = make_django_type(
        "RelatedOrderedIssueNode",
        Issue,
        ("id", "number", "title"),
        meta_extra={"cursor_field": ("-number", "id"), "orderset_class": IssuePeriodicalOrder},
    )
    finalize_django_types()

    @strawberry.type
    class Query:
        issues = DjangoConnectionField(issue_type)

    return DjangoSchema(query=Query, config=strawberry_config())


@pytest.mark.django_db
@pytest.mark.parametrize("spelling", ["flat", "nested"])
def test_related_keyset_order_through_a_hiding_target_is_refused_as_nullable(
    spelling: str,
) -> None:
    """Flat and nested related keyset order through a type that hides rows is refused.

    A hidden related row orders as missing, so ``periodical__name`` is nullable
    and cannot anchor a keyset cursor: the connection answers the refusal at its
    own path and serves no page.
    """
    public = Periodical.objects.create(name="public")
    secret = Periodical.objects.create(name="secret")
    Issue.objects.create(periodical=public, number=1, title="Public early issue")
    Issue.objects.create(periodical=public, number=3, title="Public later issue")
    Issue.objects.create(periodical=secret, number=2, title="Hidden issue")
    schema = _related_order_schema(hides=True)

    payload = _post(schema, _related_order_query(spelling))

    assert payload == {
        "data": None,
        "errors": [
            {
                "message": (
                    "This connection uses keyset cursors (Meta.cursor_field), which require "
                    "non-nullable ordering columns; 'periodical__name' is nullable: it is read "
                    "through a relation whose type hides rows, and a hidden related row orders "
                    "as missing. Order by a non-nullable column or paginate under the default "
                    "order."
                ),
                "locations": [{"line": 1, "column": 26}],
                "path": ["issues"],
            },
        ],
    }, payload


@pytest.mark.django_db
@pytest.mark.parametrize("spelling", ["flat", "nested"])
def test_related_keyset_order_through_a_target_hiding_no_rows_seeks_by_both_terms(
    spelling: str,
) -> None:
    """Flat and nested related keyset order through a hook-free type pages every row once.

    The periodical name then the issue number anchor the cursor: each one-row page's
    ``endCursor`` seeks past both terms, so the three issues come back in that order.
    """
    public = Periodical.objects.create(name="public")
    secret = Periodical.objects.create(name="secret")
    Issue.objects.create(periodical=public, number=1, title="Public early issue")
    Issue.objects.create(periodical=public, number=3, title="Public later issue")
    Issue.objects.create(periodical=secret, number=2, title="Hidden issue")
    schema = _related_order_schema(hides=False)
    query = _related_order_query(spelling)

    payload = _post(schema, query)
    assert "errors" not in payload, payload
    first = json_object(payload, "data", "issues")
    assert json_at(first, "edges") == [{"node": {"title": "Public later issue"}}]
    assert json_at(first, "pageInfo", "hasNextPage") is True
    after = json_str(first, "pageInfo", "endCursor")
    payload = _post(schema, query, variables={"after": after})
    assert "errors" not in payload, payload
    second = json_object(payload, "data", "issues")
    assert json_at(second, "edges") == [{"node": {"title": "Public early issue"}}]
    assert json_at(second, "pageInfo", "hasNextPage") is True
    payload = _post(
        schema,
        query,
        variables={"after": json_str(second, "pageInfo", "endCursor")},
    )
    assert "errors" not in payload, payload
    third = json_object(payload, "data", "issues")
    assert json_at(third, "edges") == [{"node": {"title": "Hidden issue"}}]
    assert json_at(third, "pageInfo", "hasNextPage") is False


_PAIR_PAGE = """
query ($after: String) {
  children(first: 2, after: $after, orderBy: [{ parent: ASC }]) {
    edges { node { name } }
    pageInfo { hasNextPage hasPreviousPage endCursor }
  }
}
"""


@pytest.mark.django_db(transaction=True)
def test_foreign_object_keyset_order_seeks_over_all_scalar_carriers() -> None:
    """A carrier-sensitive wire order and seek include both columns and reject another vocabulary."""

    class PairOrder(OrderSet):
        class Meta:
            model = LnkPairChild
            fields = ["parent", "name"]

    pair_type = make_django_type(
        "OrderedPairNode",
        LnkPairChild,
        ("id", "name"),
        meta_extra={"cursor_field": ("id",), "orderset_class": PairOrder},
    )
    finalize_django_types()

    @strawberry.type
    class Query:
        children = DjangoConnectionField(pair_type)

    schema = DjangoSchema(query=Query, config=strawberry_config())
    with link_fixture_tables(connection):
        # Move the lower-pk a2 behind a3 by the second carrier. Both (1, A)
        # and (1, B) parents exist, so only the carrier order distinguishes them.
        assert LnkPairChild.objects.filter(name="a2").update(p_code="B") == 1
        LnkPairChild.objects.create(p_tenant=0, p_code="Z", name="z9")
        first_payload = _post(schema, _PAIR_PAGE)
        assert "errors" not in first_payload, first_payload
        first = json_object(first_payload, "data", "children")
        assert _names(first) == ["z9", "a1"]
        assert json_at(first, "pageInfo", "hasNextPage") is True
        assert json_at(first, "pageInfo", "hasPreviousPage") is False
        cursor = json_str(first, "pageInfo", "endCursor")

        with CaptureQueriesContext(connection) as captured:
            second_payload = _post(schema, _PAIR_PAGE, variables={"after": cursor})
        assert "errors" not in second_payload, second_payload
        second = json_object(second_payload, "data", "children")
        assert _names(second) == ["a3", "a2"]
        assert json_at(second, "pageInfo", "hasNextPage") is True
        assert json_at(second, "pageInfo", "hasPreviousPage") is True
        (seek,) = [
            entry["sql"]
            for entry in captured.captured_queries
            if 'FROM "products_lnkpairchild"' in entry["sql"]
        ]
        where = seek.split(" WHERE ", 1)[1].split(" ORDER BY ", 1)[0]
        assert '"p_tenant"' in where, seek
        assert '"p_code"' in where, seek

        third_payload = _post(
            schema,
            _PAIR_PAGE,
            variables={"after": json_str(second, "pageInfo", "endCursor")},
        )
        assert "errors" not in third_payload, third_payload
        third = json_object(third_payload, "data", "children")
        assert _names(third) == ["b1"]
        assert json_at(third, "pageInfo", "hasNextPage") is False
        assert json_at(third, "pageInfo", "hasPreviousPage") is True

        replayed = _post(
            schema,
            _PAIR_PAGE.replace("parent: ASC", "name: ASC"),
            variables={"after": cursor},
        )
        assert replayed["data"] is None, replayed
        assert len(json_list(replayed, "errors")) == 1
        assert json_at(replayed, "errors", 0, "path") == ["children"]
        assert json_str(replayed, "errors", 0, "message") == (
            "Argument 'after' contains an invalid cursor for this connection."
        )


def _hook_ordered_keyset_schema(
    model: type[Model],
    fields: tuple[str, ...],
    hook_order: tuple[str | F, ...],
    *,
    annotations: Mapping[str, Count] | None = None,
) -> DjangoSchema:
    """A keyset connection (``cursor_field = ("id",)``) whose ``get_queryset`` orders by ``hook_order``.

    The hook's order is the page's effective order, so the cursor vocabulary is
    derived from it entry by entry. ``annotations`` are applied first, so an entry
    may name one of their aliases.
    """

    def _ordered(
        _cls: type[DjangoType],
        queryset: QuerySet[Model],
        _info: object,
        **_kwargs: object,
    ) -> QuerySet[Model]:
        return queryset.annotate(**(annotations or {})).order_by(*hook_order)

    node_type = make_django_type(
        "HookOrderedNode",
        model,
        fields,
        meta_extra={"cursor_field": ("id",)},
        namespace_extra={"get_queryset": classmethod(_ordered)},
    )
    finalize_django_types()

    @strawberry.type
    class Query:
        rows = DjangoConnectionField(node_type)

    return DjangoSchema(query=Query, config=strawberry_config())


_JSON_ORDER_REFUSAL = (
    "This connection uses keyset cursors (Meta.cursor_field), which require portable "
    "ordering semantics; 'payload' is a JSONField, whose ordering differs between database "
    "backends. Order by a scalar column or paginate under the default order."
)


def _seed_two_specimens() -> None:
    """Two specimens whose ``-label`` order is the reverse of their pk order."""
    for index, label in enumerate(("alpha", "bravo")):
        ScalarSpecimen.objects.create(
            label=label,
            occurred_on=datetime.date(2024, 1, 1),
            occurred_at=datetime.datetime(2024, 1, 1, tzinfo=datetime.timezone.utc),
            occurred_time=datetime.time(8),
            payload={"rank": index},
            external_id=uuid.UUID(int=index + 1),
        )


@pytest.mark.django_db
def test_keyset_hook_order_by_a_json_column_is_refused() -> None:
    """A JSON column cannot anchor a keyset cursor: its ordering differs between backends.

    The refusal names the column and the request has no page, rather than one
    whose cursors would seek differently on another database.
    """
    _seed_two_specimens()
    payload = _post(
        _hook_ordered_keyset_schema(ScalarSpecimen, ("id", "label"), ("payload", "id")),
        "{ rows(first: 1) { edges { node { label } } } }",
    )
    assert payload["data"] is None, payload
    assert [
        (json_at(error, "message"), json_at(error, "path"))
        for error in json_list(payload, "errors")
    ] == [(_JSON_ORDER_REFUSAL, ["rows"])]


@pytest.mark.django_db
def test_keyset_hook_order_by_a_scalar_column_of_the_same_model_pages() -> None:
    """The control: the same holder ordered by the scalar ``label`` pages both rows by cursor.

    The hook orders by ``-label``, against pk order, so the cursor seeks under the
    hook's own column.
    """
    _seed_two_specimens()
    schema = _hook_ordered_keyset_schema(ScalarSpecimen, ("id", "label"), ("-label", "id"))
    query = (
        "query ($after: String) { rows(first: 1, after: $after) "
        "{ edges { node { label } } pageInfo { hasNextPage endCursor } } }"
    )
    first = _post(schema, query)
    assert "errors" not in first, first
    page = json_object(first, "data", "rows")
    assert json_at(page, "edges") == [{"node": {"label": "bravo"}}]
    assert json_at(page, "pageInfo", "hasNextPage") is True
    second = _post(schema, query, variables={"after": json_str(page, "pageInfo", "endCursor")})
    assert "errors" not in second, second
    page = json_object(second, "data", "rows")
    assert json_at(page, "edges") == [{"node": {"label": "alpha"}}]
    assert json_at(page, "pageInfo", "hasNextPage") is False


_DESK_PAGE = (
    "query ($first: Int, $last: Int, $after: String, $before: String) { rows(first: $first, "
    "last: $last, after: $after, before: $before) { edges { node { windowCount } } "
    "pageInfo { hasNextPage hasPreviousPage startCursor endCursor } } }"
)


def _desk_windows(payload: JSONObject) -> list[int]:
    assert "errors" not in payload, payload
    return [
        json_int(edge, "node", "windowCount")
        for edge in json_list(payload, "data", "rows", "edges")
    ]


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("hook_order", "expected"),
    [
        (
            ("name",),
            [
                2,
                4,
                1,
                3,
            ],
        ),
        (
            ("-window_count", "pk"),
            [
                4,
                3,
                2,
                1,
            ],
        ),
    ],
    ids=["tiebreaker-appended", "pk-alias-written"],
)
def test_keyset_hook_order_on_a_multi_table_child_ends_in_its_parent_link(
    hook_order: tuple[str, ...],
    expected: list[int],
) -> None:
    """A child's primary key is its parent link, which the order reads as its own column.

    ``LendingDesk``'s key is the ``venue_ptr`` one-to-one link, so the pk tiebreaker the
    connection appends to a non-unique order is ``venue_ptr_id`` and a ``pk`` term names
    the same column: both anchor the cursor, and the pages forward from ``after:`` and
    backward from ``before:`` serve every desk once in that order.
    """
    _seed_desks()
    schema = _hook_ordered_keyset_schema(LendingDesk, ("name", "window_count"), hook_order)
    head = _post(schema, _DESK_PAGE, variables={"first": 2})
    tail = _post(
        schema,
        _DESK_PAGE,
        variables={"first": 2, "after": json_str(head, "data", "rows", "pageInfo", "endCursor")},
    )
    assert [_desk_windows(head), _desk_windows(tail)] == [expected[:2], expected[2:]]
    assert json_at(tail, "data", "rows", "pageInfo", "hasNextPage") is False
    back = _post(
        schema,
        _DESK_PAGE,
        variables={"last": 2, "before": json_str(tail, "data", "rows", "pageInfo", "startCursor")},
    )
    assert _desk_windows(back) == expected[:2]
    assert json_at(back, "data", "rows", "pageInfo", "hasPreviousPage") is False


def _seed_desks() -> None:
    for name, windows in (
        ("b", 1),
        ("a", 2),
        ("c", 3),
        ("a", 4),
    ):
        LendingDesk.objects.create(name=name, window_count=windows)


def _seed_profiles() -> None:
    for code in (
        "p1",
        "p2",
        "p3",
        "p4",
    ):
        PatronProfile.objects.create(patron=Patron.objects.create(name=code), postal_code=code)


@pytest.mark.django_db
@pytest.mark.parametrize(
    (
        "model",
        "cursor_field",
        "label",
        "expected",
    ),
    [
        (
            LendingDesk,
            ("-window_count", "pk"),
            "windowCount",
            [
                4,
                3,
                2,
                1,
            ],
        ),
        (
            LendingDesk,
            ("name", "venue_ptr_id"),
            "windowCount",
            [
                2,
                4,
                1,
                3,
            ],
        ),
        (
            PatronProfile,
            ("pk",),
            "postalCode",
            [
                "p1",
                "p2",
                "p3",
                "p4",
            ],
        ),
    ],
    ids=["multi-table-child-pk", "multi-table-child-attname", "one-to-one-key-pk"],
)
def test_declared_keyset_order_ending_in_a_relation_primary_key_pages(
    model: type[Model],
    cursor_field: tuple[str, ...],
    label: str,
    expected: list[object],
) -> None:
    """A relation primary key declared as ``pk`` or by its attname is the cursor's unique column.

    ``LendingDesk``'s key is its ``venue_ptr`` parent link and ``PatronProfile``'s its
    ``patron`` one-to-one key; either spelling orders by the key column itself, so the
    declared order pages every row once forward from ``after:`` and back from ``before:``.
    """
    if model is LendingDesk:
        _seed_desks()
    else:
        _seed_profiles()
    node_type = make_django_type(
        "DeclaredKeyNode",
        model,
        ("name", "window_count") if model is LendingDesk else ("postal_code",),
        meta_extra={"cursor_field": cursor_field},
    )
    finalize_django_types()

    @strawberry.type
    class Query:
        rows = DjangoConnectionField(node_type)

    schema = DjangoSchema(query=Query, config=strawberry_config())
    query = _DESK_PAGE.replace("windowCount", label)

    def _labels(payload: JSONObject) -> list[object]:
        assert "errors" not in payload, payload
        return [
            json_at(edge, "node", label) for edge in json_list(payload, "data", "rows", "edges")
        ]

    head = _post(schema, query, variables={"first": 2})
    tail = _post(
        schema,
        query,
        variables={"first": 2, "after": json_str(head, "data", "rows", "pageInfo", "endCursor")},
    )
    assert [_labels(head), _labels(tail)] == [expected[:2], expected[2:]]
    back = _post(
        schema,
        query,
        variables={"last": 2, "before": json_str(tail, "data", "rows", "pageInfo", "startCursor")},
    )
    assert _labels(back) == expected[:2]


_UNANCHORED_ORDER_REFUSAL = (
    "This connection uses keyset cursors (Meta.cursor_field), which require every ordering "
    "entry to be a database column; the requested order cannot anchor stable cursors. Remove "
    "the unsupported orderBy entry or paginate under the default order."
)


def _seed_patrons_with_one_card() -> None:
    ada = Patron.objects.create(name="Ada")
    Patron.objects.create(name="Grace")
    MembershipCard.objects.create(patron=ada, barcode="CARD-1")


@pytest.mark.django_db
@pytest.mark.parametrize(
    "hook_order",
    [("card__barcode", "id"), ("loans__note", "id")],
    ids=["optional-reverse-one-to-one", "multivalued-reverse-fk"],
)
def test_keyset_hook_order_through_an_optional_or_multivalued_relation_is_refused(
    hook_order: tuple[str, ...],
) -> None:
    """A related order path a value cursor cannot anchor is refused, not paged wrongly.

    ``card__barcode`` crosses a reverse one-to-one a patron may lack (a missing
    card orders as NULL), and ``loans__note`` crosses a reverse FK that repeats
    the patron once per loan; neither yields one stable value per row.
    """
    _seed_patrons_with_one_card()
    payload = _post(
        _hook_ordered_keyset_schema(Patron, ("id", "name"), hook_order),
        "{ rows(first: 1) { edges { node { name } } } }",
    )
    assert payload["data"] is None, payload
    assert [
        (json_at(error, "message"), json_at(error, "path"))
        for error in json_list(payload, "errors")
    ] == [(_UNANCHORED_ORDER_REFUSAL, ["rows"])]


@pytest.mark.django_db
def test_keyset_hook_order_by_a_relation_itself_is_refused() -> None:
    """A relation names no column a cursor can carry, even a required forward FK.

    ``periodical`` is reached with no hop at all, so the path is sound; the
    relation itself is refused by the same message as any other unanchorable entry,
    while ``periodical__name`` through the same FK pages (the related-order test).
    """
    periodical = Periodical.objects.create(name="public")
    Issue.objects.create(periodical=periodical, number=1, title="Only issue")
    payload = _post(
        _hook_ordered_keyset_schema(Issue, ("id", "title"), ("periodical", "id")),
        "{ rows(first: 1) { edges { node { title } } } }",
    )
    assert payload["data"] is None, payload
    assert [
        (json_at(error, "message"), json_at(error, "path"))
        for error in json_list(payload, "errors")
    ] == [(_UNANCHORED_ORDER_REFUSAL, ["rows"])]


@pytest.mark.django_db
def test_keyset_hook_order_through_a_generic_foreign_key_is_refused() -> None:
    """A path through a ``GenericForeignKey`` names no column a cursor can carry.

    Django's ``order_by`` refuses the string spelling at the call; an ``F()`` is not
    resolved until the query compiles, so the hook returns it and the keyset boundary
    refuses it by the same message as any other unanchorable entry.
    """
    periodical = Periodical.objects.create(name="public")
    TaggedItem.objects.create(
        tag="kept",
        content_type=ContentType.objects.get_for_model(Periodical),
        object_id=periodical.pk,
    )
    payload = _post(
        _hook_ordered_keyset_schema(
            TaggedItem,
            ("id", "tag"),
            (F("content_object__name"), "id"),
        ),
        "{ rows(first: 1) { edges { node { tag } } } }",
    )
    assert payload["data"] is None, payload
    assert [
        (json_at(error, "message"), json_at(error, "path"))
        for error in json_list(payload, "errors")
    ] == [(_UNANCHORED_ORDER_REFUSAL, ["rows"])]


@pytest.mark.django_db
def test_keyset_hook_order_by_an_annotation_alias_is_refused() -> None:
    """An annotation alias names no model column, so a value cursor cannot anchor it.

    The hook annotates ``loan_count`` and orders by it; the alias resolves to no
    field on the model and is refused by the same message as any other expression
    order.
    """
    _seed_patrons_with_one_card()
    payload = _post(
        _hook_ordered_keyset_schema(
            Patron,
            ("id", "name"),
            ("loan_count", "id"),
            annotations={"loan_count": Count("loans")},
        ),
        "{ rows(first: 1) { edges { node { name } } } }",
    )
    assert payload["data"] is None, payload
    assert [
        (json_at(error, "message"), json_at(error, "path"))
        for error in json_list(payload, "errors")
    ] == [(_UNANCHORED_ORDER_REFUSAL, ["rows"])]


@pytest.mark.django_db
@pytest.mark.parametrize(
    "annotations",
    [None, {"loan_count": Count("loans")}],
    ids=["plain", "annotated"],
)
def test_keyset_hook_order_by_the_patrons_own_column_pages(
    annotations: Mapping[str, Count] | None,
) -> None:
    """The control: the same holder ordered by the patron's own ``name`` pages both rows.

    The annotated row carries the alias the refused row orders by, so only ordering
    by the alias is refused, not an annotated hook queryset.
    """
    _seed_patrons_with_one_card()
    query = (
        "query ($after: String) { rows(first: 1, after: $after) "
        "{ edges { node { name } } pageInfo { hasNextPage endCursor } } }"
    )
    schema = _hook_ordered_keyset_schema(
        Patron,
        ("id", "name"),
        ("-name", "id"),
        annotations=annotations,
    )
    first = _post(schema, query)
    assert "errors" not in first, first
    assert _names(json_object(first, "data", "rows")) == ["Grace"]
    second = _post(
        schema,
        query,
        variables={"after": json_str(first, "data", "rows", "pageInfo", "endCursor")},
    )
    assert "errors" not in second, second
    assert _names(json_object(second, "data", "rows")) == ["Ada"]
