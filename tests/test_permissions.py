"""Package-only cascade-permission pins that no live GraphQL request can express.

Live HTTP coverage of hidden-target exclusion, the two-deep
``Entry -> Item -> Category`` walk (including mixed-edge hops), and
zero-added-round-trip subquery composition lives in
``examples/fakeshop/test_query/test_products_api.py``
(``test_cascade_anonymous_sees_no_entries_under_private_categories``,
``test_cascade_view_item_user_respects_category_visibility``,
``test_cascade_view_entry_user_nested_selection_drops_hidden_targets``,
``test_cascade_query_count_fixed``) and
``examples/fakeshop/test_query/test_products_visibility_api.py``
(the cascading target hook's effect on the optimizer's relation plan).
Filter/order gate composition on the wire is
``test_cascade_composes_with_filter_and_order_live``.

This file keeps apply-time ``ConfigurationError`` (cycles, GFK preflight,
``fields=`` validation, hook-return / root-seal / alias defects) that a
shipped schema never declares; edge classification over real relation
shapes; ``fields=`` scoping (shipped hooks pass ``fields=None`` or a fixed
subset); SQL-shape of sealed cascade internals a live capture cannot uniquely
show; thread / task ``ContextVar`` isolation; the async ``aapply`` off-loop
contract; identity-hook target composition over products types
(the four root products types declare custom ``get_queryset`` hooks;
``ItemHoldType`` is identity but no cascading edge targets it); mixed-actor
cascade-then-gate composition (anonymous-narrowed queryset + staff
``apply_sync``) that one HTTP request cannot split.
``strictness="raise"`` cascade silence is live
(``test_list_field_api.py::test_cascaded_item_list_stays_silent_under_strictness_raise``).
The MTI parent-link row cascade, the nullable-edge ``IS NULL`` disjunct and a
cascade over a proxy whose filtering default manager hides nothing there are live in
``examples/fakeshop/test_query/test_library_inheritance_api.py``.

Fixture mechanics
=================
Relation shapes run over real fakeshop models under test-local types
(``registry.clear()`` around every test): the ``Venue`` <-> ``RepairTicket``
key cycle, ``CirculationDesk`` (every relation kind on one model),
``TaggedItem`` (GFK), ``PatronProfile.favorite_genre`` (``to_field``),
``ScalarSpecimen.parent`` (self key) and ``Shelf.branch`` (concrete target of
the ``ProxyBranch`` proxy). The synthetic models are each declared
``managed = False`` under the installed ``products`` app label (so Django
wires reverse relations into ``_meta.get_fields()``) and, where a test reads
rows, given a real table via ``connection.schema_editor()``. The three-model
ring, the cyclic diamond and the two-parent MTI child are shapes no fakeshop
app carries (a cycle in an acceptance app would change every cascade its
types compose). The acyclic diamond and the ``_Ct*`` hook-return battery
(a target, an MTI child of it, a non-null key into it and an unrelated table)
are shapes fakeshop does carry (``Entry`` reaching ``Category`` through
``Item`` and ``Property``; ``Venue`` / ``LendingDesk`` /
``RepairTicket.venue``). Tests that only
inspect the COMPOSED query assert on ``str(qs.query)`` / ``qs.db`` directly.
The two multi-DB pins are ``FAKESHOP_SHARDED``-gated (the ``shard_b`` alias only
exists under that env var) and the lock-wait pin is marked ``pg``, so none of the
three runs under a bare ``uv run pytest``.

The mutation update/delete lookup-scoping pin (spec-036 Decision 10) is NOT homed here; a
hidden row must read as not-found with no existence leak, and that is pinned at
``test_products_api.py::test_update_item_anonymous_on_hidden_private_row_is_not_found_before_any_auth_signal``.
"""

import asyncio
import contextlib
import datetime
import os
import re
import threading
import uuid
from collections.abc import Callable, Generator, Iterable, Iterator
from types import SimpleNamespace
from typing import NoReturn, TypeAlias
from unittest import mock

import pytest
import pytest_django
import strawberry
from apps.library.models import (
    Book,
    Branch,
    CirculationDesk,
    Edition,
    Genre,
    Patron,
    PatronProfile,
    ProxyBranch,
    Publisher,
    RepairTicket,
    Shelf,
    TaggedItem,
    Venue,
)
from apps.products import services
from apps.products.models import Category, Entry, Item, Property
from apps.scalars.models import ScalarSpecimen
from asgiref.sync import sync_to_async
from django.contrib.auth.models import User
from django.contrib.contenttypes.models import ContentType
from django.db import models, transaction
from django.db.models import Manager
from django.http import HttpRequest
from django.utils.functional import SimpleLazyObject, lazy
from django.utils.translation import gettext_lazy
from graphql import GraphQLError
from strategy_schemas import make_django_type
from typing_extensions import Self, override

from django_strawberry_framework import (
    DjangoType,
    finalize_django_types,
)
from django_strawberry_framework.exceptions import ConfigurationError
from django_strawberry_framework.filters import FilterSet
from django_strawberry_framework.orders import Ordering, OrderSet
from django_strawberry_framework.permissions import (
    SyncMisuseError,
    _cascade_state,
    _edge_error_renderer,
    _edge_plan,
    _root_error_renderer,
    _validate_fields,
    aapply_cascade_permissions,
    apply_cascade_permissions,
)
from django_strawberry_framework.registry import registry
from django_strawberry_framework.utils import introspection
from django_strawberry_framework.utils._narrowing import (
    call_method,
    is_tuple,
    read_attr,
    require_instance,
)
from django_strawberry_framework.utils._queryset_private import (
    queryset_db,
)
from django_strawberry_framework.utils.relations import is_single_column_foreign_key
from django_strawberry_framework.utils.typing import object_result
from tests._idioms import (
    async_identity_hook,
    hidden_while_waited_on,
    is_object_dict,
    model_tables,
    saved_pk,
)
from tests._relation_fixtures import RpGenericTag
from tests.optimizer import _link_models

#: A ``get_queryset`` hook as ``_make_type`` installs it (``classmethod``-wrapped).
_Hook: TypeAlias = Callable[[type[DjangoType], models.QuerySet[models.Model], object], object]

# ``info`` is threaded into each target hook but never read by the synthetic
# hooks below (they narrow unconditionally), so a placeholder namespace suffices.
_INFO = SimpleNamespace(context=SimpleNamespace(user=None))


pytestmark = pytest.mark.usefixtures("isolate_global_registry")


@pytest.fixture(autouse=True)
def _assert_contextvar_clean() -> Iterator[None]:
    """Assert the traversal-state var reset to ``None`` after every test.

    A test that leaves ``_cascade_state`` set would leak stale traversal state
    into the next test sharing the context - the same request-isolation property
    the token-based ``finally`` resets guarantee in production. Pinning it here
    makes a leak a hard failure rather than a spooky-action-at-a-distance flake.
    """
    yield
    assert _cascade_state.get() is None


def _make_type(
    name: str,
    model: type[models.Model],
    *,
    get_queryset: _Hook | None = None,
    fields: tuple[str, ...] = ("id",),
    primary: bool = True,
) -> type[DjangoType]:
    """Declare a ``DjangoType`` over ``model``, optionally with a cascading hook.

    ``get_queryset`` (when given) becomes the type's hook so
    ``has_custom_get_queryset()`` reports ``True``; omitting it leaves the identity
    default (an identity-hook target still composes a subquery over every
    target row - registration, not hook customization, is what puts a target
    inside the visibility contract). The default ``fields=("id",)``
    keeps the *selected* surface scalar-only so finalization never has to resolve a
    relation field to a (possibly-unregistered) target type - the cascade walks the
    model's ``_meta.get_fields()`` edges regardless of what the type exposes (the
    "Meta.fields-excluded FK edges still cascade" edge case). The declaration
    core is the shared ``examples/fakeshop/strategy_schemas.py::make_django_type``.
    """
    return make_django_type(
        name,
        model,
        fields,
        node=False,
        meta_extra={"primary": primary},
        namespace_extra=(
            {"get_queryset": classmethod(get_queryset)} if get_queryset is not None else None
        ),
    )


def _cascade_only(
    cls: type[DjangoType],
    qs: models.QuerySet[models.Model],
    info: object,
) -> models.QuerySet[models.Model]:
    """Cascade and nothing else - the pure re-entrant hook shape.

    Shared by the ring and the two diamond fixtures.
    """
    return apply_cascade_permissions(cls, qs, info)


# =============================================================================
# Cascade foundation (per spec-034 Decision 5 / 9 / 10): recursive
# graphs fail closed with a path-rich error; traversal state is immutable and
# every installed frame is token-reset.
# =============================================================================


def _cascading_hook(**hidden: object) -> _Hook:
    """Build the recurring cascade-and-hide hook narrowing out the rows matching ``hidden``."""
    return lambda cls, qs, info: apply_cascade_permissions(
        cls,
        qs.exclude(**hidden),
        info,
    )


def test_mutual_cycle_fails_closed_with_path() -> None:
    """A<->B mutual cascade raises the path-rich cycle error; state resets.

    ``apps/library/models.py::Venue.lead_ticket`` and
    ``apps/library/models.py::RepairTicket.venue`` close a foreign-key cycle.
    The shipped ``RepairTicketType`` does not cascade back, so the cycle is only
    re-entered by the test-local pair below where both hooks cascade.
    Returning the re-entered queryset un-narrowed would skip the re-entered
    type's OUTGOING visibility edges: the ``RepairTicket`` subquery's ``venue``-edge constraint
    would bind ``Venue`` rows WITHOUT the
    venue's own ``lead_ticket``-edge cascade, so a ticket whose venue is led by a
    hidden ticket would stay visible through the nested walk - a leak shape. The
    contract fails closed instead: re-entry into an active type raises
    ``ConfigurationError`` carrying the full edge path, before any SQL runs, and
    every token reset fires so the traversal state is clean after the raise.
    """
    venue_type = _make_type("CycleAType", Venue, get_queryset=_cascading_hook(name="hidden_a"))
    _make_type("CycleBType", RepairTicket, get_queryset=_cascading_hook(code="hidden_b"))
    finalize_django_types()

    with pytest.raises(ConfigurationError) as excinfo:
        apply_cascade_permissions(venue_type, Venue.objects.all(), _INFO)
    message = str(excinfo.value)
    # Path-rich: the full edge chain back to the re-entered type.
    assert "CycleAType.lead_ticket -> CycleBType.venue -> CycleAType" in message
    assert "fields=" in message  # the documented recourse
    # Deterministic: the same walk raises identically on a second root call.
    with pytest.raises(ConfigurationError, match=r"CycleAType\.lead_ticket -> CycleBType\.venue"):
        apply_cascade_permissions(venue_type, Venue.objects.all(), _INFO)
    # Every token reset fired despite the raise.
    assert _cascade_state.get() is None


def test_hook_exception_propagates_and_resets_state() -> None:
    """A target-hook exception propagates unchanged; every state token resets.

    The hook is reached during the root's walk (inside the ``lead_ticket`` edge
    frame), so the raise unwinds through the edge token AND the root token - both
    ``finally`` resets must fire, leaving ``_cascade_state`` at ``None``.
    """
    raiser_venue = _make_type("RaiserAType", Venue)

    def _boom(
        _cls: type[DjangoType],
        _qs: models.QuerySet[models.Model],
        _info: object,
    ) -> NoReturn:
        raise RuntimeError("boom")

    _make_type("RaiserBType", RepairTicket, get_queryset=_boom)
    finalize_django_types()

    with pytest.raises(RuntimeError, match="boom"):
        apply_cascade_permissions(raiser_venue, Venue.objects.all(), _INFO)
    # The token resets cleared the traversal state despite the exception.
    assert _cascade_state.get() is None


def test_longer_cycle_renders_full_path() -> None:
    """A three-type A->B->C->A cycle raises with every hop in the path.

    Fakeshop's one multi-model foreign-key cycle is the ``Venue`` / ``RepairTicket`` pair, and adding
    a three-model ring to an acceptance app would change the cascade every one of its types
    composes; this synthetic ring alone pins that
    ``django_strawberry_framework/permissions.py::_cycle_error`` renders a path frame for every hop
    ``django_strawberry_framework/permissions.py::_walk`` pushed, not just the first two.
    """

    class RingA(models.Model):
        b: "models.ForeignKey[RingB | None, RingB | None]" = models.ForeignKey(
            "RingB",
            null=True,
            on_delete=models.CASCADE,
            related_name="+",
        )

        class Meta:
            app_label = "products"
            managed = False

    class RingB(models.Model):
        c: "models.ForeignKey[RingC | None, RingC | None]" = models.ForeignKey(
            "RingC",
            null=True,
            on_delete=models.CASCADE,
            related_name="+",
        )

        class Meta:
            app_label = "products"
            managed = False

    class RingC(models.Model):
        a: "models.ForeignKey[RingA | None, RingA | None]" = models.ForeignKey(
            RingA,
            null=True,
            on_delete=models.CASCADE,
            related_name="+",
        )

        class Meta:
            app_label = "products"
            managed = False

    ring_a = _make_type("RingAType", RingA, get_queryset=_cascade_only)
    _make_type("RingBType", RingB, get_queryset=_cascade_only)
    _make_type("RingCType", RingC, get_queryset=_cascade_only)
    finalize_django_types()

    # Pure composition - the cycle is detected before any SQL executes, so no
    # tables are needed.
    with pytest.raises(ConfigurationError) as excinfo:
        apply_cascade_permissions(ring_a, RingA.objects.all(), _INFO)
    assert "RingAType.b -> RingBType.c -> RingCType.a -> RingAType" in str(excinfo.value)
    assert _cascade_state.get() is None


def test_cyclic_diamond_fails_closed() -> None:
    """A diamond whose sink cascades back to the source raises on either branch.

    No converging graph in fakeshop (``Entry`` reaching ``Category`` through ``Item`` and
    ``Property`` is one) closes back into its source, and a cyclic one would make every cascading
    type on it raise; this synthetic graph alone pins that
    ``django_strawberry_framework/permissions.py::apply_cascade_permissions`` raises on the first
    branch that re-enters the source rather than after walking both.
    """

    class DmSource(models.Model):
        left: "models.ForeignKey[DmLeft | None, DmLeft | None]" = models.ForeignKey(
            "DmLeft",
            null=True,
            on_delete=models.CASCADE,
            related_name="+",
        )
        right: "models.ForeignKey[DmRight | None, DmRight | None]" = models.ForeignKey(
            "DmRight",
            null=True,
            on_delete=models.CASCADE,
            related_name="+",
        )

        class Meta:
            app_label = "products"
            managed = False

    class DmLeft(models.Model):
        sink: "models.ForeignKey[DmSink | None, DmSink | None]" = models.ForeignKey(
            "DmSink",
            null=True,
            on_delete=models.CASCADE,
            related_name="+",
        )

        class Meta:
            app_label = "products"
            managed = False

    class DmRight(models.Model):
        sink: "models.ForeignKey[DmSink | None, DmSink | None]" = models.ForeignKey(
            "DmSink",
            null=True,
            on_delete=models.CASCADE,
            related_name="+",
        )

        class Meta:
            app_label = "products"
            managed = False

    class DmSink(models.Model):
        source: "models.ForeignKey[DmSource | None, DmSource | None]" = models.ForeignKey(
            DmSource,
            null=True,
            on_delete=models.CASCADE,
            related_name="+",
        )

        class Meta:
            app_label = "products"
            managed = False

    source_type = _make_type("DmSourceType", DmSource, get_queryset=_cascade_only)
    _make_type("DmLeftType", DmLeft, get_queryset=_cascade_only)
    _make_type("DmRightType", DmRight, get_queryset=_cascade_only)
    _make_type("DmSinkType", DmSink, get_queryset=_cascade_only)
    finalize_django_types()

    with pytest.raises(ConfigurationError) as excinfo:
        apply_cascade_permissions(source_type, DmSource.objects.all(), _INFO)
    # The first branch reaches the sink and cycles back to the source.
    assert "DmSourceType.left -> DmLeftType.sink -> DmSinkType.source -> DmSourceType" in str(
        excinfo.value,
    )
    assert _cascade_state.get() is None


@pytest.mark.django_db(transaction=True)
def test_acyclic_diamond_composes_sink_through_both_branches() -> None:
    """An acyclic diamond composes: the sink's visibility applies via BOTH branches.

    Re-reaching the sink type through the second branch is NOT a cycle - the active tuple pops on
    frame exit (token reset), so only genuine in-flight re-entry raises. The sink's hook narrows
    both subquery chains. The active-tuple pop in
    ``django_strawberry_framework/permissions.py::apply_cascade_permissions`` is what tells a second
    arrival at a finished type apart from re-entry into an active one.
    """

    class AdSource(models.Model):
        name: "models.TextField[str, str]" = models.TextField()
        left: "models.ForeignKey[AdLeft | None, AdLeft | None]" = models.ForeignKey(
            "AdLeft",
            null=True,
            on_delete=models.CASCADE,
            related_name="+",
        )
        right: "models.ForeignKey[AdRight | None, AdRight | None]" = models.ForeignKey(
            "AdRight",
            null=True,
            on_delete=models.CASCADE,
            related_name="+",
        )

        class Meta:
            app_label = "products"
            managed = False

    class AdLeft(models.Model):
        sink: "models.ForeignKey[AdSink | None, AdSink | None]" = models.ForeignKey(
            "AdSink",
            null=True,
            on_delete=models.CASCADE,
            related_name="+",
        )

        class Meta:
            app_label = "products"
            managed = False

    class AdRight(models.Model):
        sink: "models.ForeignKey[AdSink | None, AdSink | None]" = models.ForeignKey(
            "AdSink",
            null=True,
            on_delete=models.CASCADE,
            related_name="+",
        )

        class Meta:
            app_label = "products"
            managed = False

    class AdSink(models.Model):
        name: "models.TextField[str, str]" = models.TextField()

        class Meta:
            app_label = "products"
            managed = False

    with model_tables(AdSink, AdLeft, AdRight, AdSource):
        source_type = _make_type("AdSourceType", AdSource, get_queryset=_cascade_only)
        _make_type("AdLeftType", AdLeft, get_queryset=_cascade_only)
        _make_type("AdRightType", AdRight, get_queryset=_cascade_only)
        _make_type(
            "AdSinkType",
            AdSink,
            get_queryset=lambda _cls, qs, _info: qs.exclude(name="hidden_sink"),
        )
        finalize_django_types()

        visible_sink = AdSink.objects.create(name="ok_sink")
        hidden_sink = AdSink.objects.create(name="hidden_sink")
        left_ok = AdLeft.objects.create(sink=visible_sink)
        right_ok = AdRight.objects.create(sink=visible_sink)
        right_bad = AdRight.objects.create(sink=hidden_sink)
        keeps = AdSource.objects.create(name="keeps", left=left_ok, right=right_ok)
        # Hidden sink two edges away through the RIGHT branch -> drops.
        AdSource.objects.create(name="drops_right", left=left_ok, right=right_bad)

        result = apply_cascade_permissions(source_type, AdSource.objects.all(), _INFO)
        assert sorted(result.values_list("name", flat=True)) == ["keeps"]
        assert keeps in result
        assert _cascade_state.get() is None


def test_single_column_scope_skips_m2m_reverse_and_generic() -> None:
    """Reverse / M2M / ``GenericRelation`` edges stay skipped; GFK is UNSUPPORTED.

    ``apps/library/models.py::CirculationDesk`` carries every relation kind: a
    forward FK (``branch``), a forward O2O (``shelf``), an M2M (``genres``), a
    ``GenericForeignKey`` (``content_object`` over ``content_type`` /
    ``object_id``), a ``GenericRelation`` (``tags``), a reverse FK
    (``children``) and a reverse O2O (``profile``). The cascadable set is
    exactly the single-column concrete forward relations (``branch`` /
    ``shelf`` / the GFK's backing ``content_type``), the reverse / M2M /
    ``GenericRelation`` edges are outside parent-row cascade semantics
    (skippable), and the virtual ``GenericForeignKey`` itself is classified
    UNSUPPORTED - it can neither be composed as a one-column subquery nor safely
    skipped, so the walk preflights it closed (pinned by the ``test_gfk_*``
    tests below). The shipped ``CirculationDeskType`` scopes its cascade with
    ``fields=``, so no request reaches this classification of the full set.
    """
    # The GFK's *backing* FK is itself an ordinary single-column forward FK and
    # legitimately cascadable; the virtual ``content_object`` is UNSUPPORTED.
    plan = _edge_plan(CirculationDesk)
    assert frozenset(f.name for f in plan.cascadable) == {"branch", "shelf", "content_type"}
    assert plan.unsupported == ("content_object",)

    # Each edge passes / fails the predicates for the documented reason.
    by_name = {f.name: f for f in CirculationDesk._meta.get_fields()}
    assert is_single_column_foreign_key(by_name["branch"]) is True
    assert is_single_column_foreign_key(by_name["shelf"]) is True
    assert (
        is_single_column_foreign_key(by_name["content_type"]) is True
    )  # backing FK, single column
    assert getattr(by_name["genres"], "many_to_many", False) is True
    assert is_single_column_foreign_key(by_name["genres"]) is False  # M2M, join table
    assert is_single_column_foreign_key(by_name["content_object"]) is False  # GFK, virtual
    assert is_single_column_foreign_key(by_name["tags"]) is False  # GenericRelation, one-to-many
    assert is_single_column_foreign_key(by_name["children"]) is False  # reverse FK
    assert is_single_column_foreign_key(by_name["profile"]) is False  # reverse O2O


def test_a_visible_reverse_generic_relation_stays_skippable() -> None:
    """The reverse ``GenericRel`` of ``GenericRelation(related_query_name=...)`` is no forward edge.

    The generic-key model's ``_meta.get_fields()`` then carries it by that query name. It
    classifies ``"reverse_generic"``, not ``"forward_single"``, so it stays out of the
    unsupported set, and the generic-key model's one unsupported edge stays its
    ``GenericForeignKey``.
    """
    reverse = RpGenericTag._meta.get_field("holder")

    assert is_single_column_foreign_key(reverse) is False
    assert _edge_plan(RpGenericTag).unsupported == ("content_object",)


@pytest.mark.parametrize(
    "child_name",
    ["LnkPairChild", "LnkColumnChild"],
    ids=["two_column_fo", "one_column_fo"],
)
def test_forward_foreign_object_of_any_width_is_an_unsupported_edge(child_name: str) -> None:
    """A forward ``ForeignObject`` is unsupported whether it joins on two columns or one.

    Neither width is a ``ForeignKey``: the relation has no column of its own to
    project as a one-column ``__in`` subquery, so the cascade classifies it
    fail-closed rather than cascadable, and naming it in ``fields=`` raises.
    """
    model = read_attr(_link_models, child_name)
    assert isinstance(model, type)
    assert issubclass(model, models.Model)
    plan = _edge_plan(model)
    assert plan.cascadable == ()
    assert plan.unsupported == ("parent",)
    with pytest.raises(ConfigurationError) as excinfo:
        _validate_fields(model, ["parent"])
    assert "a ForeignObject that is not a ForeignKey" in str(excinfo.value)


def test_gfk_default_walk_preflights_closed() -> None:
    """A full walk (``fields=None``) over a GFK-carrying model fails before any hook.

    ``apps/library/models.py::TaggedItem`` carries a ``GenericForeignKey`` over
    its ``content_type`` key. Silently skipping the GFK would leak rows pointing
    at hidden polymorphic targets; composing it is impossible (no single
    visibility policy). The preflight raises BEFORE any target hook runs - the
    registered ``ContentType`` target's hook observes zero invocations.
    """
    hook_calls: list[type[DjangoType]] = []

    def _counting_hook(
        cls: type[DjangoType],
        qs: models.QuerySet[models.Model],
        _info: object,
    ) -> models.QuerySet[models.Model]:
        hook_calls.append(cls)
        return qs

    _make_type("GfkContentTypeCountType", ContentType, get_queryset=_counting_hook)
    host_type = _make_type("GfkHostType", TaggedItem, primary=False)
    finalize_django_types()

    with pytest.raises(ConfigurationError) as excinfo:
        apply_cascade_permissions(host_type, TaggedItem.objects.all(), _INFO)
    message = str(excinfo.value)
    assert "content_object" in message  # the offending edge is named
    assert "fields=" in message  # the recourse is named
    # Preflighted: no visibility hook ever ran.
    assert hook_calls == []


def _gfk_host_with_content_type_hook() -> type[DjangoType]:
    """Register a ContentType hook + the ``TaggedItem`` GFK host; return the host type."""
    _make_type(
        "GfkContentTypeType",
        ContentType,
        get_queryset=lambda _cls, qs, _info: qs.exclude(model="hiddenmodel"),
    )
    return _make_type("GfkHostSelType", TaggedItem, primary=False)


def test_gfk_explicit_selection_rejected() -> None:
    """``fields=["content_object"]`` raises: the virtual GFK has no single-column cascade."""
    host_type = _gfk_host_with_content_type_hook()
    finalize_django_types()

    with pytest.raises(ConfigurationError) as excinfo:
        apply_cascade_permissions(
            host_type,
            TaggedItem.objects.all(),
            _INFO,
            fields=["content_object"],
        )
    assert "content_object" in str(excinfo.value)
    assert "no single-column cascade semantics" in str(excinfo.value)


def test_gfk_backing_content_type_fk_composes() -> None:
    """``fields=["content_type"]`` composes a subquery through the backing FK."""
    host_type = _gfk_host_with_content_type_hook()
    finalize_django_types()

    result = apply_cascade_permissions(
        host_type,
        TaggedItem.objects.all(),
        _INFO,
        fields=["content_type"],
    )
    assert "IN (SELECT" in str(result.query)


def test_gfk_object_id_is_not_cascadable() -> None:
    """``object_id`` is a scalar, so ``fields=["object_id"]`` is the ordinary unknown-name error."""
    host_type = _gfk_host_with_content_type_hook()
    finalize_django_types()

    with pytest.raises(ConfigurationError, match="not cascadable"):
        apply_cascade_permissions(
            host_type,
            TaggedItem.objects.all(),
            _INFO,
            fields=["object_id"],
        )


def test_mti_multiple_parent_links_both_cascade() -> None:
    """A child of TWO concrete MTI parents composes a subquery per parent link.

    Multiple concrete inheritance is outside the single ``Venue`` chain the fakeshop library app
    models, and a second parent there would reshape its documented surface; this synthetic child
    alone pins that ``django_strawberry_framework/permissions.py::_edge_plan`` yields one
    cascadable parent link per concrete parent.
    """

    class MtiLeftBase(models.Model):
        name: "models.TextField[str, str]" = models.TextField()

        class Meta:
            app_label = "products"
            managed = False

    class MtiRightBase(models.Model):
        # Explicit pk so the two inherited auto pks cannot clash on the child.
        rid: "models.AutoField[int | str, int]" = models.AutoField(primary_key=True)
        label: "models.TextField[str, str]" = models.TextField()

        class Meta:
            app_label = "products"
            managed = False

    class MtiBoth(MtiLeftBase, MtiRightBase):
        # basedpyright: Django's ModelBase pops a concrete model's Meta (only an abstract model
        # keeps one), so MtiLeftBase and MtiRightBase have no Meta at run time for this one to
        # subclass
        class Meta:  # pyright: ignore[reportIncompatibleVariableOverride]
            app_label = "products"
            managed = False

    _make_type("MtiLeftBaseType", MtiLeftBase)
    # ``MtiRightBase`` has no ``id`` column (explicit ``rid`` pk), so the default
    # ``fields=("id",)`` selection cannot apply.
    _make_type("MtiRightBaseType", MtiRightBase, fields=("rid",))
    both_type = _make_type("MtiBothType", MtiBoth, primary=False)
    finalize_django_types()

    names = frozenset(f.name for f in _edge_plan(MtiBoth).cascadable)
    assert {"mtileftbase_ptr", "mtirightbase_ptr"} <= names

    # Both parent links compose a subquery (identity hooks included -
    # registration puts the parents inside the visibility contract).
    result = apply_cascade_permissions(both_type, MtiBoth.objects.all(), _INFO)
    assert str(result.query).count("IN (SELECT") == 2


def test_cascadable_edge_metadata_scan_is_cached() -> None:
    """``fields=`` validation and the walk share one cached relation-descriptor scan."""
    _edge_plan.cache_clear()
    try:
        entry_type = _make_type("CachedEdgeEntryType", Entry, primary=False)

        result = apply_cascade_permissions(entry_type, Entry.objects.all(), _INFO, fields=[])

        assert str(result.query) == str(Entry.objects.all().query)
        cache_info = _edge_plan.cache_info()
        assert cache_info.misses == 1
        assert cache_info.hits >= 1
    finally:
        _edge_plan.cache_clear()


@pytest.mark.skipif(
    os.environ.get("FAKESHOP_SHARDED") != "1",
    reason="multi-DB alias pin needs the FAKESHOP_SHARDED 'shard_b' alias (settings.py)",
)
@pytest.mark.django_db(databases=["default", "shard_b"])
def test_multi_db_subquery_pinned_to_caller_alias() -> None:
    """A ``.using("shard_b")`` caller pins every cascade subquery to ``"shard_b"`` (spec-034 Decision 8).

    Assert (via the ``.db`` of the queryset the target hook receives) that the
    cascade subquery binds to the caller's EXPLICIT alias - the ``.using(...)``
    routing the root carries (an unrouted root composes unrouted subqueries instead:
    ``test_unrouted_root_composes_unrouted_subqueries``). Built on the
    ``tests/optimizer/test_multi_db.py`` in-test alias pattern;
    ``FAKESHOP_SHARDED``-gated, so it does not run under a bare ``uv run pytest``.
    The edge is ``apps/products/models.py::Item.category``.
    """
    # Capture the alias the cascade actually hands the target hook. The walk builds
    # the RHS base as ``related_queryset(related_model, using=<root's explicit alias>)``, so
    # the queryset the hook receives carries the load-bearing alias. Observing that
    # REAL RHS - rather than reconstructing a fresh ``.using(result.db)`` queryset in
    # the assertion, which would still pass against a broken default-alias build - is
    # what actually pins spec-034 Decision 8.
    received_dbs: list[str] = []

    def _record_alias_hook(
        _cls: type[DjangoType],
        qs: models.QuerySet[models.Model],
        _info: object,
    ) -> models.QuerySet[models.Model]:
        received_dbs.append(qs.db)
        return qs.exclude(name="hidden")

    target_type = _make_type("AliasCategoryType", Category, get_queryset=_record_alias_hook)
    _make_type("AliasItemType", Item, primary=False)
    finalize_django_types()

    item_type = registry.get(Item)
    assert item_type is not None
    # The caller resolved ``shard_b`` explicitly; the cascade subquery must inherit it.
    result = apply_cascade_permissions(
        item_type,
        Item.objects.using("shard_b").all(),
        _INFO,
    )
    assert result.db == "shard_b"
    assert target_type is registry.get(Category)
    # The cascade composed a constraint (an inlined ``__in`` subquery). ``str(query)``
    # forces ``DEFAULT_DB_ALIAS`` compilation, which cannot render a subquery pinned to
    # a non-default alias ("Subqueries aren't allowed across different databases"), so
    # compile against the caller's own alias (carried by both the outer query and the
    # pinned RHS) to render the inlined ``IN (SELECT ...)``.
    compiler = object_result(result.query.get_compiler, using=result.db)
    sql_and_params = call_method(compiler, "as_sql")
    assert is_tuple(sql_and_params)
    compiled_sql = sql_and_params[0]
    assert isinstance(compiled_sql, str)
    assert "IN (SELECT" in compiled_sql
    # ...and the queryset it ran the target hook against was pinned to the caller's
    # explicit alias - the genuine RHS the walk built, observed inside the hook itself.
    assert received_dbs == ["shard_b"]


@pytest.mark.skipif(
    os.environ.get("FAKESHOP_SHARDED") != "1",
    reason="moving a cascaded root needs the FAKESHOP_SHARDED 'shard_b' alias (settings.py)",
)
@pytest.mark.django_db(databases=["default", "shard_b"])
def test_a_pinned_root_moved_to_another_alias_after_a_nullable_cascade_answers_there() -> None:
    """A cascade composed of ``EXISTS`` alone follows its root; an ``__in`` refuses the move.

    Django refuses an ``__in`` query pinned to another alias than the statement's and reads no
    alias off an ``EXISTS`` (spec-034 Decision 8).
    """
    _make_type(
        "MovedTicketType",
        RepairTicket,
        get_queryset=lambda _cls, qs, _info: qs.exclude(code__startswith="VOID-"),
    )
    venue_type = _make_type("MovedVenueType", Venue)
    ticket_type = _make_type("MovedTicketRootType", RepairTicket, primary=False)
    finalize_django_types()
    for alias in ("default", "shard_b"):
        for code in ("T-1", "VOID-1"):
            venue = Venue.objects.using(alias).create(name=f"{alias} {code}")
            venue.lead_ticket = RepairTicket.objects.using(alias).create(code=code, venue=venue)
            venue.save()

    venues = apply_cascade_permissions(venue_type, Venue.objects.using("default"), _INFO)
    tickets = apply_cascade_permissions(ticket_type, RepairTicket.objects.using("default"), _INFO)

    assert [venue.name for venue in venues.using("shard_b")] == ["shard_b T-1"]
    with pytest.raises(ValueError, match="Subqueries aren't allowed across different databases"):
        list(tickets.using("shard_b"))


# --- the rest of the cascade-foundation contract -----------------------------


@pytest.mark.django_db(transaction=True)
def test_identity_hook_targets_compose_every_target_row(
    django_assert_num_queries: pytest_django.DjangoAssertNumQueries,
) -> None:
    """A registered identity-hook target STILL composes a subquery over its rows.

    Registration, not a custom hook, puts a target inside the visibility
    contract, so a ``has_custom_get_queryset() is False`` skip would bypass a
    registered target, and an identity target's subquery still drops a row
    whose key names no target row. The subquery reads every target row
    (``utils/querysets.py::related_queryset``): a filtered ``_default_manager``
    is not a visibility policy (the row-level effect is
    ``test_library_inheritance_api.py::test_signage_cascade_over_an_identity_branch_type_reads_every_branch``).
    Every registered target contributes a subquery - and the subqueries
    still compile into the caller's single ``SELECT``, so identity composition
    adds zero query round-trips. The four root products types declare custom
    ``get_queryset`` hooks, so no live products request carries two
    identity-hook targets on one root (``ItemHoldType`` is identity but no
    cascading edge targets it); the custom-hook HTTP twin is
    ``test_cascade_query_count_fixed``.
    """
    _make_type("IdentItemType", Item)  # identity default - no get_queryset override
    _make_type("IdentPropertyType", Property)
    entry_type = _make_type("IdentEntryType", Entry, primary=False)
    finalize_django_types()

    item_primary = registry.get(Item)
    assert item_primary is not None
    assert item_primary.has_custom_get_queryset() is False

    entry = services.seed_cascade_identity_chain()["entry"]

    result = apply_cascade_permissions(entry_type, Entry.objects.all(), _INFO)
    # Both registered targets compose (Item and Property). An identity hook does not
    # cascade, so neither target's own ``category`` edge is walked.
    assert str(result.query).count("IN (SELECT") == 2
    # ...at zero added round-trips: one SELECT evaluates the whole shape, and the
    # identity subqueries (every target row) preserve every row.
    with django_assert_num_queries(1):
        assert list(result) == [entry]


@contextlib.contextmanager
def _count_filter_calls() -> Generator[list[int], None, None]:
    """Yield a list collecting one entry per ``QuerySet.filter`` call in the block."""
    calls: list[int] = []
    real_filter = models.QuerySet[models.Model].filter

    def _counting(
        self: models.QuerySet[models.Model],
        *args: object,
        **kwargs: object,
    ) -> models.QuerySet[models.Model]:
        calls.append(1)
        return real_filter(self, *args, **kwargs)

    with mock.patch.object(models.QuerySet, "filter", _counting):
        yield calls


def test_two_edge_cascade_issues_a_single_filter_call() -> None:
    """A 2-edge cascade composes both conditions through one ``.filter`` call.

    The walk accumulates the per-edge ``Q`` objects and narrows once after the
    loop, so the narrowing clones the outer query once instead of once per
    edge. The composed SQL stays pinned by
    ``test_identity_hook_targets_compose_every_target_row``.
    """
    _make_type("CountItemType", Item)  # identity defaults - composition only
    _make_type("CountPropertyType", Property)
    entry_type = _make_type("CountEntryType", Entry, primary=False)
    finalize_django_types()

    base = Entry.objects.all()
    with _count_filter_calls() as calls:
        result = apply_cascade_permissions(entry_type, base, _INFO)
    assert len(calls) == 1
    assert str(result.query).count("IN (SELECT") == 2


def test_zero_edge_root_issues_no_filter_call() -> None:
    """A root with no walked edges issues no ``.filter`` call at all.

    ``Category`` carries no forward FK, so the walk composes nothing; the empty
    condition list must not turn into a pointless bare ``.filter()`` clone.
    """
    category_type = _make_type("CountCategoryType", Category)
    finalize_django_types()

    base = Category.objects.all()
    with _count_filter_calls() as calls:
        apply_cascade_permissions(category_type, base, _INFO)
    assert calls == []


def test_error_renderers_build_without_naming_calls() -> None:
    """Both error-renderer factories build while ``introspection.name`` raises.

    The ``introspection.name(...)`` / edge-label computations live inside the ``_render``
    closures (defect path only); construction on the happy path pays no naming
    cost. Rendered prose stays pinned by the defect-path tests.
    """
    item_type = _make_type("LazyItemType", Item)
    entry_type = _make_type("LazyEntryType", Entry, primary=False)
    finalize_django_types()

    field = Entry._meta.get_field("item")
    assert is_single_column_foreign_key(field)
    with mock.patch.object(
        introspection,
        "name",
        side_effect=AssertionError("named at construction"),
    ):
        _root_error_renderer(entry_type, Entry)
        _edge_error_renderer(item_type, field, "default")


@pytest.mark.django_db
def test_proxy_hook_return_over_concrete_target_accepted() -> None:
    """A hook returning a proxy queryset for a concrete-target edge is compatible.

    ``apps/library/models.py::Shelf.branch`` targets the concrete ``Branch``;
    the target hook answers with a queryset over the ``ProxyBranch`` proxy.
    Proxy and concrete siblings share one concrete table, so the subquery is
    sound; the validator keys on ``_meta.concrete_model``, not the class.
    """
    # The concrete target's hook answers with a PROXY queryset.
    _make_type(
        "PcBranchType",
        Branch,
        get_queryset=lambda _cls, _qs, _info: ProxyBranch.objects.exclude(name="hidden"),
    )
    shelf_type = _make_type("PcShelfType", Shelf, primary=False)
    finalize_django_types()

    visible = Branch.objects.create(name="ok")
    hidden = Branch.objects.create(name="hidden")
    keeps = Shelf.objects.create(code="keeps", branch=visible)
    Shelf.objects.create(code="drops", branch=hidden)

    result = apply_cascade_permissions(shelf_type, Shelf.objects.all(), _INFO)
    assert sorted(result.values_list("code", flat=True)) == ["keeps"]
    assert keeps in result


@pytest.mark.django_db
def test_unregistered_target_model_skipped() -> None:
    """An edge that resolves to no registered ``DjangoType`` is skipped."""
    # Only EntryType is registered; Item / Property / Category have no DjangoType,
    # so ``registry.get`` returns ``None`` for each edge and the walk skips them.
    entry_type = _make_type("LoneEntryType", Entry)
    finalize_django_types()

    assert registry.get(Item) is None
    assert registry.get(Property) is None

    result = apply_cascade_permissions(entry_type, Entry.objects.all(), _INFO)
    assert "IN (SELECT" not in str(result.query)
    assert str(result.query) == str(Entry.objects.all().query)


@pytest.mark.django_db
def test_a_secondary_the_owner_does_not_publish_is_no_cascade_target() -> None:
    """A relation the owner leaves out asks the primary; a stricter secondary never answers."""
    # Category has a permissive PRIMARY (identity) and a stricter SECONDARY that
    # would hide rows. ``SecItemType`` publishes no ``category``, so the edge asks the
    # PRIMARY: the identity primary composes every Category row, so
    # the subquery is present but the stricter secondary hook does NOT narrow.
    _make_type("CatPrimaryType", Category, primary=True)  # identity, primary
    _make_type(
        "CatSecondaryType",
        Category,
        get_queryset=lambda _cls, qs, _info: qs.none(),  # would hide everything
        primary=False,
    )
    item_type = _make_type("SecItemType", Item, primary=False)
    finalize_django_types()

    category_primary = registry.get(Category)
    assert category_primary is not None
    assert category_primary.has_custom_get_queryset() is False  # the primary

    services.seed_public_category_with_item()

    result = apply_cascade_permissions(item_type, Item.objects.all(), _INFO)
    # Resolved through the permissive primary (identity hook): the
    # subquery composes, and the secondary's ``qs.none()`` never applies - the
    # row survives (a secondary-narrowed walk would return zero rows).
    assert "IN (SELECT" in str(result.query)
    assert result.count() == 1


def test_secondary_root_self_edge_reaches_primary_then_fails_closed() -> None:
    """A secondary-rooted self-edge resolves to the PRIMARY, whose recursion fails closed.

    ``apps/scalars/models.py::ScalarSpecimen.parent`` is a self-referential
    key; its ``tag`` edge targets an unregistered model and is skipped. The
    ``parent`` edge, which the secondary does not publish, asks the
    **primary** (a different class from the rooting secondary, so THAT step is
    not a cycle). The primary's own cascading hook then re-enters the primary on
    its self-edge - a genuine recursion - and the walk raises the path-rich
    cycle error instead of silently under-narrowing.
    """
    _make_type(
        "SelfRefPrimaryType",
        ScalarSpecimen,
        get_queryset=lambda cls, qs, info: apply_cascade_permissions(
            cls,
            qs.exclude(label="primary_hidden"),
            info,
        ),
        primary=True,
    )
    secondary = _make_type(
        "SelfRefSecondaryType",
        ScalarSpecimen,
        get_queryset=lambda cls, qs, info: apply_cascade_permissions(
            cls,
            qs.exclude(label="secondary_hidden"),
            info,
        ),
        primary=False,
    )
    finalize_django_types()

    with pytest.raises(ConfigurationError) as excinfo:
        apply_cascade_permissions(secondary, ScalarSpecimen.objects.all(), _INFO)
    # The path shows the secondary root reaching the primary, then the primary
    # re-entering itself: secondary.parent -> primary.parent -> primary.
    assert "SelfRefSecondaryType.parent -> SelfRefPrimaryType.parent -> SelfRefPrimaryType" in str(
        excinfo.value,
    )
    assert _cascade_state.get() is None


def _self_edge_types(secondary_fields: list[str] | None) -> type[DjangoType]:
    """Return a cascading primary that publishes its self-edge as a secondary.

    The secondary's hook hides ``secondary_hidden`` and cascades over ``secondary_fields``.
    """
    secondary = _make_type(
        "SelfEdgeSecondaryType",
        ScalarSpecimen,
        get_queryset=lambda cls, qs, info: apply_cascade_permissions(
            cls,
            qs.exclude(label="secondary_hidden"),
            info,
            fields=secondary_fields,
        ),
        primary=False,
    )
    primary = make_django_type(
        "SelfEdgePrimaryType",
        ScalarSpecimen,
        ("id", "parent"),
        node=False,
        meta_extra={"primary": True},
        namespace_extra={
            "__annotations__": {"parent": secondary | None},
            "get_queryset": classmethod(_cascading_hook(label="primary_hidden")),
        },
    )
    finalize_django_types()
    _ = strawberry.Schema(
        query=strawberry.type(type("Query", (), {"__annotations__": {"specimen": primary}})),
    )
    return primary


@pytest.mark.django_db
def test_a_self_edge_published_as_a_secondary_asks_it_and_is_no_cycle() -> None:
    """The secondary narrows its own rows and re-enters nothing, so the primary's walk ends there."""
    primary = _self_edge_types([])
    for label in ("primary_hidden", "secondary_hidden"):
        parent = _specimen(label)
        _specimen(f"under {label}", parent=parent)

    result = apply_cascade_permissions(primary, ScalarSpecimen.objects.all(), _INFO)

    assert sorted(row.label for row in result) == [
        "primary_hidden",
        "secondary_hidden",
        "under primary_hidden",
    ]


def test_the_type_an_edge_is_published_as_decides_the_next_edge() -> None:
    """The secondary's own self-edge, unpublished, asks the primary, a cycle naming both types."""
    primary = _self_edge_types(["parent"])

    with pytest.raises(ConfigurationError) as excinfo:
        apply_cascade_permissions(primary, ScalarSpecimen.objects.all(), _INFO)

    assert (
        "SelfEdgePrimaryType.parent -> SelfEdgeSecondaryType.parent -> SelfEdgePrimaryType"
        in str(excinfo.value)
    )


class _CtTarget(models.Model):
    """Hook-return-contract fixture target (shared by the battery below).

    The battery composes hostile hooks over this target through ``_CtParent.target`` and returns
    ``_CtTargetChild`` (an MTI child, a different concrete table) and ``_CtOther`` (an unrelated
    table) as wrong-table results, rendered through
    ``django_strawberry_framework/permissions.py::_edge_error_renderer``.
    """

    name: "models.TextField[str, str]" = models.TextField()

    class Meta:
        app_label = "products"
        managed = False


class _CtTargetChild(_CtTarget):
    """MTI child of the fixture target - an INCOMPATIBLE hook-return table."""

    extra: "models.TextField[str, str]" = models.TextField()

    # basedpyright: Django's ModelBase pops a concrete model's Meta (only an abstract model keeps
    # one), so _CtTarget has no Meta at run time for this one to subclass
    class Meta:  # pyright: ignore[reportIncompatibleVariableOverride]
        app_label = "products"
        managed = False


class _CtOther(models.Model):
    """An unrelated model - an INCOMPATIBLE hook-return table."""

    name: "models.TextField[str, str]" = models.TextField()

    class Meta:
        app_label = "products"
        managed = False


class _CtParent(models.Model):
    name: "models.TextField[str, str]" = models.TextField()
    target: "models.ForeignKey[_CtTarget, _CtTarget]" = models.ForeignKey(
        _CtTarget,
        on_delete=models.CASCADE,
        related_name="parents",
    )

    class Meta:
        app_label = "products"
        managed = False


def _register_ct_pair(hook: _Hook | None) -> type[DjangoType]:
    """Register the hook-return fixture pair; return the parent type."""
    _make_type("CtTargetType", _CtTarget, get_queryset=hook)
    parent_type = _make_type("CtParentType", _CtParent, primary=False)
    finalize_django_types()
    return parent_type


class _CtParentQuerySet(models.QuerySet[_CtParent]):
    """A project queryset class over the fixture parent, with one method of its own."""

    def named(self, name: str) -> Self:
        """Narrow to the parents called ``name``."""
        return self.filter(name=name)


def _cascade_sync(
    parent_type: type[DjangoType],
    source: models.QuerySet[_CtParent, object],
) -> models.QuerySet[_CtParent, object]:
    return apply_cascade_permissions(parent_type, source, _INFO)


def _cascade_async(
    parent_type: type[DjangoType],
    source: models.QuerySet[_CtParent, object],
) -> models.QuerySet[_CtParent, object]:
    return asyncio.run(aapply_cascade_permissions(parent_type, source, _INFO))


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize(
    "cascade",
    [pytest.param(_cascade_sync, id="sync"), pytest.param(_cascade_async, id="async")],
)
@pytest.mark.parametrize(
    "source",
    [
        pytest.param(lambda: _CtParentQuerySet(model=_CtParent), id="project-class"),
        pytest.param(
            lambda: _CtParentQuerySet(model=_CtParent).using("default").values("name"),
            id="project-class-values",
        ),
        pytest.param(lambda: models.QuerySet[_CtParent](model=_CtParent), id="plain"),
    ],
)
def test_cascade_returns_the_sources_queryset_class(
    cascade: Callable[
        [type[DjangoType], models.QuerySet[_CtParent, object]],
        models.QuerySet[_CtParent, object],
    ],
    source: Callable[[], models.QuerySet[_CtParent, object]],
) -> None:
    """The cascade's return is a fresh instance of the source's own class, narrowed.

    The source is cloned and narrowed through its own class's ``filter``, so a
    project method chains after the cascade (a plain source stays plain) and a
    ``.values()`` source keeps its projection and routing. The sync walk and its
    async twin agree.
    """
    with model_tables(_CtTarget, _CtParent):
        parent_type = _register_ct_pair(lambda _cls, qs, _info: qs.exclude(name="hidden"))
        visible = _CtTarget.objects.create(name="visible")
        hidden = _CtTarget.objects.create(name="hidden")
        _CtParent.objects.create(name="keeps", target=visible)
        _CtParent.objects.create(name="drops", target=hidden)
        root = source()

        result = cascade(parent_type, root)

        assert type(result) is type(root)
        assert result is not root
        assert queryset_db(result) == queryset_db(root)
        assert sorted(result.values_list("name", flat=True)) == ["keeps"]
        assert list(root.values_list("name", flat=True).order_by("name")) == ["drops", "keeps"]


_CASCADES = pytest.mark.parametrize(
    "cascade",
    [pytest.param(_cascade_sync, id="sync"), pytest.param(_cascade_async, id="async")],
)


@pytest.mark.django_db(transaction=True)
@_CASCADES
@pytest.mark.parametrize(
    "source",
    [
        pytest.param(lambda: _CtParentQuerySet(model=_CtParent), id="project-class"),
        pytest.param(
            lambda: _CtParentQuerySet(model=_CtParent).using("default").values("name"),
            id="project-class-values",
        ),
    ],
)
def test_cascade_return_chains_the_project_querysets_own_method(
    cascade: Callable[
        [type[DjangoType], models.QuerySet[_CtParent, object]],
        models.QuerySet[_CtParent, object],
    ],
    source: Callable[[], models.QuerySet[_CtParent, object]],
) -> None:
    """A project method chains after the cascade over a project-class source, projected or not.

    The narrowed instance of ``test_cascade_returns_the_sources_queryset_class``
    is the project's own class, so its methods read the narrowed rows.
    """
    with model_tables(_CtTarget, _CtParent):
        parent_type = _register_ct_pair(lambda _cls, qs, _info: qs.exclude(name="hidden"))
        visible = _CtTarget.objects.create(name="visible")
        hidden = _CtTarget.objects.create(name="hidden")
        _CtParent.objects.create(name="keeps", target=visible)
        _CtParent.objects.create(name="drops", target=hidden)
        root = source()

        result = cascade(parent_type, root)

        assert list(require_instance(result, _CtParentQuerySet).named("keeps")) != []


@pytest.mark.django_db(transaction=True)
@_CASCADES
def test_cascade_return_keeps_a_values_sources_projection(
    cascade: Callable[
        [type[DjangoType], models.QuerySet[_CtParent, object]],
        models.QuerySet[_CtParent, object],
    ],
) -> None:
    """A ``.values()`` source's narrowed return yields the projected dicts of the visible rows."""
    with model_tables(_CtTarget, _CtParent):
        parent_type = _register_ct_pair(lambda _cls, qs, _info: qs.exclude(name="hidden"))
        visible = _CtTarget.objects.create(name="visible")
        hidden = _CtTarget.objects.create(name="hidden")
        _CtParent.objects.create(name="keeps", target=visible)
        _CtParent.objects.create(name="drops", target=hidden)
        root = _CtParentQuerySet(model=_CtParent).using("default").values("name")

        result = cascade(parent_type, root)

        assert list(result) == [{"name": "keeps"}]


class _ReNodeQuerySet(models.QuerySet["_ReNode"]):
    """The re-entrant fixture's default-manager class, with one method of its own."""

    def visible(self) -> Self:
        """Exclude the nodes called ``hidden``."""
        return self.exclude(name="hidden")


class _ReNode(models.Model):
    """A self-referential fixture whose default manager is a project queryset class."""

    name: "models.TextField[str, str]" = models.TextField()
    parent: "models.ForeignKey[_ReNode | None, _ReNode | None]" = models.ForeignKey(
        "self",
        null=True,
        on_delete=models.CASCADE,
        related_name="+",
    )

    objects = _ReNodeQuerySet.as_manager()

    class Meta:
        app_label = "products"
        managed = False


@pytest.mark.django_db(transaction=True)
def test_reentrant_zero_edge_cascade_returns_the_sources_queryset_class() -> None:
    """The re-entrant ``fields=[]`` exit hands back the hook input's own class too.

    The root walk reaches ``parent`` and runs the type's own hook, which re-enters
    the cascade with ``fields=[]`` (the cycle-breaking recourse) and calls the
    project ``visible()`` method on what it returns, so the class does not depend on
    the depth the cascade returns from.
    """
    seen: list[type] = []

    def hook(cls: type[DjangoType], qs: models.QuerySet[models.Model], info: object) -> object:
        narrowed = apply_cascade_permissions(cls, qs, info, fields=[])
        seen.append(type(narrowed))
        return require_instance(narrowed, _ReNodeQuerySet).visible()

    with model_tables(_ReNode):
        node_type = _make_type("ReNodeType", _ReNode, get_queryset=hook)
        finalize_django_types()
        hidden = _ReNode.objects.create(name="hidden")
        shown = _ReNode.objects.create(name="shown")
        _ReNode.objects.create(name="keeps", parent=shown)
        _ReNode.objects.create(name="drops", parent=hidden)

        result = apply_cascade_permissions(node_type, _ReNode.objects.all(), _INFO)

        assert seen == [_ReNodeQuerySet]
        assert type(result) is _ReNodeQuerySet
        assert sorted(result.values_list("name", flat=True)) == ["hidden", "keeps", "shown"]


_ManagerShape: TypeAlias = Callable[
    [type[models.Model], str, str],
    contextlib.AbstractContextManager[type],
]


@pytest.mark.django_db
@pytest.mark.parametrize("shape", ["from_queryset", "hand_written", "polymorphic"])
def test_cascade_edge_hook_reads_every_target_row_in_the_default_manager_class(
    shape: str,
    default_manager_shape: _ManagerShape,
) -> None:
    """A cascade edge runs the target hook over every row, in the class its manager returns.

    ``Shelf``'s default manager hides ``zz-hidden``; the hooked ``Shelf`` type
    returns its input, so the book on the hidden shelf stays, as ``book.shelf``
    loads that shelf.
    """
    branch = Branch.objects.create(name="Shaped")
    shown = Shelf.objects.create(branch=branch, code="aa-ok")
    hidden = Shelf.objects.create(branch=branch, code="zz-hidden")
    Book.objects.create(title="B-PUB", shelf=shown)
    Book.objects.create(title="B-HID", shelf=hidden)
    seen: list[tuple[type, tuple[str, ...]]] = []

    def shelf_hook(
        _cls: type[DjangoType],
        qs: models.QuerySet[models.Model],
        _info: object,
    ) -> models.QuerySet[models.Model]:
        seen.append((type(qs), tuple(sorted(qs.values_list("code", flat=True)))))
        return qs

    _make_type("ShapedShelfType", Shelf, get_queryset=shelf_hook)
    book_type = _make_type("ShapedBookType", Book)
    finalize_django_types()

    with default_manager_shape(Shelf, shape, "code") as queryset_class:
        result = apply_cascade_permissions(book_type, Book.objects.all(), _INFO, fields=["shelf"])

        assert sorted(result.values_list("title", flat=True)) == ["B-HID", "B-PUB"]
    assert seen == [(queryset_class, ("aa-ok", "zz-hidden"))]


def _values_projection(
    _cls: type[DjangoType],
    qs: models.QuerySet[models.Model],
    _info: object,
) -> models.QuerySet[models.Model, dict[str, object]]:
    return qs.exclude(name="hidden").values("id", "name")


def _values_list_projection(
    _cls: type[DjangoType],
    qs: models.QuerySet[models.Model],
    _info: object,
) -> models.QuerySet[models.Model, object]:
    return qs.exclude(name="hidden").values_list("name")


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize(
    "hook",
    [
        pytest.param(_values_projection, id="values"),
        pytest.param(_values_list_projection, id="values-list"),
    ],
)
def test_hook_values_and_values_list_projections_are_normalized(hook: _Hook) -> None:
    """A hook's ``.values(...)`` / ``.values_list(...)`` return is re-projected safely.

    The subquery is normalized to ``field.target_field.attname``, so a consumer
    projection cannot compare the FK against the wrong column (a
    ``.values("name")`` passed straight into ``__in`` would be a silent
    wrong-column narrowing) and a multi-column ``.values()`` evaluates without
    raising. Both shapes narrow by the hook's FILTER, not its projection.
    """
    with model_tables(_CtTarget, _CtParent):
        parent_type = _register_ct_pair(hook)

        visible = _CtTarget.objects.create(name="t")
        hidden = _CtTarget.objects.create(name="hidden")
        keeps = _CtParent.objects.create(name="keeps", target=visible)
        _CtParent.objects.create(name="drops", target=hidden)

        result = apply_cascade_permissions(parent_type, _CtParent.objects.all(), _INFO)
        assert sorted(result.values_list("name", flat=True)) == ["keeps"]
        assert keeps in result


def _profiles_by_genre(*, visible: Genre, hidden: Genre, attack_code: str) -> None:
    """Seed one ``PatronProfile`` per genre, keyed by genre name through ``favorite_genre``."""
    for postal_code, genre in (("keeps", visible), (attack_code, hidden)):
        PatronProfile.objects.create(
            patron=Patron.objects.create(name=f"patron-{postal_code}"),
            postal_code=postal_code,
            favorite_genre=genre,
        )


@pytest.mark.django_db
def test_to_field_edge_compares_target_column() -> None:
    """A ``ForeignKey(to_field=...)`` edge binds the ``to_field`` column, never the pk.

    ``apps/library/models.py::PatronProfile.favorite_genre`` is keyed by
    ``Genre.name``, so the normalization projects ``field.target_field.attname``
    (``name``), the column the nullable edge's ``EXISTS`` reads, and even a hook that
    explicitly projected the pk narrows by the correct column. ``PatronProfile.patron``
    targets an unregistered model and is skipped. No shipped ``GenreType`` hook exists, so
    no request composes this edge.
    """
    visible = Genre.objects.create(name="ok")
    hidden = Genre.objects.create(name="hx")
    # The hook projects the WRONG column (the pk); normalization overrides it.
    _make_type(
        "TfGenreType",
        Genre,
        get_queryset=lambda _cls, qs, _info: qs.exclude(pk=saved_pk(hidden)).values("id"),
    )
    profile_type = _make_type(
        "TfPatronProfileType",
        PatronProfile,
        fields=("postal_code",),
        primary=False,
    )
    finalize_django_types()
    _profiles_by_genre(visible=visible, hidden=hidden, attack_code="drops")

    result = apply_cascade_permissions(profile_type, PatronProfile.objects.all(), _INFO)
    # The key test reads the ``name`` column, not ``id``; whether the ``U0``
    # alias is quoted depends on the Django version, so either spelling matches.
    assert re.search(
        r'EXISTS\(SELECT .*"?U0"?\."name" = \("library_patronprofile"\."favorite_genre_id"\)',
        str(result.query),
    )
    assert sorted(result.values_list("postal_code", flat=True)) == ["keeps"]
    assert PatronProfile.objects.get(postal_code="keeps") in result


def _lead_ticket_world(hook: _Hook) -> tuple[type[DjangoType], Venue, RepairTicket]:
    """Seed venues led by a ``VOID-`` ticket, a shown one and none; the ticket type runs ``hook``.

    Returns the venue type, the venue on the shown ticket and the ``VOID-`` ticket.
    """
    _make_type("LtTicketType", RepairTicket, get_queryset=hook)
    venue_type = _make_type("LtVenueType", Venue)
    finalize_django_types()
    shown, hidden, _unled = (
        Venue.objects.create(name=name) for name in ("shown", "hidden", "unled")
    )
    shown.lead_ticket = RepairTicket.objects.create(code="T-1", venue=shown)
    void = RepairTicket.objects.create(code="VOID-1", venue=hidden)
    hidden.lead_ticket = void
    shown.save()
    hidden.save()
    return venue_type, shown, void


@pytest.mark.django_db
@pytest.mark.parametrize("of", [(), ("self",)], ids=["every-table", "of-self"])
def test_a_nullable_edge_over_locked_target_rows_keeps_the_membership_test(
    of: tuple[str, ...],
) -> None:
    """A hook returning ``select_for_update()`` rows composes an ``IN``, never an ``EXISTS``.

    The subquery's ``FOR UPDATE`` locks the rows it returns: every visible target for an
    ``IN``, the named ones alone for an ``EXISTS``.
    """
    venue_type, _shown, _void = _lead_ticket_world(
        lambda _cls, qs, _info: qs.exclude(code__startswith="VOID-").select_for_update(of=of),
    )

    result = apply_cascade_permissions(venue_type, Venue.objects.all(), _INFO)

    sql = str(result.query)
    assert '"library_venue"."lead_ticket_id" IN (SELECT' in sql, sql
    assert "EXISTS" not in sql, sql
    assert sorted(result.values_list("name", flat=True)) == ["shown", "unled"]


@pytest.mark.pg
@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("action", ["lock", "update"])
def test_a_row_repointed_at_a_hidden_target_while_its_lock_waited_is_dropped(action: str) -> None:
    """A cascaded root that waits for a row's lock tests the key the row holds after the wait.

    Another connection points the venue at the ``VOID-`` ticket and commits once this one
    waits: PostgreSQL re-reads the row and the edge's test with it, so neither a
    ``select_for_update()`` nor an ``update()`` over the cascade reaches it.
    """
    venue_type, shown, void = _lead_ticket_world(
        lambda _cls, qs, _info: qs.exclude(code__startswith="VOID-"),
    )
    rows = apply_cascade_permissions(venue_type, Venue.objects.filter(name="shown"), _INFO)
    assert rows.count() == 1

    with hidden_while_waited_on(Venue, saved_pk(shown), lead_ticket=void), transaction.atomic():
        reached = (
            len(rows.select_for_update()) if action == "lock" else rows.update(name="reached")
        )

    assert reached == 0
    shown.refresh_from_db()
    assert (shown.name, shown.lead_ticket) == ("shown", void)


def _hook_returns_list(
    _cls: type[DjangoType],
    _qs: models.QuerySet[models.Model],
    _info: object,
) -> list[object]:
    return []


def _hook_unrelated_model(
    _cls: type[DjangoType],
    qs: models.QuerySet[models.Model],
    _info: object,
) -> models.QuerySet[_CtOther]:
    return _CtOther.objects.using(qs.db).all()


def _hook_mti_child(
    _cls: type[DjangoType],
    qs: models.QuerySet[models.Model],
    _info: object,
) -> models.QuerySet[_CtTargetChild]:
    return _CtTargetChild.objects.using(qs.db).all()


def _hook_sliced(
    _cls: type[DjangoType],
    qs: models.QuerySet[models.Model],
    _info: object,
) -> models.QuerySet[models.Model]:
    return qs[:5]


def _hook_distinct(
    _cls: type[DjangoType],
    qs: models.QuerySet[models.Model],
    _info: object,
) -> models.QuerySet[models.Model]:
    return qs.distinct("name")


def _hook_union_all(
    _cls: type[DjangoType],
    qs: models.QuerySet[models.Model],
    _info: object,
) -> models.QuerySet[models.Model]:
    return qs.union(qs, all=True)


def _hook_intersection_values(
    _cls: type[DjangoType],
    qs: models.QuerySet[models.Model],
    _info: object,
) -> models.QuerySet[models.Model, dict[str, object]]:
    return qs.intersection(qs).values("id")


def _hook_grouped_count(
    _cls: type[DjangoType],
    qs: models.QuerySet[models.Model],
    _info: object,
) -> models.QuerySet[models.Model]:
    return qs.annotate(n=models.Count("id"))


def _hook_grouped_values(
    _cls: type[DjangoType],
    qs: models.QuerySet[models.Model],
    _info: object,
) -> models.QuerySet[models.Model, dict[str, object]]:
    return qs.values("name").annotate(n=models.Count("id"))


def _hook_extra_shadow(
    _cls: type[DjangoType],
    qs: models.QuerySet[models.Model],
    _info: object,
) -> models.QuerySet[models.Model, object]:
    return qs.extra(select={"id": "name"})


def _hook_annotate_shadow(
    _cls: type[DjangoType],
    qs: models.QuerySet[models.Model],
    _info: object,
) -> models.QuerySet[models.Model, dict[str, object]]:
    return qs.values("name").annotate(id=models.Value(1))


def _hook_off_alias(
    _cls: type[DjangoType],
    qs: models.QuerySet[models.Model],
    _info: object,
) -> models.QuerySet[models.Model]:
    return qs.using("bogus_alias")


@pytest.mark.parametrize(
    ("hook", "match"),
    [
        pytest.param(_hook_returns_list, "must return a QuerySet", id="list"),
        pytest.param(_hook_unrelated_model, "concrete table", id="wrong-table"),
        pytest.param(_hook_mti_child, "concrete table", id="mti-child-table"),
        pytest.param(_hook_sliced, "sliced queryset .* as a visibility subquery", id="sliced"),
        pytest.param(_hook_distinct, "distinct", id="distinct"),
        pytest.param(_hook_union_all, r"union: union\(all=True\) keeps duplicate", id="union-all"),
        pytest.param(
            _hook_intersection_values,
            r"intersection: it projects \.values\('id'\) after the combinator",
            id="intersection-values",
        ),
        pytest.param(_hook_grouped_count, "grouped", id="grouped-count"),
        pytest.param(_hook_grouped_values, "grouped", id="grouped-values"),
        pytest.param(_hook_extra_shadow, "shadows", id="extra-shadow"),
        pytest.param(_hook_annotate_shadow, "shadows", id="annotate-shadow"),
        pytest.param(_hook_off_alias, "alias", id="off-alias"),
    ],
)
def test_hook_return_rejections_fail_closed(hook: _Hook, match: str) -> None:
    """A hook returning a non-queryset, wrong-table, sliced or otherwise unsafe queryset raises.

    The unsafe shapes are non-queryset / wrong-table / sliced / distinct / combined /
    grouped / shadowed / re-aliased returns.

    Every shape that would compose a wrong or wrong-database membership predicate
    is a loud ``ConfigurationError`` at composition time - never a silent
    mis-narrowing or a backend-dependent evaluation error. Pure composition: the
    raise fires before any SQL, so no tables are needed. The non-queryset,
    wrong-table, sliced, distinct and combined rejections come from the SHARED
    visibility boundary (``utils/querysets.py``), rendered through the cascade's
    per-edge error seam; the grouped, shadowed and re-aliased ones are
    cascade-local (the root here is unrouted, where the boundary keeps a hook's
    own routing). A ``Manager`` return is outside this battery - the boundary
    coerces it (``test_hook_manager_return_is_coerced``). A combinator is walked
    as its primary-key set, which cannot keep a ``union(all=True)``'s duplicates
    or an intersection computed over a ``.values(...)`` projection instead of
    the primary key (the served shapes are live in
    ``examples/fakeshop/test_query/test_combined_visibility_api.py``). The
    grouped / extra-shadow shapes are the ones where re-projecting to the target
    column would change SEMANTICS, not just the selected column:
    ``.values(...)`` on a grouped queryset changes the GROUP BY (which can widen
    the visible set), and under a shadowing ``extra(select=...)`` alias it
    selects the raw-SQL expression instead of the model column.
    ``test_annotation_alias_shadow_cannot_bypass_visibility`` proves the
    real-row leak the annotate-shadow rejection closes.
    """
    parent_type = _register_ct_pair(hook)
    with pytest.raises(ConfigurationError, match=match):
        apply_cascade_permissions(parent_type, _CtParent.objects.all(), _INFO)
    assert _cascade_state.get() is None


def test_hook_manager_return_is_coerced() -> None:
    """A ``Manager`` hook return is coerced through ``.all()``, not rejected.

    The shared visibility boundary's canonical-Manager contract (the
    get_queryset-visibility-boundary decision): a hook returning
    ``Model.objects`` composes exactly like ``Model.objects.all()``. Pure
    composition, so no tables are needed.
    """
    parent_type = _register_ct_pair(lambda _cls, _qs, _info: _CtTarget.objects)
    result = apply_cascade_permissions(parent_type, _CtParent.objects.all(), _INFO)
    assert "IN (SELECT" in str(result.query).upper()
    assert _cascade_state.get() is None


def test_unpinned_hook_return_is_repinned_to_root_alias() -> None:
    """An UNROUTED hook return is repinned onto the cascade's root alias.

    Under the shared boundary's alias contract a hook that builds a fresh
    queryset (``Model.objects.filter(...)``, ``_db`` unset) does not trip a
    cross-database rejection when the root runs on a non-default alias - the
    result is normalized onto the root alias with ``.using(...)``. A return
    explicitly routed elsewhere fails closed
    (``test_routed_hook_return_off_a_pinned_root_fails_closed``). Alias-state
    only - the alias never resolves a connection, so no secondary database (and
    no table) is needed.
    """
    parent_type = _register_ct_pair(
        lambda _cls, _qs, _info: _CtTarget.objects.filter(name="visible"),
    )
    result = apply_cascade_permissions(
        parent_type,
        _CtParent.objects.all().using("bogus_alias"),
        _INFO,
    )
    # ``str`` compiles on the default alias, where Django refuses a subquery bound to another.
    with pytest.raises(ValueError, match="across different databases"):
        _ = str(result.query)
    assert _cascade_state.get() is None


@pytest.mark.django_db(transaction=True)
def test_annotation_alias_shadow_cannot_bypass_visibility() -> None:
    """A hook annotating the target column to a constant cannot smuggle a hidden pk.

    The security-critical vector: Django rejects a bare ``annotate(id=Value(pk))``
    (name conflicts with the field), but ``values("name").annotate(id=Value(pk))``
    is permitted, stays ungrouped (``Value`` is not an aggregate), and would
    re-project to the injected constant -- composing
    ``target_id IN (SELECT <hidden_pk> AS id FROM target WHERE visible)`` and
    letting a parent pointing at a hidden target survive whenever any visible
    target exists. The guard rejects it at composition; this test also builds
    the un-guarded predicate by hand to prove the bypass is real, not theoretical.
    """
    with model_tables(_CtTarget, _CtParent):
        visible = _CtTarget.objects.create(name="visible")
        hidden = _CtTarget.objects.create(name="hidden")
        _CtParent.objects.create(name="keeps", target=visible)
        _CtParent.objects.create(name="attack", target=hidden)

        # The malicious hook: narrow to the nominally visible target, but alias
        # the pk to the hidden row's id so a naive re-projection would select it.
        def _shadow_hook(
            _cls: type[DjangoType],
            qs: models.QuerySet[models.Model],
            _info: object,
        ) -> models.QuerySet[models.Model, dict[str, object]]:
            return (
                qs.filter(name="visible")
                .values("name")
                .annotate(id=models.Value(saved_pk(hidden)))
            )

        parent_type = _register_ct_pair(_shadow_hook)
        with pytest.raises(ConfigurationError, match="shadows"):
            apply_cascade_permissions(parent_type, _CtParent.objects.all(), _INFO)
        assert _cascade_state.get() is None

        # Proof the rejection is load-bearing: the shape the guard blocks, fed
        # through a ``.values(attname)`` re-projection by hand, selects
        # ONLY the injected constant (the hidden target's pk) -- so exactly the
        # attack row survives, and the row pointing at the visible target is
        # collateral damage. The bypass is real, not theoretical.
        leaked_subquery = _shadow_hook(parent_type, _CtTarget.objects.all(), _INFO).values("id")
        leaked = _CtParent.objects.filter(target__in=leaked_subquery)
        assert list(leaked.values_list("name", flat=True)) == ["attack"]


@pytest.mark.django_db
def test_annotation_alias_shadow_to_field_cannot_bypass_visibility() -> None:
    """The ``to_field`` twin: annotating the ``to_field`` column to a constant is rejected.

    ``PatronProfile.favorite_genre`` re-projects to ``Genre.name``; a hook doing
    ``values("id").annotate(name=Value(<hidden_name>))`` would smuggle the
    hidden row's ``name`` exactly as the pk case smuggles its ``id``.
    """
    visible = Genre.objects.create(name="visible")
    hidden = Genre.objects.create(name="hidden")
    _profiles_by_genre(visible=visible, hidden=hidden, attack_code="attack")

    _make_type(
        "TfShadowGenreType",
        Genre,
        get_queryset=lambda _cls, qs, _info: qs.values("id").annotate(
            name=models.Value(hidden.name),
        ),
    )
    profile_type = _make_type(
        "TfShadowPatronProfileType",
        PatronProfile,
        fields=("postal_code",),
        primary=False,
    )
    finalize_django_types()

    with pytest.raises(ConfigurationError, match="'name'"):
        apply_cascade_permissions(profile_type, PatronProfile.objects.all(), _INFO)
    assert _cascade_state.get() is None


@pytest.mark.parametrize(
    ("root_alias", "nested_alias", "match"),
    [
        pytest.param("default", "bogus_alias", "pinned to 'default'", id="pinned-root"),
        pytest.param(None, "bogus_alias", "root cascade is unrouted", id="unrouted-root"),
        pytest.param(None, "default", "root cascade is unrouted", id="unrouted-root-router-alias"),
    ],
)
def test_nested_application_off_root_alias_fails_closed(
    root_alias: str | None,
    nested_alias: str,
    match: str,
) -> None:
    """A nested cascade whose queryset left the root's explicit alias raises before composing.

    A hook that re-aliases its queryset and then cascades would otherwise build
    subqueries Django refuses as cross-database once the outer query runs. The
    nested application compares its own EXPLICIT alias with the root's: under an
    unrouted root even the router's own answer (``"default"``) is off-alias,
    because the composed query may still be bound elsewhere (a ``Prefetch`` onto
    a sharded parent). Alias-state only, so no table is needed.
    """

    def _realiasing_hook(
        cls: type[DjangoType],
        qs: models.QuerySet[models.Model],
        info: object,
    ) -> models.QuerySet[models.Model]:
        return apply_cascade_permissions(cls, qs.using(nested_alias), info)

    parent_type = _register_ct_pair(_realiasing_hook)
    with pytest.raises(ConfigurationError, match=match):
        apply_cascade_permissions(parent_type, _CtParent.objects.using(root_alias), _INFO)
    assert _cascade_state.get() is None


def test_routed_hook_return_under_unrouted_root_fails_closed() -> None:
    """Under an unrouted root, a hook return routed even to the router's own alias raises.

    An unrouted root seeds every edge base unrouted, so each ``__in`` subquery
    compiles on whichever connection the outer query finally runs on. A return
    pinned with ``.using(...)`` cannot follow it: Django would refuse it as a
    cross-database subquery the moment the outer query is bound to another alias.
    The cascade refuses it at composition, naming the edge, instead.
    """
    parent_type = _register_ct_pair(
        lambda _cls, _qs, _info: _CtTarget.objects.using("default").filter(name="visible"),
    )
    with pytest.raises(
        ConfigurationError,
        match=r"on alias 'default' for the cascade subquery on _CtParent\.target, but the root "
        r"cascade is unrouted",
    ):
        apply_cascade_permissions(parent_type, _CtParent.objects.all(), _INFO)
    assert _cascade_state.get() is None


def test_routed_hook_return_off_a_pinned_root_fails_closed() -> None:
    """Under a pinned root, a hook return routed elsewhere raises and names the root's alias."""
    parent_type = _register_ct_pair(_hook_off_alias)
    with pytest.raises(
        ConfigurationError,
        match=r"on alias 'bogus_alias' for the cascade subquery on _CtParent\.target, but the "
        r"root cascade is pinned to 'default'",
    ):
        apply_cascade_permissions(parent_type, _CtParent.objects.using("default"), _INFO)
    assert _cascade_state.get() is None


def test_unrouted_root_composes_unrouted_subqueries() -> None:
    """An unrouted root hands the target hook an unrouted base and composes an unrouted subquery.

    The cascade's root alias is the root's EXPLICIT alias, never the router's
    ``queryset.db`` answer, so the composed query carries no alias anywhere and
    the inlined subquery follows whichever connection later runs the outer query.
    """
    received: list[object] = []

    def _record_hook(
        _cls: type[DjangoType],
        qs: models.QuerySet[models.Model],
        _info: object,
    ) -> models.QuerySet[models.Model]:
        received.append(queryset_db(qs))
        return qs.filter(name="visible")

    parent_type = _register_ct_pair(_record_hook)
    result = apply_cascade_permissions(parent_type, _CtParent.objects.all(), _INFO)
    assert received == [None]
    assert queryset_db(result) is None
    assert "IN (SELECT" in str(result.query).upper()
    assert _cascade_state.get() is None


def _root_manager() -> Manager[_CtParent]:
    return _CtParent.objects


def _root_list() -> list[object]:
    return []


def _root_wrong_table() -> models.QuerySet[_CtOther]:
    return _CtOther.objects.all()


def _root_sliced() -> models.QuerySet[_CtParent]:
    return _CtParent.objects.all()[:5]


def _root_combined_all() -> models.QuerySet[_CtParent]:
    return _CtParent.objects.all().union(_CtParent.objects.all(), all=True)


@pytest.mark.parametrize(
    ("root_factory", "match"),
    [
        pytest.param(
            _root_manager,
            "apply_cascade_permissions.*got Manager",
            id="manager",
        ),
        pytest.param(_root_list, "apply_cascade_permissions.*got list", id="list"),
        pytest.param(
            _root_wrong_table,
            "apply_cascade_permissions.*concrete table",
            id="wrong-table",
        ),
        pytest.param(_root_sliced, "apply_cascade_permissions.*sliced", id="sliced"),
        pytest.param(
            _root_combined_all,
            r"apply_cascade_permissions for CtParentType got a combined root queryset; .*"
            r"union: union\(all=True\) keeps duplicate rows",
            id="combined-duplicates",
        ),
    ],
)
def test_root_queryset_shape_rejections(root_factory: Callable[[], object], match: str) -> None:
    """The root call rejects non-querysets, wrong-model, sliced, and duplicate-keeping roots loudly.

    A sliced root cannot be ``.filter(...)``-narrowed; without the up-front
    rejection the walk would leak a raw ``TypeError`` from Django
    mid-composition instead of the fail-closed configuration error. A combined
    root is narrowed as its primary-key set
    (``test_combined_visibility_api.py::test_cascade_narrows_a_combined_root``), so only a
    combinator that set would change - a ``union(all=True)``'s duplicates - is
    refused.

    Every message names ``apply_cascade_permissions``: the shape checks are made
    by the shared visibility source boundary, but the consumer called THIS
    helper from inside their own hook, so the cascade's renderer keeps the
    attribution (and the cascade's recourse) rather than telling them about a
    function they never called.
    """
    parent_type = _register_ct_pair(None)
    with pytest.raises(ConfigurationError, match=match):
        # basedpyright: each malformed root is the hostile input under test;
        # apply_cascade_permissions types the parameter as QuerySet
        apply_cascade_permissions(parent_type, root_factory(), _INFO)  # pyright: ignore[reportArgumentType]
    assert _cascade_state.get() is None


@pytest.mark.django_db(transaction=True)
def test_values_root_is_supported_input() -> None:
    """A ``.values(...)`` root still cascades - the seal runs model-rows-off here.

    The cascade never iterates the root's rows; it composes ``.filter(...)`` onto
    them, exactly as it accepts a ``.values()`` hook RETURN. Sealing the root
    must not quietly narrow the accepted input to model rows.
    """
    with model_tables(_CtTarget, _CtParent):
        parent_type = _register_ct_pair(
            lambda _cls, qs, _info: qs.exclude(name="hidden"),
        )
        visible = _CtTarget.objects.create(name="visible")
        hidden = _CtTarget.objects.create(name="hidden")
        _CtParent.objects.create(name="keeps", target=visible)
        _CtParent.objects.create(name="drops", target=hidden)

        result = apply_cascade_permissions(
            parent_type,
            _CtParent.objects.values("name"),
            _INFO,
        )

        assert [row["name"] for row in result] == ["keeps"]
        assert _cascade_state.get() is None


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("method", ["annotate", "alias"])
def test_a_root_alias_shadowing_a_walked_edge_is_refused(method: str) -> None:
    """A ``.values()`` root's alias named like a walked edge is refused, another name is not.

    Django lets ``.values("name")`` take an alias named ``target`` and reads
    ``target__in`` as that alias, not as the foreign key.
    """
    with model_tables(_CtTarget, _CtParent):
        parent_type = _register_ct_pair(
            lambda _cls, qs, _info: qs.exclude(name="hidden"),
        )
        visible = _CtTarget.objects.create(name="visible")
        hidden = _CtTarget.objects.create(name="hidden")
        _CtParent.objects.create(name="keeps", target=visible)
        _CtParent.objects.create(name="drops", target=hidden)
        root = _CtParent.objects.values("name")
        key = models.Value(saved_pk(visible))
        shadowing = root.annotate(target=key) if method == "annotate" else root.alias(target=key)

        with pytest.raises(ConfigurationError, match="name 'target', which shadows the relation"):
            apply_cascade_permissions(parent_type, shadowing, _INFO)
        assert _cascade_state.get() is None

        named_apart = root.annotate(key=key) if method == "annotate" else root.alias(key=key)
        result = apply_cascade_permissions(parent_type, named_apart, _INFO)
        assert [row["name"] for row in result] == ["keeps"]


def test_a_shadowed_nullable_edge_is_refused_before_any_target_hook_runs() -> None:
    """An alias named like the walk's last edge, a nullable one, is refused ahead of every hook.

    ``publisher`` is walked before ``publisher_2``; both ask the one publisher type.
    """
    asked: list[object] = []

    def _recording(
        _cls: type[DjangoType],
        qs: models.QuerySet[models.Model],
        _info: object,
    ) -> models.QuerySet[models.Model]:
        asked.append(qs)
        return qs

    _make_type("ShadowPublisherType", Publisher, get_queryset=_recording)
    edition_type = _make_type("ShadowEditionType", Edition, fields=("isbn_13",))
    finalize_django_types()
    root = Edition.objects.values("isbn_13").annotate(publisher_2=models.Value(1))

    with pytest.raises(ConfigurationError, match="name 'publisher_2', which shadows the relation"):
        apply_cascade_permissions(edition_type, root, _INFO)
    assert asked == []

    _ = apply_cascade_permissions(edition_type, root, _INFO, fields=["publisher"])
    assert len(asked) == 1


@pytest.mark.django_db
def test_fields_scopes_walk() -> None:
    """``fields=["item"]`` cascades only ``item`` and leaves ``property`` alone.

    Shipped products hooks pass ``fields=None``; a live request cannot select a
    subset of cascade edges.
    """

    def _exclude_private(
        _cls: type[DjangoType],
        qs: models.QuerySet[models.Model],
        _info: object,
    ) -> models.QuerySet[models.Model]:
        return qs.filter(is_private=False)

    _make_type("FsItemType", Item, get_queryset=_exclude_private)
    _make_type("FsPropertyType", Property, get_queryset=_exclude_private)
    entry_type = _make_type("FsEntryType", Entry, primary=False)
    finalize_django_types()

    # ``survives_prop``'s property is hidden but its item is public; with
    # ``fields=["item"]`` the property edge is NOT cascaded, so the row survives.
    rows = services.seed_field_scope_split()
    keeps = rows["keeps"]
    drops_item = rows["drops_item"]
    survives_prop = rows["survives_prop"]

    result = apply_cascade_permissions(entry_type, Entry.objects.all(), _INFO, fields=["item"])
    names = set(result.values_list("value", flat=True))
    assert names == {keeps.value, survives_prop.value}
    assert keeps in result
    assert survives_prop in result
    assert drops_item not in result


def test_fields_unknown_name_raises() -> None:
    """An unknown ``fields=`` name raises ConfigurationError naming field/model/set (spec-034 Decision 9)."""
    _make_type("UnkItemType", Item)
    entry_type = _make_type("UnkEntryType", Entry, primary=False)
    finalize_django_types()

    with pytest.raises(ConfigurationError) as excinfo:
        apply_cascade_permissions(entry_type, Entry.objects.all(), _INFO, fields=["nonexistent"])
    message = str(excinfo.value)
    assert "nonexistent" in message  # the offending entry
    assert "Entry" in message  # the model
    # the cascadable set (Entry's forward FKs)
    assert "item" in message
    assert "property" in message


def test_fields_non_cascadable_name_raises() -> None:
    """A known-but-non-cascadable ``fields=`` name (M2M / reverse / scalar) raises (spec-034 Decision 9)."""
    entry_type = _make_type("NonCascItemEntryType", Entry, primary=False)
    finalize_django_types()

    # ``value`` is a real scalar field on Entry but not a cascadable forward relation.
    with pytest.raises(ConfigurationError) as excinfo:
        apply_cascade_permissions(entry_type, Entry.objects.all(), _INFO, fields=["value"])
    message = str(excinfo.value)
    assert "value" in message
    assert "Entry" in message
    assert "item" in message  # the cascadable set is named


@pytest.mark.django_db
def test_fields_valid_but_unregistered_target_accepted() -> None:
    """A cascadable edge that resolves to no registered type is accepted+skipped.

    ``item`` is cascadable, but ``Item`` has no registered ``DjangoType`` here ->
    the name validates clean and the walk contributes nothing (no raise, no
    subquery) - there is no visibility policy to apply. Consistent with
    ``fields=None``. (A registered IDENTITY-hook target is the opposite: it
    composes a subquery over every target row - see
    ``test_identity_hook_targets_compose_every_target_row``.)
    """
    entry_type = _make_type("HooklessEntryType", Entry)
    finalize_django_types()

    assert registry.get(Item) is None

    result = apply_cascade_permissions(entry_type, Entry.objects.all(), _INFO, fields=["item"])
    assert "IN (SELECT" not in str(result.query)
    assert str(result.query) == str(Entry.objects.all().query)


@pytest.mark.parametrize(
    ("make_fields", "rendered"),
    [
        pytest.param(lambda: "item", "'item'", id="str"),
        pytest.param(lambda: gettext_lazy("item"), "'item'", id="lazy-translation"),
        pytest.param(
            lambda: SimpleLazyObject(lambda: gettext_lazy("item")),
            "'item'",
            id="simple-lazy-over-lazy-translation",
        ),
        pytest.param(lambda: SimpleLazyObject(lambda: "item"), "'item'", id="simple-lazy-str"),
        pytest.param(lazy(lambda: ["item"], list), "['item']", id="lazy-list"),
        pytest.param(lambda: b"item", "b'item'", id="bytes"),
        pytest.param(lambda: bytearray(b"item"), "bytearray(b'item')", id="bytearray"),
    ],
)
def test_fields_bare_string_raises(
    make_fields: Callable[[], Iterable[str]],
    rendered: str,
) -> None:
    """A bare text atom for ``fields=`` raises before any name lookup (spec-034 Decision 9).

    Without the bare-string guard the walk would validate ``'i'``, ``'t'``,
    ``'e'``, ``'m'`` as field names and surface a misleading "'i' is not
    cascadable" - the guard names the non-string-iterable requirement and the
    bracket fix instead, byte for byte. A lazy translation string walks its text
    the same way, bytes-like values walk byte integers, and a ``SimpleLazyObject``
    is read as the object it stands for; every lazy translation ``Promise`` is
    text whatever result class it wraps, so a lazy list is refused with it.
    """
    entry_type = _make_type("BareStrEntryType", Entry, primary=False)
    finalize_django_types()

    with pytest.raises(ConfigurationError) as excinfo:
        apply_cascade_permissions(entry_type, Entry.objects.all(), _INFO, fields=make_fields())
    assert str(excinfo.value) == (
        "apply_cascade_permissions fields= must be a non-string iterable of field names, "
        f"not the bare string {rendered}; wrap it in a list (fields=[{rendered}])."
    )


def test_fields_non_iterable_raises_configuration_error() -> None:
    """``fields=1`` (a non-iterable) raises ConfigurationError, not a raw TypeError.

    ``set(1)`` would escape as ``TypeError: 'int' object is not iterable`` - harder
    for a consumer to catch consistently and silent about the field-name-iterable
    contract. The validator rethrows it as the package's typed configuration error.
    """
    entry_type = _make_type("NonIterFieldsEntryType", Entry, primary=False)
    finalize_django_types()

    with pytest.raises(ConfigurationError) as excinfo:
        # basedpyright: the non-iterable fields value is the hostile input under test;
        # apply_cascade_permissions types the parameter as Iterable[str] | None
        apply_cascade_permissions(entry_type, Entry.objects.all(), _INFO, fields=1)  # pyright: ignore[reportArgumentType]
    message = str(excinfo.value)
    assert "non-string iterable" in message
    assert "1" in message


@pytest.mark.parametrize("error", [TypeError, RuntimeError])
def test_fields_iterator_own_exception_propagates(error: type[Exception]) -> None:
    """A ``fields=`` iterator's own exception propagates; only ``iter()``'s refusal is typed.

    The generator iterates (``iter()`` accepts it), then its body raises: that is
    the consumer's code failing, never a malformed ``fields=`` shape, so the
    exception reaches the caller as raised, a ``TypeError`` included.
    """
    entry_type = _make_type("RaisingFieldsEntryType", Entry, primary=False)
    finalize_django_types()

    def names() -> Iterator[str]:
        yield "item"
        raise error("fields iterator bug")

    with pytest.raises(error, match="fields iterator bug"):
        apply_cascade_permissions(entry_type, Entry.objects.all(), _INFO, fields=names())


def test_fields_unhashable_entry_raises_configuration_error() -> None:
    """``fields=[["item"]]`` (unhashable entry) raises ConfigurationError, not a raw TypeError.

    A nested list iterates fine but is not a field-name string; the ``list``-first
    validation catches it on the string check before any ``set(...)`` hashing, so
    ``TypeError: unhashable type: 'list'`` never escapes.
    """
    entry_type = _make_type("UnhashableFieldsEntryType", Entry, primary=False)
    finalize_django_types()

    with pytest.raises(ConfigurationError) as excinfo:
        # basedpyright: the unhashable fields entry is the hostile input under test;
        # apply_cascade_permissions types the parameter as Iterable[str] | None
        apply_cascade_permissions(entry_type, Entry.objects.all(), _INFO, fields=[["item"]])  # pyright: ignore[reportArgumentType]
    message = str(excinfo.value)
    assert "field-name strings" in message
    assert "['item']" in message or '["item"]' in message


def test_fields_non_string_entry_raises_configuration_error() -> None:
    """``fields=[1]`` raises a clear "must be field-name strings" error, not a confusing name diff.

    The validator keeps only strings from the entries, so without the string check
    ``[1]`` would read as ``[]`` and cascade nothing. The check refuses it, and names the
    contract instead of calling ``1`` a (misspelled) field name.
    """
    entry_type = _make_type("NonStrFieldsEntryType", Entry, primary=False)
    finalize_django_types()

    with pytest.raises(ConfigurationError) as excinfo:
        # basedpyright: the non-str fields entry is the hostile input under test;
        # apply_cascade_permissions types the parameter as Iterable[str] | None
        apply_cascade_permissions(entry_type, Entry.objects.all(), _INFO, fields=[1])  # pyright: ignore[reportArgumentType]
    message = str(excinfo.value)
    assert "field-name strings" in message
    # Not the misleading "not cascadable" name-diff wording.
    assert "not cascadable" not in message


def test_fields_empty_list_cascades_nothing() -> None:
    """``fields=[]`` validates clean and cascades zero edges (a defined no-op).

    An empty iterable is well-formed (``set() - cascadable == set()``) and unambiguous
    (zero edges), so - unlike the bare-string case - it does *not* raise; the walk
    cascades nothing. Distinct from ``fields=None``, which cascades every qualifying
    edge (Edge cases). Supports programmatically-built edge sets that resolve empty.
    """
    _make_type(
        "EmptyItemType",
        Item,
        get_queryset=lambda _cls, qs, _info: qs.filter(is_private=False),
    )
    entry_type = _make_type("EmptyEntryType", Entry, primary=False)
    finalize_django_types()

    # ``fields=[]`` -> no raise, no subquery composed.
    result = apply_cascade_permissions(entry_type, Entry.objects.all(), _INFO, fields=[])
    assert "IN (SELECT" not in str(result.query)
    assert str(result.query) == str(Entry.objects.all().query)
    # ...distinct from ``fields=None``, which DOES cascade the ``item`` edge.
    cascaded = apply_cascade_permissions(entry_type, Entry.objects.all(), _INFO, fields=None)
    assert "IN (SELECT" in str(cascaded.query)


def test_fields_lazy_none_walks_all_edges() -> None:
    """A ``SimpleLazyObject`` over ``None`` for ``fields=`` walks every edge, like plain ``None``.

    The validator judges a proxy as the object it stands for, and ``None`` is
    the walk-all sentinel (distinct from ``[]`` above): a deferred or
    settings-derived scoping value arriving wrapped in a proxy must read as
    unset, not be refused as a non-iterable. A proxy over a list is that list.
    """
    _make_type(
        "LazyNoneItemType",
        Item,
        get_queryset=lambda _cls, qs, _info: qs.filter(is_private=False),
    )
    entry_type = _make_type("LazyNoneEntryType", Entry, primary=False)
    finalize_django_types()

    proxied_none = apply_cascade_permissions(
        entry_type,
        Entry.objects.all(),
        _INFO,
        fields=SimpleLazyObject(lambda: None),
    )
    plain_none = apply_cascade_permissions(
        entry_type,
        Entry.objects.all(),
        _INFO,
        fields=None,
    )
    assert "IN (SELECT" in str(proxied_none.query)
    assert str(proxied_none.query) == str(plain_none.query)

    proxied_list = apply_cascade_permissions(
        entry_type,
        Entry.objects.all(),
        _INFO,
        fields=SimpleLazyObject(lambda: ["item"]),
    )
    assert "IN (SELECT" in str(proxied_list.query)


@pytest.mark.django_db
def test_sync_helper_raises_syncmisuseerror_on_async_target_hook() -> None:
    """A target ``async def get_queryset`` reached from the sync walk raises SyncMisuseError.

    Coroutine closed first (no ``RuntimeWarning``); message names the target type.
    spec-034 Decision 10. The unawaited coroutine is closed by ``apply_type_visibility_sync``
    before the raise, so no "coroutine was never awaited" ``RuntimeWarning`` fires -
    the suite's ``filterwarnings = error`` policy (pytest.ini) would turn any such
    warning into a hard error, so a leaked coroutine fails this test by construction.

    The message carries the *cascade-specific* recourse: make the
    target hook sync, or scope ``fields=`` to skip the async-hooked edge. It must
    NOT reach for the Relay-surface wording, because ``aapply_cascade_permissions``
    wraps this same sync walk and cannot await an async hook either - pointing a
    cascade consumer at an "async resolver" would be a dead end.
    """
    _make_type("AsyncTargetItemType", Item, get_queryset=async_identity_hook)
    entry_type = _make_type("AsyncTargetEntryType", Entry, primary=False)
    finalize_django_types()

    with pytest.raises(SyncMisuseError) as excinfo:
        apply_cascade_permissions(entry_type, Entry.objects.all(), _INFO)
    message = str(excinfo.value)
    # Names the offending target type...
    assert "AsyncTargetItemType" in message
    # ...and the cascade recourses (sync hook / fields= skip), not the Relay wording.
    assert "fields=" in message
    assert "get_queryset sync" in message
    assert "Relay node defaults" not in message


async def test_aapply_runs_walk_off_event_loop() -> None:
    """``aapply_cascade_permissions`` runs the sync walk via ``sync_to_async`` (spec-034 Decision 10).

    Assert the walk executes and the ``ContextVar`` traversal state installed inside the
    worker (asgiref ``copy_context``) does not leak back into the awaiting task -
    ``_cascade_state.get()`` stays ``None`` in the async caller after the await.
    """
    loop_thread = threading.get_ident()
    hook_threads: list[int] = []

    def _hook(
        _cls: type[DjangoType],
        qs: models.QuerySet[models.Model],
        _info: object,
    ) -> models.QuerySet[models.Model]:
        hook_threads.append(threading.get_ident())
        return qs.filter(is_private=False)

    @sync_to_async
    def _setup() -> type[DjangoType]:
        _make_type("OffLoopItemType", Item, get_queryset=_hook)
        entry_type = _make_type("OffLoopEntryType", Entry, primary=False)
        finalize_django_types()
        return entry_type

    entry_type = await _setup()

    # Before the await the var is clean in the event-loop task.
    assert _cascade_state.get() is None
    result = await aapply_cascade_permissions(entry_type, Entry.objects.all(), _INFO)
    # The real hook ran on the worker, rather than composing the query on the loop.
    assert hook_threads
    assert all(thread != loop_thread for thread in hook_threads)
    assert "IN (SELECT" in str(result.query)
    # ...and the worker-thread traversal state did NOT leak back into the awaiting task.
    assert _cascade_state.get() is None


async def test_aapply_async_target_hook_still_raises() -> None:
    """An ``async def`` target hook raises SyncMisuseError from the async variant too (Decision 10)."""

    @sync_to_async
    def _setup() -> type[DjangoType]:
        _make_type("AAsyncTargetItemType", Item, get_queryset=async_identity_hook)
        entry_type = _make_type("AAsyncTargetEntryType", Entry, primary=False)
        finalize_django_types()
        return entry_type

    entry_type = await _setup()

    with pytest.raises(SyncMisuseError):
        await aapply_cascade_permissions(entry_type, Entry.objects.all(), _INFO)
    assert _cascade_state.get() is None


def _specimen(label: str, **fields: object) -> ScalarSpecimen:
    """Create a ``ScalarSpecimen`` row carrying only the columns a cascade pin reads."""
    return ScalarSpecimen.objects.create(
        label=label,
        occurred_on=datetime.date(2024, 1, 1),
        occurred_at=datetime.datetime(2024, 1, 1, tzinfo=datetime.timezone.utc),
        occurred_time=datetime.time(9, 0),
        external_id=uuid.uuid4(),
        **fields,
    )


def test_self_referential_cascading_hook_fails_closed() -> None:
    """A ``parent = FK('self')`` edge whose own hook cascades is a genuine recursion.

    ``apps/scalars/models.py::ScalarSpecimen.parent`` points back at its own
    model. The walk invokes the target type's hook (the same type), which
    re-enters the cascade while active - the path-rich cycle error raises
    rather than a silent depth-1 break (which would skip the parent's OWN
    parent-edge constraint: a chain whose grandparent is hidden would stay
    visible).
    """
    node_type = _make_type(
        "SelfNodeType",
        ScalarSpecimen,
        get_queryset=lambda cls, qs, info: apply_cascade_permissions(
            cls,
            qs.exclude(label="hidden"),
            info,
        ),
    )
    finalize_django_types()

    with pytest.raises(ConfigurationError) as excinfo:
        apply_cascade_permissions(node_type, ScalarSpecimen.objects.all(), _INFO)
    assert "SelfNodeType.parent -> SelfNodeType" in str(excinfo.value)
    assert _cascade_state.get() is None


@pytest.mark.django_db
def test_self_referential_fields_scoping_breaks_recursion() -> None:
    """``fields=[]`` inside the self-hook is the documented cycle-breaking recourse.

    The hook narrows its own rows and cascades nothing further, so the root
    walk's single ``parent`` constraint applies the type's direct narrowing
    without re-entering - a row whose parent is hidden drops, and the walk
    terminates cleanly.
    """
    node_type = _make_type(
        "ScopedSelfNodeType",
        ScalarSpecimen,
        get_queryset=lambda cls, qs, info: apply_cascade_permissions(
            cls,
            qs.exclude(label="hidden"),
            info,
            fields=[],
        ),
    )
    finalize_django_types()

    hidden_parent = _specimen("hidden")
    visible_parent = _specimen("visible_parent")
    keeps = _specimen("keeps", parent=visible_parent)
    _specimen("drops", parent=hidden_parent)

    # NOTE the root call walks the ``parent`` edge (its ``fields=None``); only
    # the NESTED application inside the hook is scoped to nothing.
    result = apply_cascade_permissions(node_type, ScalarSpecimen.objects.all(), _INFO)
    names = set(result.values_list("label", flat=True))
    assert "drops" not in names
    assert keeps in result
    assert _cascade_state.get() is None


@pytest.mark.django_db
def test_isnull_disjunct_only_on_nullable_edges() -> None:
    """The ``Q(<edge>=None)`` disjunct composes for nullable edges ONLY.

    ``Entry.item`` / ``Entry.property`` are non-nullable: the composed SQL
    carries the bare membership tests with no vacuous ``IS NULL`` branch. The
    nullable twin
    ``test_library_inheritance_api.py::test_nullable_lead_ticket_cycle_cascades_one_way``
    pins the disjunct's row-level effect; this pins its absence.
    """
    _make_type(
        "NnItemType",
        Item,
        get_queryset=lambda _cls, qs, _info: qs.filter(is_private=False),
    )
    entry_type = _make_type("NnEntryType", Entry, primary=False)
    finalize_django_types()

    result = apply_cascade_permissions(entry_type, Entry.objects.all(), _INFO, fields=["item"])
    sql = str(result.query)
    assert "IN (SELECT" in sql
    assert "IS NULL" not in sql


def test_two_overlapping_threads_isolate_traversal_state() -> None:
    """Two concurrent walks (one failing) never observe each other's state.

    Each thread runs a root walk whose target hook parks on a shared barrier so
    the two walks provably overlap in real time; one hook then raises. Each
    thread's outcome is its own (one composed queryset, one propagated error)
    and ``_cascade_state`` is ``None`` in both threads afterward - the
    ``ContextVar`` gives each thread its own traversal state and the token
    resets fire independently.
    """
    barrier = threading.Barrier(2, timeout=10)

    def _parking_hook(
        _cls: type[DjangoType],
        qs: models.QuerySet[models.Model],
        info: object,
    ) -> models.QuerySet[models.Model]:
        barrier.wait()  # both walks are provably in-flight together
        assert isinstance(info, SimpleNamespace)
        if read_attr(read_attr(info, "context"), "fail", False):
            raise RuntimeError("thread boom")
        return qs.exclude(name="hidden")

    _make_type("ThTargetType", _CtTarget, get_queryset=_parking_hook)
    parent_type = _make_type("ThParentType", _CtParent, primary=False)
    finalize_django_types()

    outcomes = {}

    def _run(label: str, *, fail: bool) -> None:
        info = SimpleNamespace(context=SimpleNamespace(user=None, fail=fail))
        try:
            result = apply_cascade_permissions(parent_type, _CtParent.objects.all(), info)
            outcomes[label] = ("ok", "IN (SELECT" in str(result.query))
        except RuntimeError as exc:
            outcomes[label] = ("error", str(exc))
        finally:
            outcomes[f"{label}_state"] = _cascade_state.get()

    threads = [
        threading.Thread(target=_run, args=("succeeds",), kwargs={"fail": False}),
        threading.Thread(target=_run, args=("fails",), kwargs={"fail": True}),
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=30)

    assert outcomes["succeeds"] == ("ok", True)
    assert outcomes["fails"] == ("error", "thread boom")
    # Both threads' contexts are clean - including the one that raised.
    assert outcomes["succeeds_state"] is None
    assert outcomes["fails_state"] is None


async def test_aapply_gather_restores_task_contexts() -> None:
    """Two gathered ``aapply`` calls compose independently and leak no state.

    ``sync_to_async`` is ``thread_sensitive=True``, so the two walks
    serialize on one worker thread - the pin here is task-context restoration
    (neither awaiting task observes traversal state afterward), not parallelism.
    """

    @sync_to_async
    def _setup() -> type[DjangoType]:
        _make_type(
            "GatherItemType",
            Item,
            get_queryset=lambda _cls, qs, _info: qs.filter(is_private=False),
        )
        entry_type = _make_type("GatherEntryType", Entry, primary=False)
        finalize_django_types()
        return entry_type

    entry_type = await _setup()

    async def _walk_in_its_own_task() -> tuple[models.QuerySet[models.Model], object]:
        assert _cascade_state.get() is None
        result = await aapply_cascade_permissions(entry_type, Entry.objects.all(), _INFO)
        return result, _cascade_state.get()

    first, second = await asyncio.gather(_walk_in_its_own_task(), _walk_in_its_own_task())
    assert [
        ("IN (SELECT" in str(result.query), task_state) for result, task_state in (first, second)
    ] == [(True, None), (True, None)]
    assert _cascade_state.get() is None


async def test_aapply_cancelled_mid_walk_restores_task_traversal_state() -> None:
    """Cancelling ``aapply_cascade_permissions`` mid-walk leaves the awaiting task clean.

    Asgiref before 3.14.0 restores the worker's context onto the awaiting task
    even when the await is cancelled while the worker is still mid-walk, copying
    the installed traversal frames with it; a later same-root cascade in that
    task then reads as a re-entry and raises a false cycle. The wrapper restores
    its pre-call traversal state before the cancellation propagates, so the task
    composes normally afterwards. From 3.14.0 asgiref restores only a finished
    worker's context, so no frame reaches the task and this test passes there
    even without the wrapper's restore; on the supported floor it then fails.

    The task that awaits the cascade is the one that catches the cancellation
    and cascades again: ``asyncio.wait_for`` runs a coroutine in a task of its
    own before Python 3.12, which would take the frames in its place. The hook
    holds the walk open until that task has read its state.
    """
    loop = asyncio.get_running_loop()
    mid_walk = asyncio.Event()
    release = threading.Event()

    def _hook(
        _cls: type[DjangoType],
        qs: models.QuerySet[models.Model],
        _info: object,
    ) -> models.QuerySet[models.Model]:
        loop.call_soon_threadsafe(mid_walk.set)
        release.wait(timeout=10)
        return qs.filter(is_private=False)

    @sync_to_async
    def _setup() -> type[DjangoType]:
        _make_type("CancelItemType", Item, get_queryset=_hook)
        entry_type = _make_type("CancelEntryType", Entry, primary=False)
        finalize_django_types()
        return entry_type

    entry_type = await _setup()

    async def _request() -> None:
        assert _cascade_state.get() is None
        try:
            with pytest.raises(asyncio.CancelledError):
                await aapply_cascade_permissions(entry_type, Entry.objects.all(), _INFO)
            assert _cascade_state.get() is None
        finally:
            release.set()
        result = await aapply_cascade_permissions(entry_type, Entry.objects.all(), _INFO)
        assert "IN (SELECT" in str(result.query)
        assert _cascade_state.get() is None

    request = asyncio.create_task(_request())
    await asyncio.wait_for(mid_walk.wait(), timeout=10)
    request.cancel()
    await request


# =============================================================================
# Gate-composition pins (connection / node / list pins live in their
# own files). Per spec-034 Decision 11 / 12.
# =============================================================================


def _exclude_private(
    cls: type[DjangoType],
    qs: models.QuerySet[models.Model],
    info: object,
) -> models.QuerySet[models.Model]:
    """Row-narrow ``is_private=False``, then cascade.

    Re-declared locally, matching its sibling hooks above rather than sharing one
    cross-file fixture. The hook ignores ``info`` (it narrows unconditionally), so any
    context value drives it.
    """
    return apply_cascade_permissions(cls, qs.filter(is_private=False), info)


def _gate_info(*, is_staff: bool) -> SimpleNamespace:
    """Build an ``info``-shaped stub carrying ``info.context.request`` with a ``user``.

    The gate resolves the request through ``utils/permissions.py::request_from_info``
    (``info.context.request``); ``check_name_permission`` keys on ``user.is_staff``.
    Mirrors ``tests/filters/test_sets.py::_make_info`` /
    ``tests/orders/test_sets.py::_make_info``.
    """
    request = HttpRequest()
    request.user = User(username="u", is_staff=is_staff)
    return SimpleNamespace(context=SimpleNamespace(request=request))


class _StaffOnlyCategoryFilter(FilterSet):
    """Local mirror of products ``CategoryFilter.check_name_permission`` (staff-only)."""

    class Meta:
        model = Category
        fields = {"name": ["exact"]}

    def check_name_permission(self, request: object) -> None:
        user = read_attr(request, "user", None)
        if not user or not read_attr(user, "is_staff"):
            raise GraphQLError("You must be a staff user to filter by Category name.")


class _StaffOnlyCategoryOrder(OrderSet):
    """Local mirror of products ``CategoryOrder.check_name_permission`` (staff-only).

    ``_normalize_input`` is overridden to emit the flat ``[(path, direction)]`` shape
    directly (the ``tests/orders/test_sets.py`` ``_NoneDirectionSyncOrder`` precedent)
    so the apply pipeline produces a deterministic ``order_by`` without standing up
    the ``OrderArgumentsFactory`` input class. The gate's
    active-input walk falls back to the python-attr token, so ``check_name_permission``
    still fires on a ``{"name": ...}`` input.
    """

    class Meta:
        model = Category
        fields = ["name"]

    def check_name_permission(self, request: object) -> None:
        user = read_attr(request, "user", None)
        if not user or not read_attr(user, "is_staff"):
            raise GraphQLError("You must be a staff user to order by Category name.")

    @classmethod
    @override
    def _normalize_input(cls, input_value: object) -> list[tuple[str, Ordering | None]]:
        # Mirror the active-input dict to the flat ordering tuples.
        assert is_object_dict(input_value)
        pairs: list[tuple[str, Ordering | None]] = []
        for key, direction in input_value.items():
            assert isinstance(key, str)
            assert direction is None or isinstance(direction, Ordering)
            pairs.append((key, direction))
        return pairs


class _StaffOnlyItemFilter(FilterSet):
    """Staff-only ``name`` gate on ``Item`` - the no-existence-leak pin's input gate.

    Lets the gate-denial test run over an ``Item`` queryset the cascade genuinely
    narrows (through the non-null ``category`` edge), rather than the chain-top
    ``Category`` whose direct cascade is a no-op.
    """

    class Meta:
        model = Item
        fields = {"name": ["exact"]}

    def check_name_permission(self, request: object) -> None:
        user = read_attr(request, "user", None)
        if not user or not read_attr(user, "is_staff"):
            raise GraphQLError("You must be a staff user to filter by Item name.")


def _anonymous_narrowed_categories(type_name: str) -> tuple[type, models.QuerySet[models.Model]]:
    """Return ``(type, narrowed qs)`` after the type's own anonymous ``get_queryset``."""
    category_type = _make_type(type_name, Category, get_queryset=_exclude_private)
    finalize_django_types()
    return category_type, category_type.get_queryset(Category.objects.all(), _INFO)


@pytest.mark.django_db
def test_cascade_then_filter_operates_only_on_cascade_narrowed_rows() -> None:
    """Passing filter input cannot recover a row the anonymous cascade already dropped.

    Staff ``apply_sync`` over an anonymous-narrowed queryset is not one HTTP
    actor; the consumer-visible filter+order half is
    ``test_cascade_composes_with_filter_and_order_live``.
    """
    rows = services.seed_gate_name_split()
    public, hidden = rows["public"], rows["hidden"]
    _type, narrowed = _anonymous_narrowed_categories("FgKeepCategoryType")

    passed = _StaffOnlyCategoryFilter.apply_sync(
        {"name": hidden.name},
        narrowed,
        _gate_info(is_staff=True),
    )
    assert list(passed) == []
    kept = _StaffOnlyCategoryFilter.apply_sync(
        {"name": public.name},
        narrowed,
        _gate_info(is_staff=True),
    )
    assert list(kept) == [public]


@pytest.mark.django_db
def test_cascade_then_order_arranges_only_cascade_narrowed_rows() -> None:
    """Passing order input arranges only rows the anonymous cascade left visible."""
    rows = services.seed_gate_order_split()
    alpha, beta = rows["alpha"], rows["beta"]
    _type, narrowed = _anonymous_narrowed_categories("OgKeepCategoryType")

    ordered = _StaffOnlyCategoryOrder.apply_sync(
        {"name": Ordering.ASC},
        narrowed,
        _gate_info(is_staff=True),
    )
    assert list(ordered) == [alpha, beta]


@pytest.mark.django_db
def test_gate_denial_no_existence_leak() -> None:
    """A gate denial fires on input shape alone - identical error with/without hidden rows.

    The no-existence-leak property (spec-034 Decision 11): a field denial and the
    cascade-hidden-row result are produced by independent layers, so the denial
    cannot reveal whether a hidden row exists. Two fixtures differing only in
    whether a hidden-target row exists must yield a byte-identical ``GraphQLError``
    (message and extensions). A live request mints a distinct correlation id per
    envelope, so that identity is not a wire shape; the consumer-visible denial
    is ``test_cascade_composes_with_filter_and_order_live``.

    The queryset under test is one the cascade GENUINELY narrows: ``ItemType``
    cascades through its non-null ``category`` edge to a ``CategoryType`` that hides
    private categories, so an ``Item`` under a private category is dropped by the
    cascade itself.
    """
    _make_type("LeakCategoryType", Category, get_queryset=_exclude_private)
    item_type = _make_type("LeakItemType", Item)
    finalize_django_types()

    # Fixture 1: an Item under the PRIVATE category exists -> the cascade drops it.
    rows = services.seed_gate_existence_split()
    private_cat = rows["private_cat"]
    visible = rows["visible_item"]

    with_hidden = apply_cascade_permissions(item_type, Item.objects.all(), _INFO)
    # Sanity: the cascade actually narrowed (the under-hidden Item is gone), so this
    # fixture genuinely differs from fixture 2 in row content - not just in name.
    assert sorted(with_hidden.values_list("name", flat=True)) == [visible.name]
    with pytest.raises(GraphQLError) as with_hidden_exc:
        _StaffOnlyItemFilter.apply_sync(
            {"name": visible.name},
            with_hidden,
            _gate_info(is_staff=False),
        )

    # Fixture 2: NO Item under a hidden category - delete the private chain entirely.
    Item.objects.filter(category=private_cat).delete()
    private_cat.delete()
    without_hidden = apply_cascade_permissions(item_type, Item.objects.all(), _INFO)
    assert sorted(without_hidden.values_list("name", flat=True)) == [visible.name]
    with pytest.raises(GraphQLError) as without_hidden_exc:
        _StaffOnlyItemFilter.apply_sync(
            {"name": visible.name},
            without_hidden,
            _gate_info(is_staff=False),
        )

    # Byte-identical denial: same message AND same extensions, hidden-present or not.
    assert str(with_hidden_exc.value) == str(without_hidden_exc.value)
    assert with_hidden_exc.value.extensions == without_hidden_exc.value.extensions
