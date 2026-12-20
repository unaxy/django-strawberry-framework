"""Package-side keyset connection tests for cursor state, window fallbacks and planner helpers.

Covers class-cached cursor state, defensive window fallbacks, order-state derivation,
and nested-planner helpers.

Consumer-visible keyset behaviour lives in
``examples/fakeshop/test_query/test_keyset_api.py`` (root and nested
round-trips, resolver-contract refusals over HTTP, and the async slicer colour
on ``/graphql-async/``). Pagination bound errors on the shipped keyset field
live in ``examples/fakeshop/test_query/test_connection_pagination_api.py``.

The private contracts in this module include:

- The generated connection class's ``_dst_keyset_state`` slot (identity cache
  and the offset-type ``None`` sentinel). The live sibling is
  ``test_root_keyset_first_page_orders_by_cursor_field``. A ``cursor_field``
  type with no ``Meta.connection`` still caches the declared vocabulary here;
  the assertion is the private class slot, not a GraphQL payload.
- ``declared_cursor_state_for_definition`` lookup, including a ``None``
  definition.
- Defensive ``_WindowedConnectionRows`` arms the walker never plans: ``last``
  over a window wrapper, and a counted keyset window missing the seek-count
  annotation. Nested ``last:`` / ``before:`` over HTTP fall back before a
  wrapper is built
  (``test_nested_keyset_backward_falls_back_per_parent_with_same_cursors``).
- ``_keyset_order_state`` derivation (``plans.py::effective_cursor_state``)
  with hand-built states: column-object reuse. The expression, NULLS-positioned,
  nullable-column, JSON-column, optional-or-multivalued related-path and
  annotation-alias refusals are live through a consumer ``get_queryset`` order
  (``test_unanchorable_hook_order_raises_the_root_keyset_error_nested``,
  ``test_nullable_hook_order_column_raises_the_root_keyset_error_nested``,
  ``test_keyset_order_terms_api.py::test_keyset_hook_order_by_a_json_column_is_refused``,
  ``test_keyset_order_terms_api.py::test_keyset_hook_order_through_an_optional_or_multivalued_relation_is_refused``,
  ``test_keyset_order_terms_api.py::test_keyset_hook_order_by_an_annotation_alias_is_refused``),
  and related-path acceptance too
  (``test_root_keyset_order_by_related_path_seeks_via_annotation``).
- Pure ``plans.py`` helper ``_resolve_order_path_field``
  (including detached / virtual fields, and the ``LendingDesk.venue_ptr``
  parent link no keyset type orders through).
- Nested-planner ``_keyset_window_slice_from_arguments`` returning ``None`` /
  ``UnwindowableConnection`` (the walker swallows those internally). Live
  nested first/after/last rows pin the consumer consequence.

Related-value visibility and ForeignObject carrier paging have HTTP owners in
``examples/fakeshop/test_query/test_keyset_order_terms_api.py``. Exact derived
CursorColumn names, private column identities and helper fallback return values
remain package contracts.
"""

from types import SimpleNamespace
from typing import TYPE_CHECKING

import pytest
import strawberry
from apps.library.models import Issue, LendingDesk, Patron, Periodical
from django.contrib.auth.models import AnonymousUser
from django.db.models import Model
from django.http import HttpRequest
from strategy_schemas import make_django_type
from strawberry.schema.config import StrawberryConfig

from django_strawberry_framework import (
    DjangoConnectionField,
    DjangoSchema,
    DjangoType,
    finalize_django_types,
    strawberry_config,
)
from django_strawberry_framework.connection import (
    DjangoConnection,
    _connection_type_for,
    _keyset_order_state,
    _resolve_from_window,
    _resolve_keyset_connection,
    _WindowedConnectionRows,
)
from django_strawberry_framework.keyset import (
    CursorColumn,
    CursorState,
    cursor_columns_for,
    declared_cursor_state_for_definition,
    encode_keyset_cursor,
)
from django_strawberry_framework.optimizer.nested_planner import (
    _keyset_window_slice_from_arguments,
)
from django_strawberry_framework.optimizer.plans import (
    WINDOW_ROW_NUMBER,
    WINDOW_TOTAL_COUNT,
    PlannedWindow,
    _resolve_order_path_field,
)
from django_strawberry_framework.orders import Ordering, OrderSet, RelatedOrder
from django_strawberry_framework.utils.connections import (
    ConnectionWindowBounds,
    UnwindowableConnection,
)
from django_strawberry_framework.utils.typing import graphql_fields, graphql_type_of
from tests._info import make_info, raw_info_of

if TYPE_CHECKING:
    from graphql import GraphQLResolveInfo

ISSUE_ORDER = ("-number", "id")


pytestmark = pytest.mark.usefixtures("isolate_global_registry")


def _make_issue_type(name: str = "KeysetIssueNode", **meta_extra: object) -> type[DjangoType]:
    return make_django_type(
        name,
        Issue,
        ("id", "number", "title"),
        meta_extra={
            "cursor_field": ISSUE_ORDER,
            "connection": {"total_count": True},
            **meta_extra,
        },
    )


def _issue_connection_of(node_type: type[DjangoType]) -> type[DjangoConnection[DjangoType]]:
    """The generated connection class over ``node_type``, an ``Issue`` node."""
    return _connection_type_for(node_type, node_type.__django_strawberry_definition__)


def _issue_state(issue_type: type) -> CursorState | None:
    finalize_django_types()
    return _issue_connection_of(issue_type)._dst_keyset_state


def _issue_connection_info(
    issue_type: type[DjangoType],
    selections: str,
) -> strawberry.Info[object, object]:
    """Build private-wrapper Info from the actual published Issue connection metadata.

    The planted window states cannot be produced by the public planner, but
    observer selection still follows the native schema's field definitions.
    """

    @strawberry.type
    class Query:
        issues = DjangoConnectionField(issue_type)

    schema = DjangoSchema(query=Query, config=strawberry_config(relay_max_results=100))
    parent_type = schema._schema.query_type
    assert parent_type is not None
    field = schema.get_field_for_type("issues", parent_type.name)
    assert field is not None
    raw_info = raw_info_of(make_info(field_name="issues", selections=selections))._replace(
        parent_type=parent_type,
        return_type=graphql_type_of(graphql_fields(parent_type)["issues"]),
        schema=schema._schema,
    )
    return schema.config.info_class(_raw_info=raw_info, _field=field)


# =============================================================================
# keyset-mode resolution + class cache
# =============================================================================


def test_keyset_connection_context_resolves_and_caches() -> None:
    issue_type = _make_issue_type()
    finalize_django_types()
    connection_type = _issue_connection_of(issue_type)
    state = connection_type._dst_keyset_state
    assert state is not None
    assert state.cursor_field == ISSUE_ORDER
    assert state.fingerprint == "-number,id"
    # Second read serves the class-cached state object.
    assert connection_type._dst_keyset_state is state


def test_keyset_connection_context_is_none_for_offset_types() -> None:
    plain_type = make_django_type("PlainIssueNode", Issue, ("id", "number"))
    finalize_django_types()
    connection_type = _issue_connection_of(plain_type)
    assert connection_type._dst_keyset_state is None


@pytest.mark.django_db
def test_keyset_slicer_refuses_a_page_with_no_int_bound() -> None:
    """A page reaching the keyset slicer without an ``int`` bound is a ``TypeError``.

    ``page_arguments`` bounds every page with an ``int`` before the slicer runs.
    """
    issue_type = _make_issue_type("UnboundedKeysetNode")
    state = _issue_state(issue_type)
    assert state is not None
    connection_type = _issue_connection_of(issue_type)
    info = make_info(field_name="issues", selections="{ edges }")
    with pytest.raises(TypeError, match="expected an instance of"):
        _resolve_keyset_connection(
            connection_type,
            Issue.objects.all(),
            info=info,
            want_count=False,
            state=state,
            first_supplied=False,
        )


def test_keyset_connection_context_resolves_without_connection_opt_in() -> None:
    """A ``cursor_field`` type with no ``Meta.connection`` is still keyset-mode.

    ``Meta.connection`` only opts into ``totalCount``. Keyset vocabulary is
    ``cursor_field``. The minted prefix on default-order shipped ``IssueType``
    is ``test_root_keyset_first_page_orders_by_cursor_field``. This row reads
    the generated class's private cursor-state slot independently of the
    ``totalCount`` opt-in; an HTTP payload cannot expose that cached object.
    """
    issue_type = _make_issue_type("BareKeysetNode", connection=None)
    finalize_django_types()
    connection_type = _issue_connection_of(issue_type)
    state = connection_type._dst_keyset_state
    assert state is not None
    assert state.cursor_field == ISSUE_ORDER


def test_declared_cursor_state_for_definition_resolves_the_declared_vocabulary() -> None:
    issue_type = _make_issue_type()
    definition = issue_type.__django_strawberry_definition__
    state = declared_cursor_state_for_definition(definition)
    assert state is not None
    assert state.definition is definition
    assert state.cursor_field == ISSUE_ORDER
    assert state.columns == cursor_columns_for(Issue, ISSUE_ORDER)
    assert state.fingerprint == "-number,id"


def test_declared_cursor_state_for_definition_none_without_cursor_field() -> None:
    plain_type = make_django_type("PlainIssueNode2", Issue, ("id", "number"))
    assert (
        declared_cursor_state_for_definition(plain_type.__django_strawberry_definition__) is None
    )
    assert declared_cursor_state_for_definition(None) is None


# =============================================================================
# the defensive backward-window arm (never planned by the walker)
# =============================================================================


@pytest.mark.django_db
def test_backward_args_over_a_window_wrapper_fall_back_to_the_keyset_slicer() -> None:
    issue_type = _make_issue_type("KeysetBackwardWindowNode")
    finalize_django_types()
    connection_type = _issue_connection_of(issue_type)
    periodical = Periodical.objects.create(name="P")
    for number in (1, 2, 3):
        Issue.objects.create(periodical=periodical, number=number, title=f"i{number}")
    wrapper = _WindowedConnectionRows(
        rows=[],
        fallback=Issue.objects.all,
        planned=PlannedWindow(
            ConnectionWindowBounds(offset=0, limit=2, reverse=False),
            connection_type._dst_keyset_state,
        ),
    )
    # ``edges`` selected so the slicer's edge-resolution gate
    # (``should_resolve_list_connection_edges``) actually slices.
    info = _issue_connection_info(issue_type, "{ edges { node { title } } }")
    connection_payload = connection_type.resolve_connection(wrapper, info=info, last=2)
    # ``last`` over a window wrapper cannot be served by the (forward-only)
    # keyset window - the wrapper's fallback queryset routes through the
    # keyset slicer instead, backward semantics intact.
    assert isinstance(connection_payload, DjangoConnection)
    # The connection is typed over its DjangoType; the rows it pages are Issue rows.
    nodes = [edge.node for edge in connection_payload.edges]
    assert [node.title for node in nodes if isinstance(node, Issue)] == ["i2", "i1"]
    assert len(nodes) == 2
    assert connection_payload.page_info.has_previous_page is True


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("seek", "expected_titles"),
    [(False, ["i3", "i2"]), (True, ["i2", "i1"])],
    ids=["first-page", "after-page"],
)
def test_keyset_window_without_a_published_vocabulary_is_served_per_parent(
    expected_titles: list[str],
    *,
    seek: bool,
) -> None:
    """A keyset wrapper carrying no planned vocabulary never mints from its rows.

    The window rows (one decoy row here) were ordered and sought under a
    vocabulary the resolver cannot see, so the fallback queryset runs through
    the keyset slicer instead, on a first page and on an ``after:`` page alike,
    even where the window could serve the forward page. Two guards in
    ``connection.py``'s window read hold this in series: no published
    vocabulary derives no bounds, and a wrapper carrying no plan serves no window.
    """
    issue_type = _make_issue_type("KeysetUnpublishedWindowNode")
    finalize_django_types()
    connection_type = _issue_connection_of(issue_type)
    state = connection_type._dst_keyset_state
    assert state is not None
    periodical = Periodical.objects.create(name="P")
    newest = None
    for number in (1, 2, 3):
        newest = Issue.objects.create(periodical=periodical, number=number, title=f"i{number}")
    assert newest is not None
    decoy = Issue(id=99, number=99, title="decoy")
    vars(decoy).update({WINDOW_ROW_NUMBER: 1, WINDOW_TOTAL_COUNT: 1})
    wrapper = _WindowedConnectionRows(rows=[decoy], fallback=Issue.objects.all)
    info = _issue_connection_info(issue_type, "{ edges { node { title } } }")
    after = (
        encode_keyset_cursor(state.columns, newest, fingerprint=state.fingerprint)
        if seek
        else None
    )
    connection_payload = connection_type.resolve_connection(
        wrapper,
        info=info,
        first=2,
        after=after,
    )
    assert isinstance(connection_payload, DjangoConnection)
    nodes = [edge.node for edge in connection_payload.edges]
    titles = [node.title for node in nodes if isinstance(node, Issue)]
    assert titles == expected_titles
    assert len(nodes) == 2


@pytest.mark.django_db
def test_counted_keyset_window_without_seek_count_falls_back() -> None:
    issue_type = _make_issue_type("KeysetCountDriftNode")
    state = _issue_state(issue_type)
    connection_type = _issue_connection_of(issue_type)
    row = Issue(id=1, number=1)
    # The window columns arrive as annotations: attributes Django sets on each row it builds.
    vars(row).update({WINDOW_ROW_NUMBER: 1, WINDOW_TOTAL_COUNT: 3})
    info = _issue_connection_info(issue_type, "{ pageInfo { hasNextPage } }")
    window = _WindowedConnectionRows(rows=[row], fallback=Issue.objects.all)
    assert (
        _resolve_from_window(
            connection_type,
            window,
            info=info,
            offset=0,
            limit=2,
            want_count=False,
            keyset_state=state,
            keyset_after="cursor",
        )
        is None
    )


# =============================================================================
# order-state derivation (column reuse and derived related names)
# =============================================================================


def _issue_order_state() -> CursorState:
    issue_type = _make_issue_type("KeysetOrderStateNode")
    state = _issue_state(issue_type)
    assert state is not None
    return state


@pytest.mark.django_db
def test_keyset_order_state_default_order_reuses_declared_columns() -> None:
    state = _issue_order_state()
    columns, fingerprint, _queryset = _keyset_order_state(
        state,
        Issue.objects.order_by(*ISSUE_ORDER),
    )
    assert state is not None
    assert columns is state.columns
    assert fingerprint == state.fingerprint
    # The defensive no-order shape gets the declared order applied.
    _columns, fingerprint2, ordered = _keyset_order_state(state, Issue.objects.all())
    assert fingerprint2 == state.fingerprint
    assert tuple(ordered.query.order_by) == ISSUE_ORDER


@pytest.mark.django_db
@pytest.mark.parametrize("spelling", ["flat", "nested"])
def test_related_keyset_order_state_names_the_identity_paths(spelling: str) -> None:
    """Identity-hook related terms preserve their exact derived CursorColumn names."""
    type(
        "KeysetPeriodicalNode",
        (DjangoType,),
        {"Meta": type("Meta", (), {"model": Periodical, "fields": "__all__"})},
    )
    state = _issue_order_state()

    class PeriodicalNameOrder(OrderSet):
        class Meta:
            model = Periodical
            fields = ["name"]

    class IssuePeriodicalOrder(OrderSet):
        periodical = RelatedOrder(PeriodicalNameOrder, field_name="periodical")

        class Meta:
            model = Issue
            fields = ["number", "periodical__name"]

    periodical_term = (
        {"periodical_name": Ordering.ASC}
        if spelling == "flat"
        else {"periodical": {"name": Ordering.ASC}}
    )
    request = HttpRequest()
    request.user = AnonymousUser()
    ordered = IssuePeriodicalOrder.apply_sync(
        [periodical_term, {"number": Ordering.DESC}],
        Issue.objects.all(),
        SimpleNamespace(context=SimpleNamespace(request=request)),
    )

    columns, _fingerprint, _queryset = _keyset_order_state(state, ordered)

    assert [column.name for column in columns] == ["periodical__name", "number"]


def _resolved_name(model: type[Model], path: str) -> str:
    """Resolve ``path`` on ``model`` and return the terminal field's name, failing on ``None``."""
    field = _resolve_order_path_field(model, path)
    assert field is not None
    return field.name


@pytest.mark.parametrize(
    (
        "model",
        "path",
        "expected_name",
        "shape",
    ),
    [
        (
            Issue,
            "number",
            "number",
            "real",
        ),
        (
            Issue,
            "pk",
            "id",
            "real",
        ),
        (
            Issue,
            "periodical__name",
            "name",
            "real",
        ),
        (
            Issue,
            "nope",
            None,
            "real",
        ),
        (
            Issue,
            "periodical",
            "periodical",
            "real",
        ),
        (
            Issue,
            "title__x",
            None,
            "real",
        ),
        (
            Patron,
            "card__barcode",
            None,
            "real",
        ),
        (
            Patron,
            "loans__note",
            None,
            "real",
        ),
        (
            Issue,
            "relation__value",
            None,
            "detached",
        ),
    ],
    ids=[
        "local-column",
        "pk-alias",
        "required-related-column",
        "missing-column",
        "relation-terminal",
        "through-scalar",
        "optional-reverse-one",
        "reverse-many",
        "detached-relation",
    ],
)
def test_resolve_order_path_field_arms(
    monkeypatch: pytest.MonkeyPatch,
    model: type[Model],
    path: str,
    expected_name: str | None,
    shape: str,
) -> None:
    """Each arm resolves the order path to its terminal field, or ``None`` where it may not order."""
    if shape != "real":
        field = SimpleNamespace(
            is_relation=shape == "detached",
            auto_created=False,
            many_to_many=False,
            one_to_many=False,
            null=False,
            concrete=True,
            related_model=None,
        )

        def _field(_name: str) -> object:
            return field

        monkeypatch.setattr(model._meta, "get_field", _field)
    resolved = _resolve_order_path_field(model, path)
    assert (resolved.name if resolved is not None else None) == expected_name


def test_resolve_order_path_field_accepts_mti_parent_link() -> None:
    """A concrete auto-created parent link is a safe non-null forward hop."""
    parent_link = LendingDesk._meta.pk
    assert parent_link.name == "venue_ptr"

    assert _resolved_name(LendingDesk, "venue_ptr__name") == "name"


# =============================================================================
# nested-planner helpers
# =============================================================================


def _slice_vocabulary() -> tuple[tuple[CursorColumn, ...], str, "GraphQLResolveInfo[object]"]:
    """The declared keyset columns and fingerprint of an issue type, and a capped ``info``."""
    issue_type = _make_issue_type("KeysetWalkerSliceNode")
    finalize_django_types()
    state = declared_cursor_state_for_definition(issue_type.__django_strawberry_definition__)
    assert state is not None
    info = raw_info_of(make_info(config=StrawberryConfig(relay_max_results=100)))
    return state.columns, state.fingerprint, info


def test_keyset_window_slice_from_arguments_plans_a_plain_window_for_a_forward_page() -> None:
    """``first`` alone is a forward window from the start with no seek."""
    columns, fingerprint, info = _slice_vocabulary()

    sliced = _keyset_window_slice_from_arguments(
        {"first": 2},
        info,
        columns=columns,
        fingerprint=fingerprint,
    )

    assert sliced is not None
    window, seek = sliced
    assert (window.offset, window.limit, window.reverse) == (0, 2, False)
    assert seek is None


def test_keyset_window_slice_from_arguments_seeks_after_a_minted_cursor() -> None:
    """``first`` + a minted ``after`` is the same forward window seeking past the cursor's values."""
    columns, fingerprint, info = _slice_vocabulary()
    # Encoding reads only the scalar carrier values; this probe needs no saved row.
    issue = Issue(pk=17, periodical_id=1, number=1, title="one")
    after = encode_keyset_cursor(columns, issue, fingerprint=fingerprint)

    sliced = _keyset_window_slice_from_arguments(
        {"first": 2, "after": after},
        info,
        columns=columns,
        fingerprint=fingerprint,
    )

    assert sliced is not None
    window, seek = sliced
    assert (window.offset, window.limit, window.reverse) == (0, 2, False)
    assert seek is not None
    assert seek.cursor.values == (1, 17)


@pytest.mark.parametrize(
    "arguments",
    [
        {"first": -1},
        {"before": "garbage", "last": 2},
        {"after": "garbage", "last": 2},
        {"first": 2, "after": "garbage"},
    ],
    ids=[
        "negative-first",
        "bad-before-backward",
        "bad-after-backward",
        "bad-after-forward",
    ],
)
def test_keyset_window_slice_from_arguments_answers_none_for_invalid_arguments(
    arguments: dict[str, object],
) -> None:
    """Arguments the page itself refuses plan no window, leaving the refusal to the resolver."""
    columns, fingerprint, info = _slice_vocabulary()

    sliced = _keyset_window_slice_from_arguments(
        arguments,
        info,
        columns=columns,
        fingerprint=fingerprint,
    )

    assert sliced is None


def test_keyset_window_slice_from_arguments_signals_the_fallback_for_a_valid_backward_page() -> (
    None
):
    """A valid ``last`` page has no forward window, so the adapter signals the per-parent fallback."""
    columns, fingerprint, info = _slice_vocabulary()

    with pytest.raises(UnwindowableConnection) as excinfo:
        _keyset_window_slice_from_arguments(
            {"last": 2},
            info,
            columns=columns,
            fingerprint=fingerprint,
        )

    assert excinfo.type is UnwindowableConnection
