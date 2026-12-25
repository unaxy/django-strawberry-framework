"""Relation-connection construction, registry lifecycle and private window-state tests.

HTTP paging, strategy parity, query cost and consumer relation hints live in
examples/fakeshop/test_query/test_relation_connections_api.py. This module keeps
construction-time refusals, teardown identity, manually planted window records,
private fallback callbacks and original exception types that wire JSON cannot show.
"""

import copy
import inspect
from types import SimpleNamespace, new_class
from typing import cast, get_args

import pytest
import strawberry
from apps.library.models import Book, Branch, Genre, Loan, Shelf
from apps.products.models import Category, Item, Property
from asgiref.sync import sync_to_async
from django.db import models as djmodels
from django.db.models.manager import Manager
from django.http import HttpRequest
from strategy_schemas import make_django_type
from strawberry import relay
from strawberry.extensions import FieldExtension
from strawberry.relay.utils import from_base64, to_base64
from strawberry.types import ExecutionResult
from strawberry.types.base import get_object_definition
from strawberry.types.field import StrawberryField
from strawberry.utils.await_maybe import AwaitableOrValue

from django_strawberry_framework import (
    DjangoSchema,
    DjangoType,
    finalize_django_types,
    strawberry_config,
)
from django_strawberry_framework.connection import (
    DjangoConnection,
    _build_windowed_fallback,
    _connection_type_for,
    _consume_window,
    _resolve_from_window,
    _WindowedConnectionRows,
)
from django_strawberry_framework.exceptions import ConfigurationError, OptimizerError
from django_strawberry_framework.filters import FilterSet, filter_input_type
from django_strawberry_framework.optimizer._context import (
    DST_OPTIMIZER_PLANNED,
    DST_OPTIMIZER_STRICTNESS,
    begin_execution_frame,
    end_execution_frame,
    publish_planned_windows,
)
from django_strawberry_framework.optimizer.plans import (
    WINDOW_ROW_NUMBER,
    resolver_key,
    runtime_path_from_info,
)
from django_strawberry_framework.orders import OrderSet
from django_strawberry_framework.registry import registry
from django_strawberry_framework.types.finalizer import (
    _register_relation_connection_teardown,
    _synthesize_relation_connections,
)
from django_strawberry_framework.types.relay import apply_interfaces
from django_strawberry_framework.types.resolvers import _check_n1
from django_strawberry_framework.utils._narrowing import read_attr, require_class
from django_strawberry_framework.utils.connections import (
    PaginationArgumentError,
    UnwindowableConnection,
)
from django_strawberry_framework.utils.typing import graphql_fields, graphql_type_of
from tests._definition import make_definition
from tests._idioms import as_django_type, json_at, json_list
from tests._info import make_info, raw_info_of, response_path
from tests._relation_connection_schemas import (
    _genres_filterable_book_schema,
    _genres_list_schema,
    _schema_with_root,
    _seed_library_books,
)
from tests._windows import make_window


def _window_rows(*row_numbers: int) -> list[djmodels.Model]:
    """Real ``Book`` rows carrying only the window row-number annotation, as Django sets it."""
    rows: list[djmodels.Model] = []
    for row_number in row_numbers:
        row = Book()
        vars(row)["_dst_row_number"] = row_number
        rows.append(row)
    return rows


def _synthesized_field() -> StrawberryField:
    """A resolver-backed Strawberry field, as connection synthesis plants one."""
    return strawberry.field(lambda: None)


def _consumer_method(_self: object) -> str:
    """A plain consumer method a synthesized connection must not overwrite."""
    return "consumer-method"


pytestmark = pytest.mark.usefixtures("isolate_global_registry")


# The shared declaration core (``examples/fakeshop/strategy_schemas.py``)
# matches the signature this module calls ``_make_type`` with exactly.
_make_type = make_django_type


# =============================================================================
# Non-Node targets: explicit fail-loud (silent list-only is live on BookType.loans)
# =============================================================================


@pytest.mark.parametrize("shape", ["connection", "both"])
def test_non_node_target_explicit_raises(shape: str) -> None:
    """An explicit ``"connection"`` / ``"both"`` over a non-Node target raises at finalize.

    Construction-time ``ConfigurationError``: the silent list-only default is
    pinned live at
    ``examples/fakeshop/test_query/test_library_api.py::test_book_loans_relation_stays_list_only``.
    """
    _make_type("LoanType", Loan, ("id", "note"), node=False)
    _make_type(
        "BookType",
        Book,
        ("id", "title", "loans"),
        meta_extra={"relation_shapes": {"loans": shape}},
    )

    with pytest.raises(ConfigurationError) as excinfo:
        finalize_django_types()
    message = str(excinfo.value)
    assert "BookType.Meta.relation_shapes['loans']" in message
    assert "LoanType is not Relay-Node-shaped" in message


# =============================================================================
# Consumer overrides and name collisions
# =============================================================================


def test_generated_name_collision_raises() -> None:
    """A consumer attribute named ``<field>_connection`` raises with the opt-out."""
    _make_type("ItemType", Item, ("id", "name", "category"))
    _make_type(
        "CategoryType",
        Category,
        ("id", "name", "items"),
        namespace_extra={"__annotations__": {"items_connection": str}},
    )

    with pytest.raises(ConfigurationError) as excinfo:
        finalize_django_types()
    message = str(excinfo.value)
    assert "'items_connection'" in message
    assert 'relation_shapes = {"items": "list"}' in message


@pytest.mark.parametrize(
    "attribute",
    ["consumer-value", _consumer_method],
)
def test_generated_name_plain_attribute_collision_raises(attribute: object) -> None:
    """A plain consumer attribute named ``<field>_connection`` is not overwritten.

    Synthesis attaches the generated field under that name; a method or plain
    value the consumer declared there would be silently replaced without a
    refusal naming the collision.
    """
    _make_type("ItemType", Item, ("id", "name", "category"))
    _make_type(
        "CategoryType",
        Category,
        ("id", "name", "items"),
        namespace_extra={"items_connection": attribute},
    )

    with pytest.raises(ConfigurationError) as excinfo:
        finalize_django_types()
    message = str(excinfo.value)
    assert "'items_connection'" in message
    assert 'relation_shapes = {"items": "list"}' in message


def _category_on(base: type[object], **namespace: object) -> type[DjangoType]:
    """A ``CategoryType`` on ``base`` selecting the ``items`` relation."""
    _make_type("ItemType", Item, ("id", "name", "category"))
    meta = {"model": Category, "fields": ("id", "items"), "interfaces": (relay.Node,)}
    body = {"Meta": type("Meta", (), meta), "__module__": __name__, **namespace}
    category_type = new_class(
        "CategoryType",
        (base, DjangoType),
        exec_body=lambda own: own.update(body),
    )
    return require_class(category_type, DjangoType)


@pytest.mark.parametrize(
    ("inherited", "namespace"),
    [
        (_consumer_method, {}),
        (_synthesized_field(), {"items_connection": None}),
        (_synthesized_field(), {"__annotations__": {"items_connection": int}}),
    ],
    ids=["method-on-a-base", "own-none-over-a-field", "own-annotation-over-a-field"],
)
def test_generated_name_collides_through_a_base(
    inherited: object,
    namespace: dict[str, object],
) -> None:
    """A base's method, and the type's own declaration over a base's field, are not overwritten."""
    base = type("Base", (), {"items_connection": inherited})
    _ = _category_on(base, **namespace)

    with pytest.raises(ConfigurationError, match="'items_connection' collides"):
        finalize_django_types()


def test_a_base_none_over_a_guarded_field_leaves_the_generated_connection() -> None:
    """The nearest base decides: its ``None`` takes the guarded field out of the type's way."""
    guarded = strawberry.field(resolver=lambda: None, extensions=[FieldExtension()])
    far = type("Far", (), {"items_connection": guarded})
    category_type = _category_on(type("Near", (far,), {"items_connection": None}))

    finalize_django_types()

    published = get_object_definition(category_type, strict=True).fields
    assert "items_connection" in {field.python_name for field in published}


def test_an_interface_field_is_not_replaced_by_a_nearer_base() -> None:
    """A field an interface publishes keeps its refusal behind a base's unguarded field."""
    interface = strawberry.interface(
        type("Listed", (), {"__annotations__": {"items_connection": int}}),
    )
    near = type("Near", (), {"items_connection": _synthesized_field()})
    _ = _category_on(new_class("Base", (near, interface)))

    with pytest.raises(ConfigurationError, match="'items_connection' collides"):
        finalize_django_types()


def _category_with_consumer_items_connection() -> type:
    """A ``Query`` over a ``CategoryType`` declaring ``itemsConnection`` beside ``items``."""
    _make_type("ItemType", Item, ("id", "name", "category"))
    category_type = _make_type(
        "CategoryType",
        Category,
        ("id", "name", "items"),
        namespace_extra={"__annotations__": {"itemsConnection": str}},
    )
    finalize_django_types()
    return strawberry.type(
        type("Query", (), {"__annotations__": {"node": category_type | None}, "node": None}),
    )


def test_generated_name_graphql_collision_is_refused_by_the_default_converter() -> None:
    """A consumer ``itemsConnection`` beside the generated ``items_connection`` is the schema's call.

    The two are distinct Python names, so finalization attaches the connection;
    the default converter names both ``itemsConnection`` and that schema's build
    refuses the pair, naming both. The ``auto_camel_case=False`` schema publishing
    both is ``test_generated_name_graphql_collision_publishes_both_without_auto_camel_case``.
    """
    query_cls = _category_with_consumer_items_connection()

    with pytest.raises(ConfigurationError) as excinfo:
        _ = DjangoSchema(query=query_cls, config=strawberry_config())

    assert excinfo.type is ConfigurationError
    assert str(excinfo.value) == (
        "CategoryType: fields 'itemsConnection' and 'items_connection' both publish the "
        "GraphQL field name 'itemsConnection' under this schema's name converter, so one "
        "would silently replace the other. Rename one, give one an explicit name=, or drop "
        "one from the type."
    )


def test_generated_name_graphql_collision_publishes_both_without_auto_camel_case() -> None:
    """Under ``auto_camel_case=False`` ``itemsConnection`` and ``items_connection`` both publish."""
    query_cls = _category_with_consumer_items_connection()

    sdl = str(DjangoSchema(query=query_cls, config=strawberry_config(auto_camel_case=False)))

    assert "itemsConnection: String!" in sdl
    assert "items_connection(" in sdl


# =============================================================================
# Partial-finalize re-entrancy
# =============================================================================


def test_synthesis_skips_already_attached_on_refinalize() -> None:
    """A rerun after a post-synthesis finalize failure skips the attached sibling.

    The re-entrancy marker path: the first ``finalize_django_types()`` attaches
    ``itemsConnection``, then raises in ``filterset_binder`` (an orphan
    ``filter_input_type`` reference, which runs AFTER the synthesis step).
    Wiring the orphan and re-finalizing must succeed - the rerun recognizes
    its own prior attachment via the marker instead of misreading it as a
    collision - and the SDL carries exactly one ``itemsConnection``.
    """

    class _PropertyFilter(FilterSet):
        class Meta:
            model = Property
            fields = {"name": ["exact"]}

    _make_type("ItemType", Item, ("id", "name", "category"))
    category_type = _make_type("CategoryType", Category, ("id", "name", "items"))
    filter_input_type(_PropertyFilter)  # Orphan: referenced but not wired.

    with pytest.raises(ConfigurationError, match="filter_input_type"):
        finalize_django_types()

    # Wire the orphan, then re-finalize through the schema builder.
    _make_type(
        "PropertyType",
        Property,
        ("id", "name"),
        node=False,
        meta_extra={"filterset_class": _PropertyFilter},
    )
    sdl = str(_schema_with_root(category_type))
    assert sdl.count("itemsConnection(") == 1


def test_connection_only_relation_stays_list_suppressed_on_refinalize() -> None:
    """A ``"connection"`` relation survives a partial-finalize rerun list-suppressed.

    The first ``finalize_django_types()`` synthesizes ``itemsConnection`` and
    removes the generated ``items`` list form, then raises in
    ``filterset_binder`` (an orphan ``filter_input_type``, which runs AFTER
    synthesis). On the rerun, Phase 2 must NOT reattach an unannotated ``items``
    resolver (it would otherwise survive: synthesis sees its own marker and
    skips before re-removing). The final SDL carries ``itemsConnection`` and no
    ``items`` field.
    """

    class _PropertyFilter(FilterSet):
        class Meta:
            model = Property
            fields = {"name": ["exact"]}

    _make_type("ItemType", Item, ("id", "name", "category"))
    category_type = _make_type(
        "CategoryType",
        Category,
        ("id", "name", "items"),
        meta_extra={"relation_shapes": {"items": "connection"}},
    )
    filter_input_type(_PropertyFilter)  # Orphan: referenced but not wired.

    with pytest.raises(ConfigurationError, match="filter_input_type"):
        finalize_django_types()

    # Wire the orphan, then re-finalize through the schema builder.
    _make_type(
        "PropertyType",
        Property,
        ("id", "name"),
        node=False,
        meta_extra={"filterset_class": _PropertyFilter},
    )
    sdl = str(_schema_with_root(category_type))
    assert sdl.count("itemsConnection(") == 1
    assert "items: [" not in sdl


# =============================================================================
# Registry teardown of synthesized connections
# =============================================================================


def test_registry_clear_preserves_replacement_for_synthesized_connection() -> None:
    """Identity-safe teardown leaves a later same-named consumer value untouched."""
    _make_type("ItemType", Item, ("id", "name", "category"))
    category_type = _make_type("CategoryType", Category, ("id", "name", "items"))
    finalize_django_types()

    replacement = object()
    # The consumer rebinds the synthesized attribute after finalization; the class declares
    # no such attribute, so the write and the read go through the class itself.
    type.__setattr__(category_type, "items_connection", replacement)
    registry.clear()

    assert vars(category_type)["items_connection"] is replacement


def test_registry_clear_keeps_annotations_changed_after_finalization() -> None:
    """Teardown touches the two entries the synthesis owns, on a class Phase 3 decorated.

    The generated entry goes and the suppressed list entry returns, while an annotation
    the consumer changed after finalization keeps the consumer's value.
    """
    item_type = _make_type("ItemType", Item, ("id", "name", "category"))
    category_type = _make_type("CategoryType", Category, ("id", "name", "items"))
    finalize_django_types()
    consumer_name = object()
    category_type.__annotations__["name"] = consumer_name
    registry.clear()

    assert category_type.__annotations__ == {"name": consumer_name, "items": list[item_type]}


def test_relation_connection_teardown_restores_owned_annotations_in_place() -> None:
    """Teardown preserves the annotation-dict identity held by consumer tooling."""
    annotations: dict[str, object] = {"items": list[Item]}

    field_obj = _synthesized_field()

    @as_django_type
    class CategoryType:
        __annotations__ = annotations
        items_connection = field_obj

    definition = make_definition(
        Category,
        origin=CategoryType,
        relation_connections={"items_connection": "items"},
    )
    registry.register(definition)
    _register_relation_connection_teardown(
        CategoryType,
        definition,
        generated="items_connection",
        field_obj=field_obj,
        relation_name="items",
        shape="both",
        list_annotation=list[Item],
        list_resolver=object(),
    )

    registry.unregister(CategoryType)

    assert CategoryType.__annotations__ is annotations
    assert CategoryType.__annotations__ == {"items": list[Item]}
    assert definition.relation_connections is None


def test_relation_connection_teardown_inverts_a_replaced_annotations_dict() -> None:
    """Teardown drops and restores its entries in the dict the class carries now.

    That dict need not be the one the synthesis read: the synthesized annotation goes
    and the suppressed relation annotation returns, in place.
    """
    replaced = {"name": str, "items_connection": object}

    field_obj = _synthesized_field()

    @as_django_type
    class CategoryType:
        __annotations__ = replaced
        items_connection = field_obj

    definition = make_definition(
        Category,
        origin=CategoryType,
        relation_connections={"items_connection": "items"},
    )
    registry.register(definition)
    _register_relation_connection_teardown(
        CategoryType,
        definition,
        generated="items_connection",
        field_obj=field_obj,
        relation_name="items",
        shape="connection",
        list_annotation=list[Item],
        list_resolver=object(),
    )

    registry.unregister(CategoryType)

    # Raw ``__dict__`` on purpose: this asserts IDENTITY of the stored dict, and
    # ``inspect.get_annotations`` returns a copy.
    assert CategoryType.__dict__["__annotations__"] is replaced  # noqa: RUF063 - asserts identity of the stored dict
    assert replaced == {"name": str, "items": list[Item]}


def test_relation_connection_teardown_keeps_a_present_relation_annotation() -> None:
    """Teardown never overwrites an already-present relation annotation."""
    consumer_items = object()
    replaced = {"items": consumer_items, "items_connection": object}

    field_obj = _synthesized_field()

    @as_django_type
    class CategoryType:
        __annotations__ = replaced
        items_connection = field_obj

    definition = make_definition(
        Category,
        origin=CategoryType,
        relation_connections={"items_connection": "items"},
    )
    registry.register(definition)
    _register_relation_connection_teardown(
        CategoryType,
        definition,
        generated="items_connection",
        field_obj=field_obj,
        relation_name="items",
        shape="connection",
        list_annotation=list[Item],
        list_resolver=object(),
    )

    registry.unregister(CategoryType)

    assert replaced == {"items": consumer_items}


def test_relation_connection_teardown_refuses_a_non_dict_annotations_entry() -> None:
    """A class-namespace ``__annotations__`` entry that is not a dict is a typed error.

    The failed teardown stays registered; once the entry is a dict again, it runs.
    """
    field_obj = _synthesized_field()

    # Built through ``type()``: a class statement types ``__annotations__`` as a dict.
    category_type = as_django_type(
        type("CategoryType", (), {"__annotations__": "not-a-dict", "items_connection": field_obj}),
    )

    definition = make_definition(
        Category,
        origin=category_type,
        relation_connections={"items_connection": "items"},
    )
    registry.register(definition)
    _register_relation_connection_teardown(
        category_type,
        definition,
        generated="items_connection",
        field_obj=field_obj,
        relation_name="items",
        shape="both",
        list_annotation=list[Item],
        list_resolver=object(),
    )

    with pytest.raises(TypeError, match="expected the type the source guarantees, got str"):
        registry.unregister(category_type)

    category_type.__annotations__ = {}
    registry.unregister(category_type)
    assert registry.get(Category) is None


def test_relation_connection_synthesis_refuses_a_non_class_related_model() -> None:
    """A many-side relation whose ``related_model`` is not a model class is a typed error."""
    _make_type("ItemType", Item, ("id", "name", "category"))
    category_type = _make_type("CategoryType", Category, ("id", "name", "items"))
    definition = category_type.__django_strawberry_definition__
    items = Category._meta.get_field("items")
    unresolved = copy.copy(items)
    vars(unresolved)["related_model"] = "products.Item"
    definition.selected_fields = tuple(
        unresolved if field is items else field for field in definition.selected_fields
    )
    # Synthesis reads only Relay-Node-shaped types, which the interface phase makes them.
    apply_interfaces(category_type, definition)

    with pytest.raises(TypeError, match="expected the type the source guarantees, got str"):
        _synthesize_relation_connections()


def test_registry_clear_removes_synthesized_state_before_different_shape_rebuild() -> None:
    """A fresh same-named type rebuild cannot inherit the prior connection shape.

    The first lifecycle suppresses ``items`` in favor of ``itemsConnection``.
    ``registry.clear()`` removes the exact generated field and restores the
    resolved list annotation/resolver on the discarded class. A module-reload-
    shaped second lifecycle then declares same-named fresh classes with the
    explicit ``"list"`` shape and finalizes without a stale connection.
    """
    item_type = _make_type("ItemType", Item, ("id", "name", "category"))
    old_category_type = _make_type(
        "CategoryType",
        Category,
        ("id", "name", "items"),
        meta_extra={"relation_shapes": {"items": "connection"}},
    )
    finalize_django_types()
    old_definition = old_category_type.__django_strawberry_definition__

    assert "items_connection" in old_category_type.__dict__
    assert "items" not in old_category_type.__annotations__
    assert "items" not in old_category_type.__dict__

    registry.clear()

    assert "items_connection" not in old_category_type.__dict__
    assert "items_connection" not in old_category_type.__annotations__
    assert get_args(old_category_type.__annotations__["items"]) == (item_type,)
    assert "items" in old_category_type.__dict__
    assert old_definition.relation_connections is None

    _make_type("ItemType", Item, ("id", "name", "category"))
    fresh_category_type = _make_type(
        "CategoryType",
        Category,
        ("id", "name", "items"),
        meta_extra={"relation_shapes": {"items": "list"}},
    )
    finalize_django_types()

    assert "items_connection" not in fresh_category_type.__dict__
    assert fresh_category_type.__django_strawberry_definition__.relation_connections is None


# =============================================================================
# spec-033 - connection-class fast path (Decision 5). The walker's
# windowed prefetch only lands on ``root`` when the PARENT queryset
# flows through ``DjangoOptimizerExtension``, so the fast-path schemas use a
# ``DjangoListField`` root (which the optimizer plans) with the extension
# installed. The existing ``_schema_with_root`` (a plain list resolver the
# optimizer never sees) stays the pipeline-path baseline; the ``1 + N`` cost
# an optimizer-less mount pays is pinned live at
# ``test_products_visibility_api.py::test_nested_connection_costs_one_query_per_parent_without_the_optimizer``.  # noqa: E501 - citation path cannot wrap
# =============================================================================


def _exec(schema: strawberry.Schema, query: str) -> ExecutionResult:
    """Return the complete in-process execution result after asserting no errors."""
    result = schema.execute_sync(query)
    assert result.errors is None, result.errors
    return result


@pytest.mark.django_db
def test_windowed_fast_path_constructs_no_fallback_queryset(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A served window constructs no related-manager queryset on the fast path.

    The relation resolver hands windowed rows to ``resolve_connection`` with a
    fallback factory that builds ``genre.books.all()`` only when the fallback
    runs; a served page never calls it, so a windowed request over four parents
    constructs zero querysets.
    """
    branch = Branch.objects.create(name="central")
    shelf = Shelf.objects.create(code="A1", branch=branch)
    for gi in range(4):
        genre = Genre.objects.create(name=f"g{gi}")
        for title in ("a", "b", "c"):
            book = Book.objects.create(title=f"g{gi}-{title}", shelf=shelf)
            book.genres.add(genre)

    schema = _genres_list_schema(optimizer=True)
    calls: list[int] = []
    original_all = Manager[djmodels.Model].all

    def counting_all(self: Manager[djmodels.Model]) -> djmodels.QuerySet[djmodels.Model]:
        if isinstance(getattr(self, "instance", None), Genre):
            calls.append(1)
        return original_all(self)

    with monkeypatch.context() as patch:
        patch.setattr(Manager, "all", counting_all)
        result = _exec(
            schema,
            "{ objs { name booksConnection(first: 2) { edges { node { title } } } } }",
        )
    assert result.data is not None
    assert len(json_list(result.data, "objs")) == 4
    assert all(
        len(json_list(g, "booksConnection", "edges")) == 2 for g in json_list(result.data, "objs")
    )
    assert len(calls) == 0


@pytest.mark.django_db
def test_a_connection_reads_only_the_attributes_its_window_names() -> None:
    """Rows under another window's attribute never serve the field, whatever it is called.

    The resolver reads ``PlannedWindow.to_attrs`` of the window published under its own
    key; planting DIFFERENT annotated rows under another attribute of the relation
    proves the routing (a desync here would silently serve another field's window).
    """
    _seed_library_books(["a", "b", "c"])
    _make_type("BookType", Book, ("id", "title"))
    genre_type = _make_type("GenreType", Genre, ("id", "name", "books"))
    finalize_django_types()
    assert genre_type.__django_strawberry_definition__.model is Genre

    def _resolver() -> list[djmodels.Model]:
        objs = list(Genre.objects.order_by("pk"))
        for obj in objs:
            books = list(obj.books.order_by("pk"))
            per_key = [books[1]]  # "b"
            shared = [books[0], books[2]]  # "a", "c"
            for number, row in enumerate(per_key, start=1):
                setattr(row, WINDOW_ROW_NUMBER, number)
            for number, row in enumerate(shared, start=1):
                setattr(row, WINDOW_ROW_NUMBER, number)
            # ``$``-delimited attrs are not identifier syntax - set via
            # ``setattr``, exactly as Django's prefetch machinery lands them.
            setattr(obj, "_dst_books$x_connection", per_key)
            vars(obj)["_dst_books_connection"] = shared
        return [*objs]

    query_cls = strawberry.type(
        type(
            "Query",
            (),
            {
                "__annotations__": {"objs": list[genre_type]},
                "objs": strawberry.field(resolver=_resolver),
            },
        ),
    )
    schema = strawberry.Schema(query=query_cls, config=strawberry_config())
    # The window a plan would publish for the alias's ``first: 2``; no optimizer
    # runs here, so the test publishes it into its own execution frame.
    scope = begin_execution_frame({}, nested=False)
    try:
        publish_planned_windows(
            {
                resolver_key(genre_type, "books", ("objs", "x")): make_window(
                    limit=2,
                    to_attr="_dst_books$x_connection",
                ),
            },
        )
        result = schema.execute_sync(
            "{ objs { x: booksConnection(first: 2) { edges { node { title } } } } }",
        )
    finally:
        end_execution_frame(scope)
    assert result.errors is None, result.errors
    assert result.data is not None
    titles = [json_at(e, "node", "title") for e in json_list(result.data, "objs", 0, "x", "edges")]
    assert titles == ["b"]  # its own window, not the other ["a", "c"]


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("arguments", "expected"),
    [
        pytest.param("first: 2", ["a"], id="no-sidecar"),
        pytest.param('filter: { title: { exact: "b" } }', ["b"], id="filter"),
        pytest.param("orderBy: [{ title: DESC }]", ["c", "b", "a"], id="order-by"),
    ],
)
def test_a_published_window_serves_only_a_page_without_a_sidecar(
    arguments: str,
    expected: list[str],
) -> None:
    """A page with a filter or order step is read per parent, whatever window is published.

    The planner publishes no window for such a page, so no request can show the resolver
    refusing one. The test publishes it: rows ``["a"]``, which only the page without a
    sidecar serves.
    """
    _seed_library_books(["a", "b", "c"])

    class _BookFilter(FilterSet):
        class Meta:
            model = Book
            fields = {"title": ["exact"]}

    class _BookOrder(OrderSet):
        class Meta:
            model = Book
            fields = ("title",)

    _make_type(
        "BookType",
        Book,
        ("id", "title"),
        meta_extra={"filterset_class": _BookFilter, "orderset_class": _BookOrder},
    )
    genre_type = _make_type("GenreType", Genre, ("id", "name", "books"))
    finalize_django_types()

    def _resolver() -> list[djmodels.Model]:
        genre = Genre.objects.get()
        row = genre.books.get(title="a")
        setattr(row, WINDOW_ROW_NUMBER, 1)
        vars(genre)["_dst_books_connection"] = [row]
        return [genre]

    query_cls = strawberry.type(
        type(
            "Query",
            (),
            {
                "__annotations__": {"objs": list[genre_type]},
                "objs": strawberry.field(resolver=_resolver),
            },
        ),
    )
    schema = strawberry.Schema(query=query_cls, config=strawberry_config())
    scope = begin_execution_frame({}, nested=False)
    try:
        publish_planned_windows(
            {resolver_key(genre_type, "books", ("objs", "booksConnection")): make_window(limit=2)},
        )
        result = schema.execute_sync(
            f"{{ objs {{ booksConnection({arguments}) {{ edges {{ node {{ title }} }} }} }} }}",
            context_value=HttpRequest(),
        )
    finally:
        end_execution_frame(scope)
    assert result.errors is None, result.errors
    edges = json_list(result.data, "objs", 0, "booksConnection", "edges")
    assert [json_at(edge, "node", "title") for edge in edges] == expected


def _page_info(
    connection_cls: type[object],
    selections: str,
    *,
    context: object = None,
) -> strawberry.Info[object, object]:
    """An ``Info`` for a ``books`` field a real schema publishes as ``connection_cls``.

    The page check (``optimizer/selections.py::connection_page_requested``) matches
    ``edges`` / ``pageInfo`` by the Python names the schema's field definitions carry, so the
    selection is read against the published connection type, not a stand-in.
    """
    query = strawberry.type(
        type("Query", (), {"__annotations__": {"books": connection_cls}}),
    )
    schema = DjangoSchema(query=query, config=strawberry_config())
    parent_type = schema._schema.query_type
    assert parent_type is not None
    field = schema.get_field_for_type("books", parent_type.name)
    assert field is not None
    raw_info = raw_info_of(
        make_info(
            context=context,
            field_name="books",
            selections=selections,
        ),
    )._replace(
        parent_type=parent_type,
        return_type=graphql_type_of(graphql_fields(parent_type)["books"]),
        schema=schema._schema,
    )
    return schema.config.info_class(_raw_info=raw_info, _field=field)


def _consume_a_window_planned_for_three(
    strictness: str,
) -> tuple[type[DjangoConnection[DjangoType]], AwaitableOrValue[DjangoConnection[DjangoType]]]:
    """Consume a ``first: 2`` page off decoy rows planned for ``first: 3`` under ``strictness``."""
    book_type = make_django_type("BookType", Book, ("id", "title"))
    finalize_django_types()
    definition = book_type.__django_strawberry_definition__
    connection_cls = _connection_type_for(book_type, definition)
    context: dict[str, object] = {DST_OPTIMIZER_STRICTNESS: strictness}
    info = _page_info(connection_cls, "{ edges { node { title } } }", context=context)
    planned_key = resolver_key(book_type, "books", runtime_path_from_info(info))
    context[DST_OPTIMIZER_PLANNED] = frozenset({planned_key})
    window = _WindowedConnectionRows(
        # Decoy rows (no title) standing for the first-three page.
        rows=_window_rows(1, 2, 3),
        fallback=_build_windowed_fallback(
            book_type,
            Book.objects.order_by("title").all,
            info,
            definition,
            relation_field_name="books",
            declaring_type=book_type,
        ),
        planned=make_window(limit=3),
    )

    return connection_cls, _consume_window(
        connection_cls,
        window,
        info=info,
        before=None,
        after=None,
        first=2,
        last=None,
        max_results=100,
        want_count=False,
    )


@pytest.mark.django_db
def test_fast_path_refuses_a_window_planned_under_other_bounds() -> None:
    """A window fetched for other bounds than the page's own arguments is not served.

    The rows here were fetched for ``first: 3`` (``planned``) while the page
    asks ``first: 2``; serving them would hand back rows of a page nobody
    asked for, so ``resolve_connection`` runs the carried per-parent fallback
    instead, which serves the page's own rows.
    """
    _seed_library_books(["a", "b", "c"])

    connection_cls, conn = _consume_a_window_planned_for_three("off")

    assert isinstance(conn, connection_cls)
    assert [read_attr(edge.node, "title") for edge in conn.edges] == ["a", "b"]


@pytest.mark.django_db
def test_fast_path_fallback_for_a_window_planned_under_other_bounds_is_refused_under_raise() -> (
    None
):
    """Under ``"raise"`` the per-parent fallback for a window planned under other bounds is refused.

    The relation is planned (its key sits in the published planned keys), so the
    per-parent query of ``test_fast_path_refuses_a_window_planned_under_other_bounds``
    reaches strictness only through the fallback's ``force_unplanned`` report.
    """
    _seed_library_books(["a", "b", "c"])

    with pytest.raises(OptimizerError) as excinfo:
        _ = _consume_a_window_planned_for_three("raise")

    assert excinfo.type is OptimizerError
    assert (
        str(excinfo.value)
        == "Unplanned N+1: books (planned window unservable; resolving per-parent)"
    )


# =============================================================================
# Strictness wiring for connection paths (spec-033 Decision 8).
#
# The synthesized relation-connection resolver consults the union-published
# optimizer sentinels via the PARAMETERIZED ``types/resolvers.py::_check_n1``
# (kind="connection_to_attr") before the per-parent fallback pipeline. An
# unplanned, unserved nested-connection access fires the N+1 strictness check -
# ``OptimizerError`` under ``"raise"``, a logged warning under ``"warn"`` -
# through the SAME machinery list relations use. The messages, paths and
# warnings are pinned over HTTP on strictness-armed holder mounts in
# ``examples/fakeshop/test_query/test_relation_connections_api.py``; these rows
# keep the exception classes and the private planned-key stash.
#
# The sidecar-filtered ``booksConnection(filter: ...)`` is the clearest
# refusal arm (spec-033 Decision 6): the walker leaves it unplanned, so the
# resolver runs per-parent and is visible to strictness.
# =============================================================================


@pytest.mark.django_db
def test_strictness_raise_flag_on_a_filtered_nested_connection_is_an_optimizer_error() -> None:
    """The ``"raise"`` refusal of a sidecar fallback is an ``OptimizerError``.

    The message (relation field name plus the filter/orderBy reason), its path
    and the null ``data`` are pinned live by
    ``examples/fakeshop/test_query/test_relation_connections_api.py::test_strictness_raise_flags_a_filtered_nested_connection_with_its_field_and_reason``;
    this row keeps the exception class the wire envelope does not carry.
    """
    _seed_library_books(["apple", "banana", "avocado"])
    schema = _genres_filterable_book_schema(strictness="raise")
    result = schema.execute_sync(
        '{ objs { booksConnection(filter: { title: { exact: "banana" } }) '
        "{ edges { node { title } } } } }",
        context_value=HttpRequest(),
    )
    assert result.errors is not None
    assert [type(error.original_error) for error in result.errors] == [OptimizerError]


@pytest.mark.django_db
def test_strictness_raise_malformed_nested_cursor_error_is_a_pagination_argument_error() -> None:
    """The one error a malformed nested ``after:`` raises under ``"raise"`` is the cursor's class.

    The cursor message and its path are pinned live by
    ``examples/fakeshop/test_query/test_relation_connections_api.py::test_strictness_raise_malformed_nested_cursor_reports_the_pagination_error``;
    this row keeps the ``PaginationArgumentError`` class (not ``OptimizerError``)
    the wire envelope does not carry.
    """
    _seed_library_books(["a", "b", "c"])
    schema = _genres_list_schema(optimizer=True, strictness="raise")
    result = schema.execute_sync(
        '{ objs { booksConnection(first: 2, after: "not-a-valid-cursor") '
        "{ edges { node { title } } } } }",
        context_value=HttpRequest(),
    )
    assert result.errors is not None
    assert len(result.errors) == 1
    assert isinstance(result.errors[0].original_error, PaginationArgumentError)


@pytest.mark.django_db
def test_strictness_warn_nested_fallback_keeps_the_list_siblings_key_in_the_planned_stash() -> (
    None
):
    """A completed warn-mode fallback preserves the parent's private planned-key stash.

    The filtered connection resolves first, so its optimizer publication
    precedes the list sibling. The payload, the one warning and the two book
    statements are pinned live by
    ``examples/fakeshop/test_query/test_relation_connections_api.py::test_strictness_warn_nested_fallback_keeps_its_list_sibling_planned``;
    this row keeps the post-execution stash membership, which pins the private
    union even when a prefetched list or the scoped-relation channel would mask
    its loss on the wire.
    """
    _seed_library_books(["apple", "banana", "avocado"])
    schema = _genres_filterable_book_schema(strictness="warn")
    genre_type = registry.get(Genre)
    assert genre_type is not None
    request = HttpRequest()
    result = schema.execute_sync(
        '{ objs { booksConnection(filter: { title: { exact: "banana" } }) '
        "{ edges { node { title } } } books { title } } }",
        context_value=request,
    )
    assert result.errors is None, result.errors
    planned = read_attr(request, "dst_optimizer_planned")
    assert isinstance(planned, frozenset)
    assert resolver_key(genre_type, "books", ("objs", "books")) in planned


def test_strictness_silent_when_planned() -> None:
    """``_check_n1`` is silent for a connection whose key is planned.

    Only a refused handoff is reported all the same (``force_unplanned``).

    The load-bearing resolver-key parity: the resolver-side ``_check_n1`` builds
    ``resolver_key(declaring_type, relation_field_name, runtime_path)`` - the
    IDENTICAL shape the walker emits for a nested connection
    (``nested_planner.py::_resolver_identities_for #"resolver_key(type_cls, field_name"``,
    called with the relation field name). When that exact key is in
    ``DST_OPTIMIZER_PLANNED`` the check is silent whatever ``root`` holds (it probes
    no instance for a connection). A divergent key
    (generated ``books_connection`` name, or the target type) would miss the
    planned set and spuriously fire - this asserts the match directly.
    """

    class GenreType(DjangoType):
        class Meta:
            model = Genre
            fields = ("id", "name")

    # The walker keys a planned connection under (declaring type, RELATION FIELD
    # NAME, runtime path) - matched here at resolve time off ``info.path``.
    info = SimpleNamespace(
        context={
            "dst_optimizer_planned": {
                resolver_key(GenreType, "books", ("objs", "booksConnection")),
            },
            "dst_optimizer_strictness": "raise",
        },
        path=response_path("objs", 0, "booksConnection"),
    )
    # No window served, yet planned -> silent. The call mirrors the
    # connection.py consultation exactly.
    _check_n1(
        info,
        SimpleNamespace(),
        "books",
        GenreType,
        kind="connection_to_attr",
        reason="not window-planned; resolving per-parent",
    )

    # Sanity counter-proof: the SAME shape with the key absent DOES fire, so the
    # silence above is the planned-key match, not an inert no-op.
    info_unplanned = SimpleNamespace(
        context={"dst_optimizer_planned": set(), "dst_optimizer_strictness": "raise"},
        path=response_path("objs", 0, "booksConnection"),
    )
    with pytest.raises(OptimizerError, match=r"Unplanned N\+1: books \("):
        _check_n1(
            info_unplanned,
            SimpleNamespace(),
            "books",
            GenreType,
            kind="connection_to_attr",
            reason="not window-planned; resolving per-parent",
        )


# ---------------------------------------------------------------------------
# Conditional ``_dst_total_count`` (spec-033 Decision 4).
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("row_numbers", "offset"),
    [((1, 2), 0), ((1,), 5)],
    ids=["populated-page", "marker-only-overshoot"],
)
def test_count_less_window_with_count_observer_falls_back_defensively(
    row_numbers: tuple[int, ...],
    offset: int,
) -> None:
    """An observed count missing from a manually drifted window requires recovery.

    The plan counts every window whose selection holds ``totalCount``, so these
    contradictory wrappers are private defense checks. Populated and marker-only pages each
    get an independent verdict rather than hiding the second assertion.
    """
    window = _WindowedConnectionRows(
        rows=_window_rows(*row_numbers),
        fallback=lambda: None,
    )
    assert (
        _resolve_from_window(
            DjangoConnection,
            window,
            info=make_info(),
            offset=offset,
            limit=2,
            want_count=True,
        )
        is None
    )


# ---------------------------------------------------------------------------
# ``_consume_window`` over hand-built windows.
# ---------------------------------------------------------------------------


def _windowed_book_connection_class(
    *,
    total_count: bool = False,
) -> type[DjangoConnection[DjangoType]]:
    """A real generated ``<TypeName>Connection`` class for direct-call pins."""
    book_type = make_django_type(
        "BookType",
        Book,
        ("id", "title"),
        meta_extra={"connection": {"total_count": True}} if total_count else None,
    )
    finalize_django_types()
    return _connection_type_for(book_type, book_type.__django_strawberry_definition__)


#: A count-free plain ``first: 2`` window row: with ``totalCount`` observed and no
#: count annotation, ``_resolve_from_window`` refuses it (the conditional-count
#: drift guard).
_COUNT_LESS_WINDOW_ROWS = _window_rows(1)

#: The planned window of an offset ``first: 2`` page, the bounds the direct-call pins derive.
_FIRST_TWO_WINDOW = make_window(limit=2)


@pytest.mark.django_db
def test_consume_window_unservable_window_runs_the_sync_fallback() -> None:
    """The unservable-window tail of ``_consume_window`` is a defensive layer.

    No live path produces it (the plan counts every window whose selection holds
    ``totalCount``, and the ambiguous-empty shapes serve from markers), but the
    resolve side must not ASSUME walker behavior: a window the resolver refuses
    (here: a count-less window under an observed ``totalCount``) recovers the
    carried per-parent queryset and runs the shipped sync pipeline.
    """
    connection_cls = _windowed_book_connection_class(total_count=True)
    calls: list[str] = []

    def _fallback() -> djmodels.QuerySet[Book]:
        calls.append("fallback")
        return Book.objects.none()

    window = _WindowedConnectionRows(
        rows=_COUNT_LESS_WINDOW_ROWS,
        fallback=_fallback,
        planned=_FIRST_TWO_WINDOW,
    )
    conn = _consume_window(
        connection_cls,
        window,
        # The page check reads the selection off ``field_nodes``; an empty one is enough.
        info=make_info(),
        before=None,
        after=None,
        first=2,
        last=None,
        max_results=100,
        want_count=True,
    )
    assert isinstance(conn, DjangoConnection)
    assert conn.edges == []

    assert calls == ["fallback"]


@pytest.mark.django_db(transaction=True)
async def test_consume_window_unservable_window_runs_the_async_fallback() -> None:
    """The async sibling: an async-iterable fallback routes through ``_attach_count_async``.

    The selection holds no page, so the count joins the empty page.
    """
    connection_cls = _windowed_book_connection_class(total_count=True)
    calls: list[str] = []

    def _fallback() -> djmodels.QuerySet[Book]:
        calls.append("fallback")
        return Book.objects.none()

    window = _WindowedConnectionRows(
        rows=_COUNT_LESS_WINDOW_ROWS,
        fallback=_fallback,
        planned=_FIRST_TWO_WINDOW,
    )
    pending = _consume_window(
        connection_cls,
        window,
        info=make_info(),
        before=None,
        after=None,
        first=2,
        last=None,
        max_results=100,
        want_count=True,
    )
    assert inspect.isawaitable(pending)
    conn = await pending
    assert conn.edges == []

    assert calls == ["fallback"]


@pytest.mark.django_db(transaction=True)
async def test_consume_window_recovery_runs_the_async_pipeline_under_async_execution() -> None:
    """The recovery the synthesized resolver carries is colored per call, like the resolver.

    Under the asynchronous executor ``_build_windowed_fallback`` hands back a
    coroutine that reads the source in a worker and awaits ``_pipeline_async``, and
    ``_consume_window`` awaits it before the per-parent tail. The target's
    ``get_queryset`` is ``async def``, which the synchronous pipeline refuses, so a
    served page proves the async pipeline ran.
    """

    async def _visible_books(
        _cls: type[DjangoType],
        queryset: djmodels.QuerySet[Book],
        _info: object,
    ) -> djmodels.QuerySet[Book]:
        return queryset.exclude(title="hidden")

    book_type = make_django_type(
        "AsyncHookBookType",
        Book,
        ("id", "title"),
        meta_extra={"connection": {"total_count": True}},
        namespace_extra={"get_queryset": classmethod(_visible_books)},
    )
    await sync_to_async(finalize_django_types)()
    definition = book_type.__django_strawberry_definition__
    connection_cls = _connection_type_for(book_type, definition)
    await sync_to_async(_seed_library_books)(["shown", "hidden"])
    info = await sync_to_async(_page_info)(connection_cls, "{ edges { node { title } } }")
    window = _WindowedConnectionRows(
        rows=_COUNT_LESS_WINDOW_ROWS,
        fallback=_build_windowed_fallback(
            book_type,
            Book.objects.all,
            info,
            definition,
            relation_field_name="books",
            declaring_type=book_type,
        ),
        planned=_FIRST_TWO_WINDOW,
    )
    pending = _consume_window(
        connection_cls,
        window,
        info=info,
        before=None,
        after=None,
        first=2,
        last=None,
        max_results=100,
        want_count=True,
    )
    assert inspect.isawaitable(pending)
    conn = await pending
    assert [read_attr(edge.node, "title") for edge in conn.edges] == ["shown"]


@pytest.mark.django_db
def test_consume_window_offset_unwindowable_shape_propagates() -> None:
    """An OFFSET connection never recovers from ``UnwindowableConnection``.

    The two bounds derivations share one ``try``, but not one outcome. A keyset
    connection treats the refusal as the defensive backward-shape handoff and
    recovers the per-parent queryset. On an offset connection the walker leaves the
    shape (here ``after`` + ``last``, a valid page) per parent, so a wrapper that
    reaches here with it is a planner fault and surfaces.
    """
    connection_cls = _windowed_book_connection_class()
    window = _WindowedConnectionRows(rows=[], fallback=Book.objects.none)
    with pytest.raises(UnwindowableConnection):
        _consume_window(
            connection_cls,
            window,
            info=make_info(),
            before=None,
            # ``after`` + ``last`` with no ``first`` / ``before`` is the
            # offset-bearing backward window the derivation refuses.
            after=to_base64("arrayconnection", 0),
            first=None,
            last=2,
            max_results=100,
            want_count=False,
        )


#: The ``CURSOR_PREFIX`` a consumer edge class declares in place of ``arrayconnection``.
_CONSUMER_CURSOR_PREFIX = "bookcursor"


def _consumer_edge_book_connection_class() -> type[DjangoConnection[DjangoType]]:
    """A ``DjangoConnection`` subclass whose edge class declares its own ``CURSOR_PREFIX``.

    No public path hands a window to a consumer connection (the planner windows
    only generated connections), so the window consumer is driven directly.
    """
    book_type = make_django_type("BookType", Book, ("id", "title"))
    # ``make_django_type`` declares a Relay-Node-shaped type, so it is the
    # ``relay.Node`` the edge is generic over.
    relay_node = cast("type[relay.Node]", book_type)
    edge_type = strawberry.type(
        new_class(
            "BookCursorEdge",
            (relay.Edge[relay_node],),
            exec_body=lambda namespace: namespace.update(CURSOR_PREFIX=_CONSUMER_CURSOR_PREFIX),
        ),
    )
    connection_type = strawberry.type(
        new_class(
            "BookCursorConnection",
            (DjangoConnection[book_type],),
            exec_body=lambda namespace: namespace.update(
                {"__annotations__": {"edges": list[edge_type]}},
            ),
        ),
    )
    finalize_django_types()
    return connection_type


def _consume_consumer_prefix_window(cursor_prefix: str) -> object:
    """Consume a window on the consumer-prefix connection from an ``after`` cursor at index 0."""
    return _consume_window(
        _consumer_edge_book_connection_class(),
        _WindowedConnectionRows(
            rows=_window_rows(1, 2, 3),
            fallback=Book.objects.none,
            planned=make_window(offset=1, limit=2),
        ),
        info=make_info(),
        before=None,
        after=to_base64(cursor_prefix, 0),
        first=2,
        last=None,
        max_results=100,
        want_count=False,
    )


@pytest.mark.django_db
def test_consume_window_serves_the_connections_own_prefix_cursor() -> None:
    """A window is bounded by a cursor under the connection's own edge prefix and mints under it."""
    conn = _consume_consumer_prefix_window(_CONSUMER_CURSOR_PREFIX)
    assert isinstance(conn, DjangoConnection)
    edges = cast("list[relay.Edge[relay.Node]]", conn.edges)
    assert [from_base64(edge.cursor) for edge in edges] == [
        (_CONSUMER_CURSOR_PREFIX, "1"),
        (_CONSUMER_CURSOR_PREFIX, "2"),
    ]


@pytest.mark.django_db
def test_consume_window_refuses_a_stock_cursor_under_a_consumer_prefix() -> None:
    """A stock ``arrayconnection`` cursor is the cursor error, never a position into the window.

    It is not a cursor this connection issued, so the window derivation refuses
    it under the connection's own edge prefix.
    """
    with pytest.raises(
        PaginationArgumentError,
        match=r"^Argument 'after' contains a non-existing value\.$",
    ):
        _consume_consumer_prefix_window(relay.Edge.CURSOR_PREFIX)
