"""Tests for input permissions, relation-path gates, and Django/Channels request decoding.

Channels scope adapters and hostile ``info.context`` reads have no HTTP mount
(fakeshop has no ASGI/WS). Filter/order permission dispatch on the wire lives in
``examples/fakeshop/test_query/test_products_api.py`` and
``examples/fakeshop/test_query/test_library_api.py``.
"""

import copy
from collections.abc import Callable
from types import SimpleNamespace
from typing import NoReturn

import pytest
import pytest_django
from apps.library.models import (
    Annotation,
    Book,
    Branch,
    Patron,
    PatronProfile,
    RepairTicket,
    SelfServeDesk,
    Shelf,
)
from apps.products.models import Category, Entry, Item, Property
from django.contrib.auth import get_user_model
from django.db.models import Model
from django.http import HttpRequest
from django.http.request import HttpHeaders
from django.test import modify_settings
from django.utils.functional import SimpleLazyObject
from graphql import GraphQLError
from typing_extensions import override

import django_strawberry_framework.sets_mixins as sm
import django_strawberry_framework.utils.permissions as perm
from django_strawberry_framework.exceptions import ConfigurationError
from django_strawberry_framework.sets_mixins import (
    ActiveInputPermissionAttrs,
    ActiveInputPermissionMixin,
)
from django_strawberry_framework.utils.input_values import (
    UNSET,
    SetInputTraversal,
    iter_active_fields,
)
from django_strawberry_framework.utils.permissions import (
    ChannelsRequestAdapter,
    DeclaredHop,
    UndeclaredHop,
    _request_from_context,
    extract_branch_value,
    flat_path_gates,
    invoke_permission_method,
    relation_path_gates,
    request_from_info,
    resolve_auth_aliases,
    set_bound_definition,
    walk_declared_relation_path,
)
from django_strawberry_framework.utils.querysets import SyncMisuseError
from django_strawberry_framework.utils.typing import object_result


def _probe_permission(target_attr: str, related_attr: str) -> ActiveInputPermissionAttrs:
    """A permission facade config naming a family's target and related-collection attributes."""
    return ActiveInputPermissionAttrs(
        family_label="Probe",
        target_attr=target_attr,
        traversal=SetInputTraversal(field_specs={}, related_attr=related_attr),
    )


_FILTER_PERMISSION = _probe_permission("filterset", "related_filters")
_ORDER_PERMISSION = _probe_permission("orderset", "related_orders")

# ---------------------------------------------------------------------------
# request_from_info -- family-labelled, shape-tolerant
# ---------------------------------------------------------------------------


class _Ctx:
    def __init__(self, request: object) -> None:
        self.request = request


@pytest.mark.parametrize("family_label", ["FilterSet", "OrderSet"])
def test_request_from_info_resolves_and_names_family(family_label: str) -> None:
    """Every ordinary Django request context resolves; bad shapes name the family."""
    request = HttpRequest()
    info_with_request = type("Info", (), {"context": _Ctx(request)})()
    assert request_from_info(info_with_request, family_label=family_label) is request

    info_bare = type("Info", (), {"context": request})()
    assert request_from_info(info_bare, family_label=family_label) is request

    info_mapping = type("Info", (), {"context": {"request": request}})()
    assert request_from_info(info_mapping, family_label=family_label) is request

    info_no_ctx = type("Info", (), {"context": None})()
    with pytest.raises(ConfigurationError, match=f"{family_label} requires"):
        request_from_info(info_no_ctx, family_label=family_label)

    info_bad = type("Info", (), {"context": object()})()
    with pytest.raises(ConfigurationError, match=f"{family_label} could not resolve"):
        request_from_info(info_bad, family_label=family_label)


# ---------------------------------------------------------------------------
# request_from_info -- the Strawberry-Channels mapping context (spec-041
# Decision 11). Duck-typed fakes only: this branch must work (and be testable)
# with no ``channels`` import anywhere in the helper.
# ---------------------------------------------------------------------------


class _FakeConsumer:
    def __init__(self, scope: object) -> None:
        self.scope = scope


class _FakeChannelsRequest:
    """The ``ChannelsRequest`` duck shape: ``consumer`` + ``body`` + request attrs."""

    def __init__(self, scope: object) -> None:
        self.consumer = _FakeConsumer(scope)
        self.body = b'{"query": "{ ping }"}'
        self.method = "POST"
        self.headers = {"content-type": "application/json"}


class _FakeInfo:
    """The ``info`` duck shape ``request_from_info`` reads: only ``context``."""

    def __init__(self, context: dict[str, object]) -> None:
        self.context = context


def _channels_info(scope: object) -> _FakeInfo:
    return _FakeInfo({"request": _FakeChannelsRequest(scope), "response": object()})


def test_channels_context_resolves_to_a_wrapping_adapter() -> None:
    """The mapping context resolves; ``.user`` / ``.session`` / ``.scope`` come from the scope."""
    user, session = object(), object()
    scope = {"user": user, "session": session, "type": "http"}
    adapter = request_from_info(_channels_info(scope), family_label="FilterSet")
    assert isinstance(adapter, ChannelsRequestAdapter)
    assert adapter.user is user
    assert adapter.session is session
    assert adapter.scope is scope


def test_channels_adapter_delegates_unknown_attributes_to_the_wrapped_request() -> None:
    """An attribute the adapter does not supply falls through to the ``ChannelsRequest``."""
    scope = {"user": object()}
    info = _channels_info(scope)
    adapter = request_from_info(info, family_label="OrderSet")
    assert isinstance(adapter, ChannelsRequestAdapter)
    wrapped = info.context["request"]
    assert isinstance(wrapped, _FakeChannelsRequest)
    assert adapter.body is wrapped.body
    # A genuinely missing attribute is a normal AttributeError, not a swallow.
    with pytest.raises(AttributeError):
        _ = adapter.definitely_not_a_request_attribute


@pytest.mark.parametrize(
    "duplicate",
    [copy.copy, copy.deepcopy],
    ids=["copy", "deepcopy"],
)
def test_a_channels_adapter_copies_with_its_scope_and_wrapped_request(
    duplicate: Callable[[object], object],
) -> None:
    """A copy reads the scope and delegates to the wrapped request, as the original does."""
    adapter = ChannelsRequestAdapter(
        SimpleNamespace(body=b"payload"),
        {"user": "reader", "path": "/graphql/"},
    )
    copied = duplicate(adapter)
    assert isinstance(copied, ChannelsRequestAdapter)
    assert copied is not adapter
    assert (copied.user, copied.path, copied.body) == ("reader", "/graphql/", b"payload")


def test_channels_adapter_scope_fields_default_to_none_when_middleware_absent() -> None:
    """No ``AuthMiddlewareStack`` in the stack: ``.user`` / ``.session`` are ``None``, not errors."""
    adapter = request_from_info(_channels_info({"type": "http"}), family_label="FilterSet")
    assert isinstance(adapter, ChannelsRequestAdapter)
    assert adapter.user is None
    assert adapter.session is None


def test_channels_adapter_supports_permission_hooks_reading_both_kinds_of_attribute() -> None:
    """A consumer-style gate reading one scope-backed and one delegated attribute succeeds."""
    user = object()
    info = _channels_info({"user": user})
    adapter = request_from_info(info, family_label="FilterSet")

    seen = {}

    class _Gate:
        def check_name_permission(self, request: ChannelsRequestAdapter) -> None:
            seen["user"] = request.user  # scope-backed
            seen["body"] = request.body  # delegated to the wrapped request

    invoke_permission_method(_Gate(), "name", adapter)
    assert seen == {"user": user, "body": b'{"query": "{ ping }"}'}


@pytest.mark.parametrize(
    "context",
    [
        {"request": object()},  # no ``consumer.scope`` duck shape
        {"response": object()},  # no ``request`` key at all
        {"request": None},
        {},
    ],
)
def test_non_channels_mapping_shapes_still_raise_the_family_labelled_error(
    context: dict[str, object],
) -> None:
    """Mapping contexts that are not Channels-shaped keep the final ``ConfigurationError``."""
    info = type("Info", (), {"context": context})()
    with pytest.raises(ConfigurationError, match="FilterSet could not resolve"):
        request_from_info(info, family_label="FilterSet")


def test_non_mapping_scope_is_not_recognized_as_channels() -> None:
    """A ``consumer.scope`` that is not a mapping falls through to the final error."""
    request = _FakeChannelsRequest({})
    request.consumer.scope = ["not", "a", "mapping"]
    info = type("Info", (), {"context": {"request": request}})()
    with pytest.raises(ConfigurationError, match="OrderSet could not resolve"):
        request_from_info(info, family_label="OrderSet")


# ---------------------------------------------------------------------------
# request_from_info -- Strawberry's WebSocket context puts the consumer itself
# at context["request"], so its ASGI scope is direct at request.scope.
# ---------------------------------------------------------------------------


class _FakeWSConsumer:
    """The ``GraphQLWSConsumer`` duck shape: the consumer is the request."""

    def __init__(self, scope: object) -> None:
        self.scope = scope
        self.channel_name = "specific..inmemory!probe"


def _channels_ws_info(scope: object) -> _FakeInfo:
    consumer = _FakeWSConsumer(scope)
    return _FakeInfo({"request": consumer, "ws": consumer})


def test_channels_websocket_context_resolves_to_a_wrapping_adapter() -> None:
    """Direct scope fields resolve and other consumer attributes still delegate."""
    user, session = object(), object()
    scope = {"user": user, "session": session, "type": "websocket"}
    adapter = request_from_info(_channels_ws_info(scope), family_label="FilterSet")
    assert isinstance(adapter, ChannelsRequestAdapter)
    assert adapter.user is user
    assert adapter.session is session
    assert adapter.scope is scope
    assert adapter.channel_name == "specific..inmemory!probe"


def test_channels_websocket_scope_fields_default_to_none_when_middleware_absent() -> None:
    """A WS scope with no ``user`` key -> ``.user`` / ``.session`` are ``None``, not errors."""
    adapter = request_from_info(
        _channels_ws_info({"type": "websocket"}),
        family_label="OrderSet",
    )
    assert isinstance(adapter, ChannelsRequestAdapter)
    assert adapter.user is None
    assert adapter.session is None


@pytest.mark.parametrize(
    ("info_for", "scope", "method"),
    [
        (_channels_info, {"type": "http", "method": "POST"}, "POST"),
        # An ASGI WebSocket scope has no ``method``; its handshake is a GET.
        (_channels_ws_info, {"type": "websocket"}, "GET"),
    ],
    ids=["http", "websocket"],
)
def test_channels_adapter_reads_django_request_attributes_off_the_scope(
    info_for: Callable[[object], _FakeInfo],
    scope: dict[str, object],
    method: str,
) -> None:
    """``headers`` / ``COOKIES`` / ``path`` / ``method`` / ``consumer`` read as Django's do.

    The query string is not UTF-8: a hostile one must not break a header read.
    """
    info = info_for(
        {
            **scope,
            "path": "/graphql/",
            "query_string": b"\xff",
            "headers": [
                (b"authorization", b"Bearer token"),
                (b"cookie", b"tenant=acme; theme=dark"),
            ],
        },
    )
    adapter = request_from_info(info, family_label="FilterSet")
    assert isinstance(adapter, ChannelsRequestAdapter)
    wrapped = info.context["request"]
    headers = adapter.headers
    assert isinstance(headers, HttpHeaders)
    assert headers["Authorization"] == headers["authorization"] == "Bearer token"
    assert adapter.COOKIES == {"tenant": "acme", "theme": "dark"}
    assert adapter.path == "/graphql/"
    assert adapter.method == method
    assert adapter.consumer is getattr(wrapped, "consumer", wrapped)


def test_non_mapping_websocket_scope_is_not_recognized_as_channels() -> None:
    """A direct WebSocket scope must still be a mapping."""
    info = _channels_ws_info(["not", "a", "mapping"])
    with pytest.raises(ConfigurationError, match="OrderSet could not resolve"):
        request_from_info(info, family_label="OrderSet")


def test_mapping_request_must_be_a_django_request_or_channels_context() -> None:
    """A mapping's arbitrary ``request`` value must not bypass request validation."""

    class _Context(dict[str, object]):
        pass

    info = type("Info", (), {"context": _Context(request=object())})()
    with pytest.raises(ConfigurationError, match="OrderSet could not resolve"):
        request_from_info(info, family_label="OrderSet")


def test_request_like_attribute_context_remains_supported() -> None:
    """Non-mapping wrappers may carry the request-like object used by mutation hooks."""
    request = object()
    context = type("Context", (), {"request": request})()
    info = type("Info", (), {"context": context})()
    assert request_from_info(info, family_label="DjangoMutation") is request


def test_info_context_descriptor_error_propagates() -> None:
    """A consumer ``info.context`` descriptor's own exception propagates unchanged."""

    class _Info:
        @property
        def context(self) -> NoReturn:
            raise RuntimeError("context descriptor exploded")

    with pytest.raises(RuntimeError, match="context descriptor exploded"):
        request_from_info(_Info(), family_label="FilterSet")


def test_unresolvable_request_context_message_is_pinned() -> None:
    """The unresolvable-context rejection names the context's real class."""
    info = type("Info", (), {"context": object()})()
    with pytest.raises(ConfigurationError) as excinfo:
        request_from_info(info, family_label="FilterSet")
    assert str(excinfo.value) == (
        "FilterSet could not resolve a Django HttpRequest from `info.context` "
        "(got object). Expected `info.context.request`, a bare "
        "HttpRequest, a mapping whose `request` is an HttpRequest, or a Strawberry "
        "Channels mapping context whose `request` carries an ASGI scope "
        '(`context["request"].consumer.scope` for the HTTP consumer, '
        '`context["request"].scope` for the WebSocket consumer).'
    )


# ---------------------------------------------------------------------------
# extract_branch_value
# ---------------------------------------------------------------------------


def test_extract_branch_value_collapses_unset_and_none() -> None:
    """``UNSET`` collapses to None ("branch not supplied"); a supplied value passes through."""
    holder = {"branch": UNSET, "real": 5}
    assert extract_branch_value(holder, "branch") is None
    assert extract_branch_value(holder, "real") == 5
    assert extract_branch_value(holder, "missing") is None
    assert extract_branch_value(SimpleNamespace(real=5), "real") == 5
    assert extract_branch_value(None, "branch") is None


# ---------------------------------------------------------------------------
# invoke_permission_method -- fire + dedup
# ---------------------------------------------------------------------------


def test_invoke_permission_method_fires_once_and_dedupes() -> None:
    calls: list[str] = []

    class _Bare:
        def check_name_permission(self, _request: object) -> None:
            calls.append("name")

    fired: set[str] = set()
    invoke_permission_method(_Bare(), "name", HttpRequest(), fired=fired)
    invoke_permission_method(_Bare(), "name", HttpRequest(), fired=fired)
    assert calls == ["name"]
    # A field with no matching method is a silent no-op.
    invoke_permission_method(_Bare(), "absent", HttpRequest(), fired=fired)
    assert calls == ["name"]


def test_invoke_permission_method_rejects_an_async_gate_instead_of_silently_allowing() -> None:
    """An ``async def`` permission gate raises ``SyncMisuseError``, never a silent allow."""
    denied: list[str] = []

    class _Bare:
        async def check_name_permission(self, _request: object) -> NoReturn:
            # Would DENY, but as an ``async def`` it can never run under the sync
            # permission pass; the guard must reject the coroutine, not treat it as
            # a truthy success.
            denied.append("should-not-fire-but-must-not-be-silently-allowed")
            raise AssertionError("async gate body reached in a sync context")

    with pytest.raises(SyncMisuseError, match="check_name_permission returned a coroutine"):
        invoke_permission_method(_Bare(), "name", HttpRequest())

    # The coroutine was closed by the guard, never awaited, and its body never ran.
    assert denied == []


def test_invoke_permission_method_passes_a_normal_sync_return_through() -> None:
    """A plain sync gate returning ``None`` (the documented shape) is unaffected by the guard."""
    fired: set[str] = set()

    class _Bare:
        def check_name_permission(self, _request: object) -> None:
            return None

    # No raise, and the fire is recorded for the dedup set.
    invoke_permission_method(_Bare(), "name", HttpRequest(), fired=fired)
    assert "check_name_permission" in fired


def test_invoke_permission_method_rejects_a_non_callable_gate_slot() -> None:
    """A DECLARED non-callable gate is a ConfigurationError, never a silent skip.

    A bare ``callable()`` probe treated ``check_name_permission = 42`` exactly
    like an absent gate: the intended gate never ran and nothing signaled -- the
    same authorization no-op the async-gate guard closes. Misconfiguration on a
    permission seam fails loud instead.
    """
    fired: set[str] = set()

    class _Bare:
        check_name_permission = 42  # a misconfigured, non-callable gate slot

    with pytest.raises(
        ConfigurationError,
        match=r"_Bare permission gate 'check_name_permission' must be callable",
    ):
        invoke_permission_method(_Bare(), "name", HttpRequest(), fired=fired)
    assert fired == set()

    # The full walk reaches the same guard through the family dispatch.
    class _DuckRelated:
        pass

    class _Set(ActiveInputPermissionMixin):
        _permission = _FILTER_PERMISSION
        check_name_permission = "not-a-callable"

        @override
        @classmethod
        def _permission_walk_gates(cls, fields: object) -> tuple[tuple[type[object], str], ...]:
            return ()

        @override
        @classmethod
        def _active_permission_targets(
            cls,
            fields: object,
        ) -> tuple[list[str], list[tuple[str, object, tuple[object, ...]]]]:
            return ["name"], [("duck", _DuckRelated(), ({"x": 1},))]

    # ``bare`` must be an instance of the set class (the mixin's
    # ``object.__new__(cls)`` contract) for the class-declared gate slot to be
    # visible through instance attribute access.
    with pytest.raises(ConfigurationError, match="must be callable"):
        _Set._run_permission_checks(
            {"name": "x"},
            HttpRequest(),
            _fired={},
            _bare=object.__new__(_Set),
        )


@pytest.mark.parametrize(
    ("slot", "expected"),
    [(10**5000, "an unprintable int"), ([10**5000], "an unprintable list")],
    ids=["int", "list"],
)
def test_invoke_permission_method_non_callable_slot_refusal_survives_unprintable_values(
    slot: object,
    expected: str,
) -> None:
    """A non-callable slot holding an unprintable value still refuses as ``ConfigurationError``.

    The refusal spells the offending slot; a bare ``repr`` of a >4300-digit int (direct
    or inside a builtin container) raises ``ValueError`` from CPython's digit limit, so
    the promised ``ConfigurationError`` never lands.
    """
    bare_cls = type("_Bare", (), {"check_name_permission": slot})
    fired: set[str] = set()
    with pytest.raises(ConfigurationError) as excinfo:
        invoke_permission_method(bare_cls(), "name", HttpRequest(), fired=fired)
    assert "must be callable" in str(excinfo.value)
    assert f"got {expected}." in str(excinfo.value)
    assert fired == set()


def test_invoke_permission_method_propagates_a_gate_descriptor_error() -> None:
    """The gate slot is the consumer class's own attribute: its exception propagates."""

    class _GateSet:
        @property
        def check_name_permission(self) -> NoReturn:
            raise RuntimeError("gate descriptor exploded")

    with pytest.raises(RuntimeError, match="gate descriptor exploded"):
        invoke_permission_method(_GateSet(), "name", HttpRequest())


def test_invoke_permission_method_treats_a_none_slot_as_absent() -> None:
    """``check_name_permission = None`` stays a silent no-op (indistinguishable from absent)."""

    class _Bare:
        check_name_permission = None

    fired: set[str] = set()
    invoke_permission_method(_Bare(), "name", HttpRequest(), fired=fired)
    assert fired == set()


def _returning_gate(result: object, calls: list[object]) -> Callable[[object, object], object]:
    def _check(_self: object, _request: object) -> object:
        calls.append(result)
        return result

    return _check


def test_invoke_permission_method_never_records_a_denying_gate() -> None:
    """A returned denial is not recorded in the dedup set, so a later fire runs the gate again.

    The denial itself (every return but ``None`` / ``True``, the exact message, no
    extensions) is pinned live by
    ``examples/fakeshop/test_query/test_products_api.py::test_products_category_name_gate_denies_on_any_return_but_none_or_true``.
    """
    calls: list[object] = []

    class _Bare:
        check_name_permission = _returning_gate(result=False, calls=calls)

    fired: set[str] = set()
    with pytest.raises(GraphQLError) as first:
        invoke_permission_method(_Bare(), "name", HttpRequest(), fired=fired)
    with pytest.raises(GraphQLError) as second:
        invoke_permission_method(_Bare(), "name", HttpRequest(), fired=fired)
    assert (first.type, second.type) == (GraphQLError, GraphQLError)
    assert fired == set()
    assert len(calls) == 2


def test_invoke_permission_method_never_records_a_refused_async_gate() -> None:
    """A refused ``async def`` gate is not recorded as fired.

    The refusal, its message and the unawaited coroutine are pinned live by
    ``examples/fakeshop/test_query/test_products_api.py::test_products_category_name_async_gate_is_refused_whatever_it_would_return``.
    """

    class _Bare:
        async def check_name_permission(self, _request: object) -> object:
            return True

    fired: set[str] = set()
    with pytest.raises(SyncMisuseError):
        invoke_permission_method(_Bare(), "name", HttpRequest(), fired=fired)
    assert fired == set()


def test_flat_relation_path_gate_denies_on_a_false_return() -> None:
    """A flat path stops at the first returned denial; the denied gate is not recorded.

    ``category__name`` fires ``Item.check_category_permission`` (allows with
    ``True``) and then ``Category.check_name_permission``, which returns
    ``False`` and denies.
    """
    calls: list[object] = []

    class Category:
        check_name_permission = _returning_gate(result=False, calls=calls)

    class Item(ActiveInputPermissionMixin):
        _permission = _FILTER_PERMISSION
        related_filters = {"category": _Rel("category", Category, target_attr="filterset")}
        check_category_permission = _returning_gate(result=True, calls=calls)

    fired: dict[type[object], set[str]] = {}
    with pytest.raises(GraphQLError, match="Not authorized to use name on Category"):
        _fire_flat(Item, "category__name", fired=fired)
    assert calls == [True, False]
    assert fired[Item] == {"check_category_permission"}
    assert fired[Category] == set()


def test_nested_branch_gate_denies_on_a_false_return() -> None:
    """A parent per-branch gate returning ``False`` denies the nested branch and is not recorded."""
    calls: list[str] = []

    class _Child(ActiveInputPermissionMixin):
        @override
        @classmethod
        def _run_permission_checks(
            cls,
            input_value: object,
            request: object,
            *,
            _fired: dict[type[object], set[str]] | None = None,
            _bare: ActiveInputPermissionMixin | None = None,
            _depth: int = 0,
        ) -> None:
            calls.append("child._run")

    related_obj = type("Rel", (), {"orderset": _Child})()

    class _Parent(ActiveInputPermissionMixin):
        _permission = _ORDER_PERMISSION

        @override
        @classmethod
        def _permission_walk_gates(cls, fields: object) -> tuple[tuple[type[object], str], ...]:
            return ()

        @override
        @classmethod
        def _active_permission_targets(
            cls,
            fields: object,
        ) -> tuple[list[str], list[tuple[str, object, tuple[object, ...]]]]:
            return ["name"], [("child", related_obj, ({"x": 1},))]

        def check_name_permission(self, _request: object) -> bool:
            calls.append("parent.name")
            return True

        def check_child_permission(self, _request: object) -> bool:
            calls.append("parent.child")
            return False

    fired: dict[type[object], set[str]] = {}
    with pytest.raises(GraphQLError, match="Not authorized to use child on _Parent"):
        _Parent._run_permission_checks(
            {"name": "v", "child": {"x": 1}},
            HttpRequest(),
            _fired=fired,
            _bare=object.__new__(_Parent),
        )
    assert calls == ["parent.name", "child._run", "parent.child"]
    assert fired[_Parent] == {"check_name_permission"}


# ---------------------------------------------------------------------------
# relation_path_gates -- flat traversal leaves are gated like their
# nested twins (the shared representational-bypass fix, both families).
# ---------------------------------------------------------------------------


class _Rel:
    """Duck-typed RelatedFilter/RelatedOrder: an ORM ``field_name`` + a target set."""

    def __init__(
        self,
        field_name: object,
        target: object,
        *,
        target_attr: str,
    ) -> None:
        self.field_name = field_name
        setattr(self, target_attr, target)


def _record_gate(store: list[str], label: str) -> Callable[[object, object], None]:
    def _check(_self: object, _request: object) -> None:
        store.append(label)

    return _check


def _fire_flat(
    owner: type[ActiveInputPermissionMixin],
    source_path: str,
    *,
    fired: dict[type[object], set[str]],
) -> None:
    """Fire the gates ``_run_permission_checks`` fires for a flat leaf's ORM path."""
    for gate_cls, gate_path in relation_path_gates(owner, source_path):
        sm._fire_gate_on_class(gate_cls, gate_path, HttpRequest(), fired=fired)


def test_flat_relation_path_gates_fires_the_deep_target_chain() -> None:
    """A deep flat path fires each parent relation gate plus the terminal field gate.

    ``entries__property__category__name`` fires the SAME gates the nested twin
    (``entries: {some: {property: {category: {name}}}}``) would: the branch gate on each
    intermediate set and ``check_name_permission`` on the terminal target set.
    """
    calls: list[str] = []

    class Category:
        check_name_permission = _record_gate(calls, "Category.name")

    class Property:
        related_filters = {"category": _Rel("category", Category, target_attr="filterset")}
        check_category_permission = _record_gate(calls, "Property.category")

    class Entry:
        related_filters = {"property": _Rel("property", Property, target_attr="filterset")}
        check_property_permission = _record_gate(calls, "Entry.property")

    class Item(ActiveInputPermissionMixin):
        _permission = _FILTER_PERMISSION
        related_filters = {"entries": _Rel("entries", Entry, target_attr="filterset")}
        check_entries_permission = _record_gate(calls, "Item.entries")

    _fire_flat(Item, "entries__property__category__name", fired={})
    assert calls == [
        "Item.entries",
        "Entry.property",
        "Property.category",
        "Category.name",
    ]


def test_undeclared_walk_reads_no_relation_of_a_set_with_no_model() -> None:
    """The visibility reading walks undeclared relations off the set's model; a model-less set has none."""

    class Modelless(ActiveInputPermissionMixin):
        _permission = _FILTER_PERMISSION
        related_filters: dict[str, object] = {}

    assert walk_declared_relation_path(
        Modelless,
        "shelves__code",
        undeclared=True,
    ) == ((), ("shelves", "code"))


def test_undeclared_walk_reads_declared_hops_then_one_undeclared_hop_per_relation() -> None:
    """Past the last declared hop the visibility reading walks each relation, recording its model.

    The declared reading of the same path stops at the declared hop and hands
    back every segment after it.
    """

    class EntrySet:
        related_filters: dict[str, object] = {}
        _meta = SimpleNamespace(model=Entry)

    class ItemSet(ActiveInputPermissionMixin):
        _permission = _FILTER_PERMISSION
        related_filters: dict[str, object] = {
            "entries": _Rel("entries", EntrySet, target_attr="filterset"),
        }
        _meta = SimpleNamespace(model=Item)

    path = "entries__property__category__name"
    hops, remainder = walk_declared_relation_path(
        ItemSet,
        path,
        undeclared=True,
    )
    assert remainder == ("name",)
    declared, *undeclared = hops
    assert isinstance(declared, DeclaredHop)
    assert (declared.owner, declared.declared_attr, declared.target) == (
        ItemSet,
        "entries",
        EntrySet,
    )
    assert declared.related_obj is ItemSet.related_filters["entries"]
    assert all(isinstance(hop, UndeclaredHop) for hop in undeclared)
    assert [
        (hop.owner, hop.declared_attr, hop.model)
        for hop in undeclared
        if isinstance(hop, UndeclaredHop)
    ] == [(EntrySet, "property", Property), (None, "category", Category)]

    declared_only, rest = walk_declared_relation_path(
        ItemSet,
        path,
    )
    assert declared_only == (declared,)
    assert rest == ("property", "category", "name")


def test_walk_declared_relation_path_returns_the_hops_and_the_path_left_on_the_last_target() -> (
    None
):
    """The walk reads the declared chain a flat path spells and hands back the rest.

    The longest ``field_name`` match is one hop; the walk stops at a segment no
    declaration claims and after a hop whose target is not a class; a
    relation-key path consumes its last relation as a hop and leaves nothing.
    """

    class Category:
        related_filters: dict[str, object] = {}

    class Version:
        related_filters: dict[str, object] = {}

    class Item(ActiveInputPermissionMixin):
        _permission = _FILTER_PERMISSION
        related_filters = {
            "category": _Rel("category", Category, target_attr="filterset"),
            "version": _Rel("target_version", Version, target_attr="filterset"),
            "milestone": _Rel("target_version__milestone", Category, target_attr="filterset"),
            "dangling": _Rel("dangling", None, target_attr="filterset"),
        }

    def _walk(
        path: str,
    ) -> tuple[list[tuple[type[object] | None, str, type[object] | None]], tuple[str, ...]]:
        hops, remainder = walk_declared_relation_path(
            Item,
            path,
        )
        return [(hop.owner, hop.declared_attr, hop.target) for hop in hops], remainder

    assert _walk("name") == ([], ("name",))
    assert _walk("category") == ([(Item, "category", Category)], ())
    assert _walk("category__name") == ([(Item, "category", Category)], ("name",))
    assert _walk("category__parent__name") == ([(Item, "category", Category)], ("parent", "name"))
    assert _walk("target_version__milestone__name") == ([(Item, "milestone", Category)], ("name",))
    assert _walk("target_version__milestone") == ([(Item, "milestone", Category)], ())
    assert _walk("target_version__code") == ([(Item, "version", Version)], ("code",))
    assert _walk("dangling__name") == ([(Item, "dangling", None)], ("name",))
    assert _walk("undeclared__name") == ([], ("undeclared", "name"))


def test_walk_matches_a_branch_into_a_descendant_set_by_either_spelling() -> None:
    """A branch into a set over a multi-table descendant matches its path continued down the links.

    ``venue`` reaches ``Venue``; the target set is over ``SelfServeDesk``, so the walk
    reads ``venue__lendingdesk__selfservedesk`` as the same hop as ``venue``, leaving
    the rest on the descendant. A path continuing only part of the way is the shorter
    spelling, its remaining segments left on the target set.
    """

    class KioskSet:
        related_filters: dict[str, object] = {}
        _meta = SimpleNamespace(model=SelfServeDesk)

    class TicketSet(ActiveInputPermissionMixin):
        _permission = _FILTER_PERMISSION
        related_filters: dict[str, object] = {
            "desk": _Rel("venue", KioskSet, target_attr="filterset"),
        }
        _meta = SimpleNamespace(model=RepairTicket)

    def _walk(
        path: str,
    ) -> tuple[list[tuple[type[object] | None, str, type[object] | None]], tuple[str, ...]]:
        hops, remainder = walk_declared_relation_path(
            TicketSet,
            path,
        )
        return [(hop.owner, hop.declared_attr, hop.target) for hop in hops], remainder

    hop = [(TicketSet, "desk", KioskSet)]
    assert _walk("venue__faults") == (hop, ("faults",))
    assert _walk("venue__lendingdesk__selfservedesk__faults") == (hop, ("faults",))
    assert _walk("venue__lendingdesk__selfservedesk") == (hop, ())
    assert _walk("venue__lendingdesk__window_count") == (hop, ("lendingdesk", "window_count"))


def test_flat_relation_path_gates_resolves_a_renamed_branch_by_field_name() -> None:
    """A hop is matched on ``field_name`` (ORM accessor), not the public attr name.

    ``visible_shelves = RelatedFilter(ShelfFilter, field_name="shelves")`` has a
    public attr (``visible_shelves``) that differs from its ORM ``field_name``
    (``shelves``). The flat source path uses the ORM name (``shelves__code``); the
    hop still resolves, and the branch gate fired is keyed on the PUBLIC attr so it
    matches the gate the nested form fires.
    """
    calls: list[str] = []

    class Shelf:
        check_code_permission = _record_gate(calls, "Shelf.code")

    class Book(ActiveInputPermissionMixin):
        _permission = _FILTER_PERMISSION
        related_filters = {
            "visible_shelves": _Rel("shelves", Shelf, target_attr="filterset"),
        }
        check_visible_shelves_permission = _record_gate(calls, "Book.visible_shelves")

    _fire_flat(Book, "shelves__code", fired={})
    assert calls == ["Book.visible_shelves", "Shelf.code"]


def test_flat_relation_path_gates_fires_the_branch_gate_of_a_relation_key_leaf() -> None:
    """A relation-key leaf (``shelves__isnull``) walks its declared branch, so its gate fires.

    The leaf reads the branch's target rows like its nested twin does, so the
    branch gate keyed on the PUBLIC attr fires; nothing remains on the target,
    so no target field gate fires.
    """
    calls: list[str] = []

    class Shelf:
        check_shelves_permission = _record_gate(calls, "Shelf.shelves")

    class Book(ActiveInputPermissionMixin):
        _permission = _FILTER_PERMISSION
        related_filters = {
            "visible_shelves": _Rel("shelves", Shelf, target_attr="filterset"),
        }
        check_visible_shelves_permission = _record_gate(calls, "Book.visible_shelves")

    _fire_flat(Book, "shelves", fired={})
    assert calls == ["Book.visible_shelves"]


def test_flat_relation_path_gates_prefers_composite_branch_prefix() -> None:
    """A multi-hop RelatedFilter branch wins over a shorter overlapping branch.

    ``milestone`` can be declared over ``target_version__milestone`` while a
    separate ``target_version`` branch also exists. A flat
    ``target_version__milestone__key`` leaf must gate the declared composite
    branch and its target, not descend through the shorter branch and stop
    before the target permission hook.
    """
    calls: list[str] = []

    class Milestone:
        check_key_permission = _record_gate(calls, "Milestone.key")

    class TargetVersion:
        related_filters: dict[str, object] = {}

    class Card(ActiveInputPermissionMixin):
        _permission = _FILTER_PERMISSION
        related_filters = {
            "milestone": _Rel(
                "target_version__milestone",
                Milestone,
                target_attr="filterset",
            ),
            "target_version": _Rel(
                "target_version",
                TargetVersion,
                target_attr="filterset",
            ),
        }
        check_milestone_permission = _record_gate(calls, "Card.milestone")

    _fire_flat(Card, "target_version__milestone__key", fired={})
    assert calls == ["Card.milestone", "Milestone.key"]


def test_flat_relation_path_gates_stops_at_an_unresolved_hop() -> None:
    """A relation hop with no declared RelatedFilter stops the walk (no guessing)."""
    calls: list[str] = []

    class Item(ActiveInputPermissionMixin):
        _permission = _FILTER_PERMISSION
        related_filters: dict[str, object] = {}  # no ``author`` RelatedFilter declared
        check_author_permission = _record_gate(calls, "Item.author")

    _fire_flat(Item, "author__name", fired={})
    # No declared related object for ``author`` -> no target gate is fired and no
    # FilterSet is guessed. The owner's flat-path gate (fired by the caller,
    # not here) remains the authorization point.
    assert calls == []


@pytest.mark.parametrize(
    ("path", "expected"),
    [
        pytest.param("pk", ["Book.id"], id="own-pk"),
        pytest.param("shelf_id", ["Book.shelf", "Book.shelves", "Shelf.id"], id="column"),
        pytest.param(
            "shelf__pk",
            [
                "Book.shelf__id",
                "Book.shelves",
                "Shelf.pk",
                "Shelf.id",
            ],
            id="crossed-pk",
        ),
        pytest.param(
            "shelf__branch_id",
            [
                "Book.shelf__branch",
                "Book.shelves",
                "Shelf.branch_id",
                "Shelf.home",
                "Branch.id",
            ],
            id="crossed-column",
        ),
        pytest.param(
            "shelf__branch",
            ["Book.shelves", "Shelf.home", "Branch.id"],
            id="own-names",
        ),
    ],
)
def test_flat_path_gates_reads_a_column_and_pk_as_the_field_they_name(
    path: str,
    expected: list[str],
) -> None:
    """``shelf_id`` walks the branch on ``shelf`` and ``pk`` fires ``id``, beside the names as written."""

    class BranchSet(ActiveInputPermissionMixin):
        _permission = _FILTER_PERMISSION
        related_filters: dict[str, object] = {}
        _meta = SimpleNamespace(model=Branch)

    class ShelfSet(ActiveInputPermissionMixin):
        _permission = _FILTER_PERMISSION
        related_filters: dict[str, object] = {
            "home": _Rel("branch", BranchSet, target_attr="filterset"),
        }
        _meta = SimpleNamespace(model=Shelf)

    class BookSet(ActiveInputPermissionMixin):
        _permission = _FILTER_PERMISSION
        related_filters: dict[str, object] = {
            "shelves": _Rel("shelf", ShelfSet, target_attr="filterset"),
        }
        _meta = SimpleNamespace(model=Book)

    assert [
        f"{owner.__name__.removesuffix('Set')}.{gate}"
        for owner, gate in flat_path_gates(BookSet, path)
    ] == expected


def test_relation_path_gates_follows_a_key_that_is_a_relation() -> None:
    """``profile`` holds ``Patron.id``, so it fires the patron set's key gate behind the profile's."""

    class PatronSet(ActiveInputPermissionMixin):
        _permission = _FILTER_PERMISSION
        related_filters: dict[str, object] = {}
        _meta = SimpleNamespace(model=Patron)

    class ProfileSet(ActiveInputPermissionMixin):
        _permission = _FILTER_PERMISSION
        related_filters: dict[str, object] = {
            "owner": _Rel("patron", PatronSet, target_attr="filterset"),
        }
        _meta = SimpleNamespace(model=PatronProfile)

    class AnnotationSet(ActiveInputPermissionMixin):
        _permission = _FILTER_PERMISSION
        related_filters: dict[str, object] = {
            "page": _Rel("profile", ProfileSet, target_attr="filterset"),
        }
        _meta = SimpleNamespace(model=Annotation)

    assert relation_path_gates(AnnotationSet, "profile") == (
        (AnnotationSet, "page"),
        (ProfileSet, "patron"),
        (ProfileSet, "owner"),
        (PatronSet, "id"),
    )


def test_relation_path_gates_reads_a_set_its_own_key_leads_back_to_once() -> None:
    """A parent-link branch onto the set declaring it ends the key walk instead of recursing."""

    class KioskSet(ActiveInputPermissionMixin):
        _permission = _FILTER_PERMISSION
        related_filters: dict[str, object] = {}
        _meta = SimpleNamespace(model=SelfServeDesk)

    KioskSet.related_filters["again"] = _Rel("lendingdesk_ptr", KioskSet, target_attr="filterset")
    keys = [(KioskSet, name) for name in ("id", "venue_ptr", "lendingdesk_ptr")]
    assert relation_path_gates(KioskSet, "lendingdesk_ptr") == (
        (KioskSet, "again"),
        *keys,
        (KioskSet, "again"),
        *keys,
    )


def test_flat_relation_path_gates_dedupes_against_the_nested_twin() -> None:
    """Flat and nested twins share the per-class ``fired`` map: each gate fires once."""
    calls: list[str] = []

    class Category:
        check_name_permission = _record_gate(calls, "Category.name")

    class Item(ActiveInputPermissionMixin):
        _permission = _FILTER_PERMISSION
        related_filters = {"category": _Rel("category", Category, target_attr="filterset")}
        check_category_permission = _record_gate(calls, "Item.category")

    fired: dict[type, set[str]] = {}
    # First the flat leaf...
    _fire_flat(Item, "category__name", fired=fired)
    # ...then the same path again (as the nested twin would, sharing ``fired``).
    _fire_flat(Item, "category__name", fired=fired)
    assert calls == ["Item.category", "Category.name"]


def test_flat_relation_path_gates_works_for_the_order_family() -> None:
    """The shared fix covers the order family (``related_orders`` / ``orderset``).

    The order side exposes flat relation-traversal order fields via the
    ``Meta.fields = ["category__name"]`` shorthand; the same representational
    bypass is closed by the same shared walk with the order-family config.
    """
    calls: list[str] = []

    class CategoryOrder:
        check_name_permission = _record_gate(calls, "CategoryOrder.name")

    class ItemOrder(ActiveInputPermissionMixin):
        _permission = _ORDER_PERMISSION
        related_orders = {"category": _Rel("category", CategoryOrder, target_attr="orderset")}
        check_category_permission = _record_gate(calls, "ItemOrder.category")

    _fire_flat(ItemOrder, "category__name", fired={})
    assert calls == ["ItemOrder.category", "CategoryOrder.name"]


def test_flat_relation_path_gates_falls_back_to_declared_attribute_when_field_name_is_none() -> (
    None
):
    """When field_name is None or omitted, the declared attribute name is used.

    In RelatedOrder(AuthorOrder) or RelatedFilter(AuthorFilter), field_name is None
    on the class declaration. A flat relation traversal (``author__name``) must fall
    back to the declared attribute key (``author``) rather than skipping the branch.
    """
    calls: list[str] = []

    class AuthorOrder:
        check_name_permission = _record_gate(calls, "AuthorOrder.name")

    class BookOrder(ActiveInputPermissionMixin):
        _permission = _ORDER_PERMISSION
        # field_name is None (the default for RelatedOrder(Target))
        related_orders = {"author": _Rel(None, AuthorOrder, target_attr="orderset")}
        check_author_permission = _record_gate(calls, "BookOrder.author")

    _fire_flat(BookOrder, "author__name", fired={})
    assert calls == ["BookOrder.author", "AuthorOrder.name"]


def test_flat_relation_path_gates_stops_when_a_mid_chain_target_is_unresolved() -> None:
    """A hop whose related object's target set resolves to ``None`` stops the walk.

    A ``RelatedFilter``/``RelatedOrder`` whose lazy target has not resolved (or is
    unresolvable) exposes ``None`` at ``target_attr``; the branch gate on the
    current set still fires, but the walk stops rather than descending into
    ``None`` (so no terminal gate is fired on a phantom target).
    """
    calls: list[str] = []

    class Item(ActiveInputPermissionMixin):
        _permission = _FILTER_PERMISSION
        # ``category`` matches the hop but its target filterset is unresolved.
        related_filters = {"category": _Rel("category", None, target_attr="filterset")}
        check_category_permission = _record_gate(calls, "Item.category")

    _fire_flat(Item, "category__name", fired={})
    # The parent branch gate fired; the walk then stopped at the unresolved target.
    assert calls == ["Item.category"]


def test_flat_relation_path_gates_is_a_noop_for_a_non_traversal_leaf() -> None:
    """A single-segment source path (no relation hop) fires nothing here."""
    calls: list[str] = []

    class Item(ActiveInputPermissionMixin):
        _permission = _FILTER_PERMISSION
        related_filters: dict[str, object] = {}
        check_name_permission = _record_gate(calls, "Item.name")

    _fire_flat(Item, "name", fired={})
    # The owner's own field gate is fired by the caller's normal leaf loop, not
    # by the relation-chain walk.
    assert calls == []


def test_flat_relation_gate_skips_non_string_branch_names() -> None:
    """A non-string branch name matches no hop and fires no gate."""
    calls: list[str] = []

    class _NonStringSet(ActiveInputPermissionMixin):
        _permission = _FILTER_PERMISSION
        related_filters = {"category": _Rel(123, object(), target_attr="filterset")}
        check_category_permission = _record_gate(calls, "_NonStringSet.category")

    _fire_flat(_NonStringSet, "category__name", fired={})

    assert calls == []


def test_an_undeclared_related_permission_mapping_reads_as_no_branch() -> None:
    """Absent ``related_filters`` declares no branch, read statically.

    The declaration is read statically, so a metaclass ``__getattribute__`` that
    would raise on it is never run: the class declares nothing and reads as none.
    A malformed declaration raises
    (``test_related_permission_declarations_fail_closed_for_malformed_metadata``).
    """

    class _HostileMeta(type):
        @override
        def __getattribute__(cls, name: str) -> object:
            if name == "related_filters":
                raise RuntimeError("related descriptor exploded")
            return object_result(super().__getattribute__, name)

    class _UnreadableSet(ActiveInputPermissionMixin, metaclass=_HostileMeta):
        _permission = _FILTER_PERMISSION

    assert walk_declared_relation_path(_UnreadableSet, "category__name") == (
        (),
        ("category", "name"),
    )


@pytest.mark.parametrize(
    "related_filters",
    [None, []],
    ids=["none", "list"],
)
def test_related_permission_declarations_fail_closed_for_malformed_metadata(
    related_filters: object,
) -> None:
    """Only a mapping declares related branches: a declared non-mapping raises ``TypeError``."""
    malformed = type(
        "_MalformedSet",
        (ActiveInputPermissionMixin,),
        {"_permission": _FILTER_PERMISSION, "related_filters": related_filters},
    )

    with pytest.raises(TypeError) as excinfo:
        walk_declared_relation_path(malformed, "category__name")

    assert excinfo.type is TypeError
    assert str(excinfo.value) == (
        f"expected the type the source guarantees, got {type(related_filters).__name__}"
    )


# ---------------------------------------------------------------------------
# _run_permission_checks -- core dispatch + per-class dedup
# ---------------------------------------------------------------------------


def test_run_permission_checks_double_dispatch_and_dedup() -> None:
    """Parent per-branch gate + child gate both fire once; child recurses via its own class."""
    calls: list[str] = []

    class _Child(ActiveInputPermissionMixin):
        @override
        @classmethod
        def _run_permission_checks(
            cls,
            input_value: object,
            request: object,
            *,
            _fired: dict[type[object], set[str]] | None = None,
            _bare: ActiveInputPermissionMixin | None = None,
            _depth: int = 0,
        ) -> None:
            (_fired if _fired is not None else {}).setdefault(cls, set())
            calls.append(f"child._run@{_depth}")

    related_obj = type("Rel", (), {"orderset": _Child})()

    class _Parent(ActiveInputPermissionMixin):
        _permission = _ORDER_PERMISSION

        @override
        @classmethod
        def _permission_walk_gates(cls, fields: object) -> tuple[tuple[type[object], str], ...]:
            return ()

        @override
        @classmethod
        def _active_permission_targets(
            cls,
            fields: object,
        ) -> tuple[list[str], list[tuple[str, object, tuple[object, ...]]]]:
            # The fused single-pass contract ``_run_permission_checks``
            # consumes: one call yields BOTH the per-field gate
            # paths (repeated ``name`` -> must dedup) and the related branches.
            return ["name", "name"], [("child", related_obj, ({"x": 1},))]

        def check_name_permission(self, _request: object) -> None:
            calls.append("parent.name")

        def check_child_permission(self, _request: object) -> None:
            calls.append("parent.child")

    fired: dict[type, set[str]] = {}
    bare = object.__new__(_Parent)
    _Parent._run_permission_checks(
        {"name": "v", "child": {"x": 1}},
        HttpRequest(),
        _fired=fired,
        _bare=bare,
    )
    # ``name`` gate fires ONCE despite the repeated path; the parent's per-branch
    # ``child`` gate fires once AND the child class recurses once. The shared core
    # threads the depth budget, so the child re-enters at ``_depth=1``.
    assert calls.count("parent.name") == 1
    assert calls.count("parent.child") == 1
    assert calls.count("child._run@1") == 1


def test_a_set_with_no_related_collection_has_no_branch_to_gate() -> None:
    class _NoRel(ActiveInputPermissionMixin):
        _permission = _ORDER_PERMISSION

    fields = iter_active_fields(_NoRel, {"a": 1}, _ORDER_PERMISSION.traversal)
    assert _NoRel._active_permission_targets(fields or ())[1] == []


def test_run_permission_checks_caps_related_recursion() -> None:
    """A self-referential related branch is capped with a typed error (report Defect 5).

    The shared core threads a depth budget and refuses to recurse past the set's
    cap (``_MAX_LOGIC_DEPTH`` when defined, ``DEFAULT_SET_INPUT_TRAVERSAL_DEPTH``
    otherwise), converting an otherwise input-deep ``RecursionError`` into a
    catchable ``ConfigurationError`` at the source.
    """

    class _SelfRef(ActiveInputPermissionMixin):
        _permission = _probe_permission("child_set", "related")
        _MAX_LOGIC_DEPTH = 2

        @override
        @classmethod
        def _permission_walk_gates(cls, fields: object) -> tuple[tuple[type[object], str], ...]:
            return ()

        @override
        @classmethod
        def _active_permission_targets(
            cls,
            fields: object,
        ) -> tuple[list[str], list[tuple[str, object, tuple[object, ...]]]]:
            # Always yields a related branch pointing back at THIS class -- the
            # runtime shape of ``CardFilter.dependencies`` -> ``CardFilter``.
            return [], [("child", rel, ({"x": 1},))]

    rel = type("Rel", (), {"child_set": _SelfRef})()

    with pytest.raises(ConfigurationError, match="nesting exceeded"):
        _SelfRef._run_permission_checks({"child": {"x": 1}}, HttpRequest())


def test_active_permission_targets_excludes_logic_and_related_keys_from_the_leaf_half() -> None:
    """The LEAF half of the single classification pass drops logic and related keys.

    The gate dispatch consumes exactly this half.
    """

    class _Set(ActiveInputPermissionMixin):
        related_orders = {"shelf": object()}
        _permission = ActiveInputPermissionAttrs(
            family_label="Set",
            target_attr="orderset",
            traversal=SetInputTraversal(
                field_specs={},
                related_attr="related_orders",
                logic_keys=frozenset({"and_"}),
            ),
        )

    fields = iter_active_fields(
        _Set,
        {"title": "asc", "shelf": {"code": "x"}, "and_": [{"title": "x"}]},
        _Set._permission.traversal,
    )
    paths, branches = _Set._active_permission_targets(fields or ())
    # ``shelf`` (related, recognized off ``_Set.related_orders``) and ``and_``
    # (logic) excluded; ``title`` falls back to the python-attr token since
    # ``field_specs`` has no entry.
    assert paths == ["title"]
    assert [name for name, _target, _value in branches] == ["shelf"]


# ---------------------------------------------------------------------------
# resolve_auth_aliases (the authorization-phase auth-alias identification)
# ---------------------------------------------------------------------------


def test_run_permission_checks_falls_back_to_default_traversal_depth() -> None:
    """When child set defines no _MAX_LOGIC_DEPTH, traversal uses DEFAULT_SET_INPUT_TRAVERSAL_DEPTH."""

    class _ChildWithoutDepthCap(ActiveInputPermissionMixin):
        @override
        @classmethod
        def _run_permission_checks(
            cls,
            input_value: object,
            request: object,
            *,
            _fired: dict[type[object], set[str]] | None = None,
            _bare: ActiveInputPermissionMixin | None = None,
            _depth: int = 0,
        ) -> NoReturn:
            raise AssertionError("depth gate should fire before recursion")

    related = type("Related", (), {"child_set": _ChildWithoutDepthCap})()

    class _Parent(ActiveInputPermissionMixin):
        _permission = _probe_permission("child_set", "related")

        @override
        @classmethod
        def _permission_walk_gates(cls, fields: object) -> tuple[tuple[type[object], str], ...]:
            return ()

        @override
        @classmethod
        def _active_permission_targets(
            cls,
            fields: object,
        ) -> tuple[list[str], list[tuple[str, object, tuple[object, ...]]]]:
            return [], [("child", related, ({"child": {}},))]

    # At depth=8, next_depth=9 > DEFAULT_SET_INPUT_TRAVERSAL_DEPTH (8), raising error
    with pytest.raises(
        ConfigurationError,
        match="nesting exceeded the maximum traversal depth \\(8\\)",
    ):
        _Parent._run_permission_checks(
            {"child": {}},
            HttpRequest(),
            _fired={},
            _bare=object.__new__(_Parent),
            _depth=8,
        )


@pytest.mark.django_db
def test_resolve_auth_aliases_returns_the_default_alias_by_default() -> None:
    """With no divergent router, every auth model reads ``default``."""
    assert resolve_auth_aliases() == frozenset({"default"})


@pytest.mark.django_db
def test_resolve_auth_aliases_tracks_a_divergent_router_read_answer(
    settings: pytest_django.Settings,
) -> None:
    """The auth alias follows the router's read answer for the auth models."""
    auth_app_label = get_user_model()._meta.app_label

    class _AuthToShardRouter:
        def db_for_read(self, model: type[Model], **_hints: object) -> str | None:
            # Route the auth app (and its perm/contenttype/session companions)
            # to a non-default alias; everything else keeps the default.
            if model._meta.app_label in {
                auth_app_label,
                "auth",
                "contenttypes",
                "sessions",
            }:
                return "shard_b"
            return None

        def db_for_write(self, _model: type[Model], **_hints: object) -> None:
            return None

    settings.DATABASE_ROUTERS = [_AuthToShardRouter()]
    assert resolve_auth_aliases() == frozenset({"shard_b"})


@pytest.mark.django_db
def test_resolve_auth_aliases_includes_the_session_store_alias_while_sessions_is_installed(
    settings: pytest_django.Settings,
) -> None:
    """A router keeping ``sessions.Session`` on its own alias adds it to the auth set.

    Resolving the lazy request user loads a database-backed session, so the
    session store's read alias joins the auth aliases. With
    ``django.contrib.sessions`` uninstalled the model is skipped and only the
    other auth models' alias remains.
    """

    class _SessionStoreRouter:
        def db_for_read(self, model: type[Model], **_hints: object) -> str | None:
            return "session_store" if model._meta.label == "sessions.Session" else None

        def db_for_write(self, _model: type[Model], **_hints: object) -> None:
            return None

    settings.DATABASE_ROUTERS = [_SessionStoreRouter()]
    assert resolve_auth_aliases() == frozenset({"default", "session_store"})
    with modify_settings(INSTALLED_APPS={"remove": ["django.contrib.sessions"]}):
        assert resolve_auth_aliases() == frozenset({"default"})


def test_channels_request_in_object_context_is_adapted_to_channels_request_adapter() -> None:
    """Channels request stored at context.request resolves to a ChannelsRequestAdapter."""

    class _FakeConsumer:
        def __init__(self, scope: object) -> None:
            self.scope = scope

    class _FakeChannelsRequest:
        def __init__(self, scope: object) -> None:
            self.consumer = _FakeConsumer(scope)
            self.body = b"{}"

    scope = {"user": "ada", "session": {"key": "456"}}
    raw_req = _FakeChannelsRequest(scope)
    ctx = type("Context", (), {"request": raw_req})()
    info = type("Info", (), {"context": ctx})()

    resolved = request_from_info(info, family_label="FilterSet")
    assert isinstance(resolved, ChannelsRequestAdapter)
    assert resolved.user == "ada"
    assert resolved.session == {"key": "456"}
    assert resolved.scope is scope
    assert resolved.body == b"{}"


def test_bare_channels_consumer_in_object_context_is_adapted() -> None:
    """A bare Channels WebSocket consumer context resolves to a ChannelsRequestAdapter."""

    class _FakeWSConsumer:
        def __init__(self, scope: object) -> None:
            self.scope = scope
            self.channel_name = "specific..inmemory!ws"

    scope = {"user": "grace", "session": None}
    consumer = _FakeWSConsumer(scope)
    info = type("Info", (), {"context": consumer})()

    resolved = request_from_info(info, family_label="OrderSet")
    assert isinstance(resolved, ChannelsRequestAdapter)
    assert resolved.user == "grace"
    assert resolved.session is None
    assert resolved.scope is scope
    assert resolved.channel_name == "specific..inmemory!ws"


def test_run_permission_checks_safely_handles_missing_target_attr() -> None:
    """If a related object lacks target_attr, child recursion is safely skipped without AttributeError."""

    class _DuckRelatedObj:
        # Does not define 'filterset' or 'target_attr'
        pass

    class _SampleFilter(ActiveInputPermissionMixin):
        _permission = _FILTER_PERMISSION

        @override
        @classmethod
        def _permission_walk_gates(cls, fields: object) -> tuple[tuple[type[object], str], ...]:
            return ()

        @override
        @classmethod
        def _active_permission_targets(
            cls,
            fields: object,
        ) -> tuple[list[str], list[tuple[str, object, tuple[object, ...]]]]:
            return [], [("duck", _DuckRelatedObj(), ({"sub": 1},))]

        def check_duck_permission(self, _request: object) -> None:
            """The per-branch gate; its fire is recorded in ``fired``."""

    fired: dict[type[object], set[str]] = {}
    _SampleFilter._run_permission_checks(
        {"duck": {"sub": 1}},
        object(),
        _fired=fired,
        _bare=object.__new__(_SampleFilter),
    )
    assert fired.get(_SampleFilter) == {"check_duck_permission"}


class _DuckChildSet:
    """A class answering ``_run_permission_checks`` without the shared permission facade."""

    ran: bool = False

    @classmethod
    def _run_permission_checks(cls, *_args: object, **_kwargs: object) -> None:
        cls.ran = True


class _FacadeSet(ActiveInputPermissionMixin):
    """A set class carrying the facade, whose INSTANCE is not a set class."""


@pytest.mark.parametrize(
    "target",
    [
        _DuckChildSet,
        type("_Plain", (), {}),
        _FacadeSet(),
        "ChildFilter",
    ],
    ids=[
        "duck-class",
        "plain-class",
        "facade-instance",
        "unresolved-name",
    ],
)
def test_a_related_target_that_is_not_a_permission_set_is_refused_before_the_branch_gate(
    target: object,
) -> None:
    """A related target other than ``None`` or a facade set class raises; the branch gate never fires.

    The leaf gates of the level have already run; the refusal comes before the
    child dispatch and before the parent's per-branch gate, so nothing reads the
    branch as checked.
    """
    calls: list[str] = []
    related_obj = type("Rel", (), {"filterset": target})()

    class _Parent(ActiveInputPermissionMixin):
        _permission = _FILTER_PERMISSION

        @override
        @classmethod
        def _permission_walk_gates(cls, fields: object) -> tuple[tuple[type[object], str], ...]:
            return ()

        @override
        @classmethod
        def _active_permission_targets(
            cls,
            fields: object,
        ) -> tuple[list[str], list[tuple[str, object, tuple[object, ...]]]]:
            return ["name"], [("child", related_obj, ({"x": 1},))]

        def check_name_permission(self, _request: object) -> bool:
            calls.append("parent.name")
            return True

        def check_child_permission(self, _request: object) -> bool:
            calls.append("parent.child")
            return True

    _DuckChildSet.ran = False
    fired: dict[type[object], set[str]] = {}
    with pytest.raises(TypeError, match="expected the type the source guarantees"):
        _Parent._run_permission_checks(
            {"name": "v", "child": {"x": 1}},
            HttpRequest(),
            _fired=fired,
            _bare=object.__new__(_Parent),
        )
    assert calls == ["parent.name"]
    assert fired[_Parent] == {"check_name_permission"}
    assert not _DuckChildSet.ran


def test_set_bound_definition_refuses_an_owner_slot_that_is_not_a_definition() -> None:
    """The class's own ``_owner_definition`` is a definition or ``None``; anything else raises."""

    class _BoundToJunk(ActiveInputPermissionMixin):
        _owner_definition = object()

    class _Unbound(ActiveInputPermissionMixin):
        _owner_definition = None

    with pytest.raises(TypeError, match="expected an instance of DjangoTypeDefinition"):
        set_bound_definition(_BoundToJunk)
    assert set_bound_definition(_Unbound) is None


def test_channels_request_adapter_idempotent_wrapping() -> None:
    """Wrapping an existing ChannelsRequestAdapter returns the adapter directly.

    A lazy proxy of one in the ``request`` slot is returned as it is, never re-wrapped.
    """
    scope = {"user": "ada", "type": "websocket"}
    adapter = ChannelsRequestAdapter(HttpRequest(), scope)
    lazy_adapter = SimpleLazyObject(lambda: adapter)

    assert _request_from_context({"request": lazy_adapter}) is lazy_adapter
    assert _request_from_context(type("Ctx", (), {"request": lazy_adapter})()) is lazy_adapter
    assert _request_from_context(adapter) is adapter
    assert _request_from_context({"request": adapter}) is adapter
    assert _request_from_context(type("Ctx", (), {"request": adapter})()) is adapter


def test_permissions_all_exports_are_complete() -> None:
    """Every symbol in permissions.__all__ exists and resolve_auth_aliases is exported."""
    assert "resolve_auth_aliases" in perm.__all__
    assert [symbol for symbol in perm.__all__ if not hasattr(perm, symbol)] == []
