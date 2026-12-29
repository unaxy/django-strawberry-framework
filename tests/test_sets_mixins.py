"""Pins for set-family mixins shared by ``FilterSet`` and ``OrderSet``.

The spec-027 / spec-028 Decision 8 permission facade lives on ``ActiveInputPermissionMixin``;
family apply pipelines stay distinct (visibility/form vs ``order_by``).

This file keeps construction and abstract-hook contracts a request cannot
express: FilterSet/OrderSet MRO, unbound-method single-sourcing, per-family
``_permission`` config, expansion-cache write/reentry gates, related-set
target bind/validate, metaclass collect/bind (including diamond tombstones),
``type_name_for`` suffix rules and empty-path ``ConfigurationError``, lazy
class-ref resolution, the one-declaration-per-relation and captured-branch
refusals, the ``Meta.fields`` and ``Meta.exclude`` gates, and the family
``_permission.traversal`` identity. Wire-visible filter/order apply, permission
denial (active field, inactive quiet, nested/flat related branches,
``iContains`` lookup gating), ``and``/``or``/``not``, list ``orderBy``, and
empty-input no-ops live in ``examples/fakeshop/test_query/test_library_api.py``,
``test_products_api.py``, ``test_scalars_filter_api.py``,
``test_list_field_api.py`` (``BranchOrderInputType``), and
``test_kanban_api.py`` (``CardOrderInputType``).
"""

import ast
import copy
import types
from collections import OrderedDict
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import NoReturn

import pytest
from apps.library import models as library_models
from apps.library.filters import BookFilter
from django.db.models import Model
from django.utils.functional import SimpleLazyObject
from django.utils.translation import gettext_lazy
from django_filters import CharFilter, Filter, NumberFilter
from typing_extensions import override

import django_strawberry_framework.filters.sets as filter_sets
import django_strawberry_framework.orders.inputs as order_inputs
import django_strawberry_framework.orders.sets as order_sets
import django_strawberry_framework.sets_mixins as sm
from django_strawberry_framework.exceptions import ConfigurationError
from django_strawberry_framework.filters import FilterSet, RelatedFilter
from django_strawberry_framework.filters.factories import FilterArgumentsFactory
from django_strawberry_framework.filters.inputs import _field_specs as _filter_specs
from django_strawberry_framework.filters.provenance import _expansion_record
from django_strawberry_framework.orders import OrderSet, RelatedOrder
from django_strawberry_framework.orders.inputs import _field_specs as _order_specs
from django_strawberry_framework.sets_mixins import (
    ActiveInputPermissionAttrs,
    ActiveInputPermissionMixin,
    ClassBasedTypeNameMixin,
    LazyRelatedClassMixin,
    RelatedSetTargetMixin,
    SetLifecycleAttrs,
    expanded_once,
    require_field_names,
    should_cache_expansion,
)
from django_strawberry_framework.utils._narrowing import is_mapping, read_attr, require
from django_strawberry_framework.utils.input_values import (
    ActiveField,
    SetInputTraversal,
    iter_active_fields,
)
from django_strawberry_framework.utils.inputs import GeneratedInputFieldSpec
from django_strawberry_framework.utils.permissions import walk_declared_relation_path
from tests._idioms import definition_raises

_SHARED_PERMISSION_METHODS = (
    "_request_from_info",
    "_active_permission_targets",
    "_run_permission_checks",
)


def _declarations(set_cls: type[object], attr: str) -> Mapping[object, object]:
    return require(read_attr(set_cls, attr), is_mapping)


def _unbound(owner: type, name: str) -> object:
    attr = read_attr(owner, name)
    return read_attr(attr, "__func__", attr)


def test_filterset_and_orderset_share_active_input_permission_mixin() -> None:
    """Both set families list the shared mixin in MRO. A request cannot observe class MRO."""
    assert ActiveInputPermissionMixin in FilterSet.__mro__
    assert ActiveInputPermissionMixin in OrderSet.__mro__


def test_permission_facade_methods_are_single_sourced_on_the_mixin() -> None:
    """Facade methods are identity-equal to the mixin, not per-family copies.

    Live HTTP fires those methods (products/library permission rows); this pin
    is the construction fact that FilterSet and OrderSet did not re-copy them.
    """
    copies = [
        (family.__name__, name)
        for name in _SHARED_PERMISSION_METHODS
        for family in (FilterSet, OrderSet)
        if _unbound(family, name) is not _unbound(ActiveInputPermissionMixin, name)
    ]
    assert copies == []


def test_permission_family_config_stays_on_each_set_class() -> None:
    """Each family's ``_permission`` names its own label, target attr and list grammar.

    Wire grammar those slots produce (``and``/``or``/``not`` vs list
    ``orderBy``) is live; this pin is the config object itself.
    """
    assert FilterSet._permission.family_label == "FilterSet"
    assert FilterSet._permission.target_attr == "filterset"
    assert FilterSet._permission.traversal.related_attr == "related_filters"
    assert FilterSet._permission.traversal.handle_top_level_list is False
    assert OrderSet._permission.family_label == "OrderSet"
    assert OrderSet._permission.target_attr == "orderset"
    assert OrderSet._permission.traversal.related_attr == "related_orders"
    assert OrderSet._permission.traversal.handle_top_level_list is True


def test_permission_fallback_path_is_the_family_remap_hook() -> None:
    """FilterSet gates a spec-less key on its head's gate path; OrderSet on the key itself.

    ``BookFilter``'s flat ``shelf__home_branch`` is an expansion of the declared
    ``ShelfFilter.home_branch`` (``field_name="branch"``) and keeps its declared
    name as its gate path, so the flat spelling reaches ``check_home_branch_permission``
    like the nested one; the generated ``shelf__code`` gates on its ORM path. A direct
    mapping spelling the head (``shelf__home_branch``) or its input attr
    (``shelf_home_branch``) gates on the same path. A key naming no head gates on itself.
    """
    assert BookFilter._permission_fallback_path("shelf__home_branch") == "shelf__home_branch"
    assert BookFilter._permission_fallback_path("shelf_home_branch") == "shelf__home_branch"
    assert BookFilter._permission_fallback_path("shelf_code") == "shelf__code"
    assert BookFilter._permission_fallback_path("i_contains") == "i_contains"
    assert FilterSet._permission_fallback_path("i_contains") == "i_contains"
    assert OrderSet._permission_fallback_path("i_contains") == "i_contains"


def test_apply_pipelines_remain_family_owned() -> None:
    """``apply_sync`` / ``apply_async`` stay distinct functions per family.

    A request sees filter vs order *behavior* (live); it cannot observe that
    the two families did not collapse onto one apply implementation.
    """
    assert _unbound(FilterSet, "apply_sync") is not _unbound(OrderSet, "apply_sync")
    assert _unbound(FilterSet, "apply_async") is not _unbound(OrderSet, "apply_async")


def test_sets_mixins_all_exports_are_complete() -> None:
    """Every public module definition is listed and every listed export resolves.

    The population is every public name bound by the module's top-level
    definitions and assignments. The AST check excludes imported names.
    """
    assert "should_cache_expansion" in sm.__all__
    unresolved = [symbol for symbol in sm.__all__ if not hasattr(sm, symbol)]
    assert unresolved == [], f"Symbols in __all__ but not in sets_mixins: {unresolved}"
    module_defined: set[str] = set()
    for node in ast.parse(Path(sm.__file__).read_text(encoding="utf-8")).body:
        if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef):
            module_defined.add(node.name)
        elif isinstance(node, ast.Assign):
            module_defined.update(t.id for t in node.targets if isinstance(t, ast.Name))
        elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
            module_defined.add(node.target.id)
    public = {name for name in module_defined if not name.startswith("_")}
    assert "require_field_names" in public
    missing = sorted(public - set(sm.__all__))
    assert not missing, f"Public symbols missing from __all__: {missing}"


def test_should_cache_expansion_gates_on_dict_and_unresolved_strings() -> None:
    """Only a class owning its related map, with no string target left, may cache its expansion.

    Expansion cache is class-creation state; a request cannot see whether a
    half-resolved related target was cached.
    """

    class _MockTarget:
        pass

    class _BaseSet:
        related_items = {}

    # Inherited related_items (not in __dict__) fails gate
    class _InheritedSet(_BaseSet):
        pass

    assert (
        should_cache_expansion(
            _InheritedSet,
            related_attr="related_items",
            target_slot="_target",
        )
        is False
    )

    # Own related_items with unresolved string target fails gate
    class _UnresolvedSet:
        related_items = {
            "rel": types.SimpleNamespace(_target="some.unresolved.String"),
        }

    assert (
        should_cache_expansion(
            _UnresolvedSet,
            related_attr="related_items",
            target_slot="_target",
        )
        is False
    )

    # Own related_items with resolved class target passes gate
    class _ResolvedSet:
        related_items = {
            "rel": types.SimpleNamespace(_target=_MockTarget),
        }

    assert (
        should_cache_expansion(
            _ResolvedSet,
            related_attr="related_items",
            target_slot="_target",
        )
        is True
    )


def test_class_based_type_name_mixin() -> None:
    """A subclass's suffixes shape its names; a path with no word characters is refused.

    Shipped root names are live (``BranchFilterInputType``,
    ``BranchOrderInputType``, ``CardOrderInputType``). Custom suffixes and a
    field path with no word characters never reach a schema.
    """

    class _SampleSet(ClassBasedTypeNameMixin):
        _root_type_suffix = "RootType"
        _field_type_suffix = "FieldType"

    assert _SampleSet.type_name_for() == "_SampleSetRootType"
    assert _SampleSet.type_name_for("author__name") == "_SampleSetAuthorNameFieldType"
    assert _SampleSet.type_name_for("book_title") == "_SampleSetBookTitleFieldType"

    with pytest.raises(ConfigurationError, match="contains no word characters"):
        _SampleSet.type_name_for("")

    with pytest.raises(ConfigurationError, match="contains no word characters"):
        _SampleSet.type_name_for("__")


class _ModuleScopedTargetClass:
    pass


class _BoundScope:
    pass


def test_lazy_related_class_mixin() -> None:
    """Resolve classes, zero-argument factories, and absolute and relative import paths.

    The shipped sets resolve their import paths during schema setup.
    This test exercises the raw resolver before family validation.
    """
    mixin = LazyRelatedClassMixin()
    # Class object passed through
    assert mixin.resolve_lazy_class(_ModuleScopedTargetClass, None) is _ModuleScopedTargetClass

    # Callable factory invoked
    assert (
        mixin.resolve_lazy_class(lambda: _ModuleScopedTargetClass, None)
        is _ModuleScopedTargetClass
    )

    # Absolute import string resolved
    resolved = mixin.resolve_lazy_class("django.db.models.Model", None)

    assert resolved is Model

    # Relative import string with bound_class
    resolved_local = mixin.resolve_lazy_class("_ModuleScopedTargetClass", _BoundScope)
    assert resolved_local is _ModuleScopedTargetClass

    # Failing import without bound_class raises ImportError
    with pytest.raises(ImportError):
        mixin.resolve_lazy_class("NonExistentDottedPathClass", None)


def test_related_set_target_mixin() -> None:
    """The first owner bind holds, and a read resolves the target ``_set_target`` last stored.

    Bind/lazy machinery has no wire shape. The type gate is pinned by
    ``test_related_set_target_mixin_gates_resolved_targets_at_the_seam``, the
    families' hooks by ``test_both_families_supply_their_own_family_class``.
    """

    class _TargetStub:
        pass

    class _AlternativeStub:
        pass

    class _RelatedItem(RelatedSetTargetMixin[object]):
        _target_attr = "_target"
        _owner_attr = "bound_owner"
        # The slot ``_bind_owner`` fills under ``_owner_attr``; a bare annotation creates no
        # attribute, so the first bind still finds it unset.
        bound_owner: object

        def __init__(self, target: object) -> None:
            self._target = target

        @override
        def _validate_target(self, resolved: object) -> type[object]:
            """Permissive gate -- this test pins the bind/lazy machinery, not the gate."""
            assert isinstance(resolved, type)
            return resolved

    class _OwnerOne(OrderSet):
        pass

    class _OwnerTwo(OrderSet):
        pass

    item = _RelatedItem(_TargetStub)
    # First bind records owner
    item._bind_owner(_OwnerOne)
    assert item.bound_owner is _OwnerOne

    # Second bind is idempotent no-op
    item._bind_owner(_OwnerTwo)
    assert item.bound_owner is _OwnerOne

    # Resolved target returns resolved class
    assert item._resolved_target() is _TargetStub

    # _set_target updates target slot
    item._set_target(_AlternativeStub)
    assert item._resolved_target() is _AlternativeStub


def test_related_set_target_mixin_hook_is_abstract_without_a_family_class() -> None:
    """The base ``_family_class`` fails loud: a hookless subclass cannot read targets.

    The resolution seam is the one site every consumer's resolved target flows
    through (the input build's BFS enqueue reads the family property, which resolves
    through ``_resolved_target``), so the family TYPE gate reads the hook
    there: a future set family that forgets to supply it fails at first
    resolved read instead of silently accepting any target.
    """

    class _Hookless(RelatedSetTargetMixin[object]):
        _target_attr = "_target"
        _owner_attr = "bound_owner"

        def __init__(self, target: object) -> None:
            self._target = target

    with pytest.raises(NotImplementedError, match="_family_class"):
        _Hookless(object())._resolved_target()


def test_related_set_target_mixin_gates_resolved_targets_at_the_seam() -> None:
    """A family-supplied validator fires from ``_resolved_target`` for every distinct value.

    Gate protection does not depend on a family property getter re-declaring
    the check inline. A hostile resolved target is rejected at the shared
    seam, and the ``None`` placeholder passes through without consulting the
    validator.
    """

    class _FamilyTarget:
        pass

    validated: list[object] = []

    class _FutureFamily(RelatedSetTargetMixin[_FamilyTarget]):
        _target_attr = "_target"
        _owner_attr = "bound_owner"

        def __init__(self, target: object) -> None:
            self._target = target

        @override
        def _validate_target(self, resolved: object) -> type[_FamilyTarget]:
            validated.append(resolved)
            if not (isinstance(resolved, type) and issubclass(resolved, _FamilyTarget)):
                raise ConfigurationError(f"not a _FamilyTarget subclass: {resolved!r}")
            return resolved

    class _Hostile:
        pass

    assert _FutureFamily(_FamilyTarget)._resolved_target() is _FamilyTarget

    with pytest.raises(ConfigurationError, match="not a _FamilyTarget subclass"):
        _FutureFamily(_Hostile)._resolved_target()

    # The ``None`` placeholder skips the gate entirely (validator never sees it).
    assert _FutureFamily(None)._resolved_target() is None
    assert validated == [_FamilyTarget, _Hostile]


class _GateTarget:
    pass


class _GateOther:
    pass


class _GateHostile:
    pass


def _gate_counting_family(
    validations: list[object],
) -> Callable[[object], RelatedSetTargetMixin[object]]:
    """A related-set family recording every target its gate validates, refusing ``_GateHostile``."""

    class _GateCounting(RelatedSetTargetMixin[object]):
        _target_attr = "_target"
        _owner_attr = "bound_owner"

        def __init__(self, target: object) -> None:
            self._target = target

        @override
        def _validate_target(self, resolved: object) -> type[object]:
            validations.append(resolved)
            if resolved is _GateHostile:
                raise ConfigurationError("gate hostile")
            assert isinstance(resolved, type)
            return resolved

    return _GateCounting


def test_resolved_target_reuses_successful_validation() -> None:
    """Warm reads and deep copies reuse a success, while a substituted target is checked once."""
    validations: list[object] = []
    resolutions: list[None] = []

    def target() -> type[_GateTarget]:
        resolutions.append(None)
        return _GateTarget

    item = _gate_counting_family(validations)(target)
    assert item._resolved_target() is _GateTarget
    assert item._resolved_target() is _GateTarget
    replica = copy.deepcopy(item)
    assert replica._resolved_target() is _GateTarget
    assert resolutions == [None]
    assert validations == [_GateTarget]

    replica._set_target(_GateOther)
    assert replica._resolved_target() is _GateOther
    assert replica._resolved_target() is _GateOther
    assert item._resolved_target() is _GateTarget
    assert validations == [_GateTarget, _GateOther]


def test_resolved_target_validates_a_refused_substitution_again_on_every_read() -> None:
    """A substituted target the gate refuses is never cached: each read validates and refuses it."""
    validations: list[object] = []
    item = _gate_counting_family(validations)(_GateTarget)
    assert item._resolved_target() is _GateTarget
    replica = copy.deepcopy(item)
    replica._set_target(_GateHostile)

    with pytest.raises(ConfigurationError) as first:
        replica._resolved_target()
    with pytest.raises(ConfigurationError) as second:
        replica._resolved_target()

    assert (first.type, str(first.value)) == (ConfigurationError, "gate hostile")
    assert (second.type, str(second.value)) == (ConfigurationError, "gate hostile")
    assert validations == [_GateTarget, _GateHostile, _GateHostile]


def test_both_families_supply_their_own_family_class() -> None:
    """The shipped families override the hook (a deleted override fails this pin).

    Identity of the override vs the mixin's abstract ``NotImplementedError``.
    A request never sees a hookless ``RelatedFilter``.
    """
    mixin_hook = _unbound(RelatedSetTargetMixin, "_family_class")
    assert _unbound(RelatedFilter, "_family_class") is not mixin_hook
    assert _unbound(RelatedOrder, "_family_class") is not mixin_hook


#: One row per set family: its set base, its declaration class, and the attribute its map is under.
_FAMILIES = pytest.mark.parametrize(
    ("set_base", "declaration", "collection_attr"),
    [(FilterSet, RelatedFilter, "related_filters"), (OrderSet, RelatedOrder, "related_orders")],
    ids=["filter", "order"],
)


@_FAMILIES
def test_collect_related_declarations(
    set_base: type[object],
    declaration: Callable[..., RelatedSetTargetMixin[object]],
    collection_attr: str,
) -> None:
    """A set keeps inherited entries, applies overrides and removes a tombstoned entry.

    An override keeps the inherited name's place, and an inherited declaration its first owner.
    """
    alpha, beta, gamma, delta, own_beta = (
        declaration("unresolved.Target", field_name=name)
        for name in (
            "alpha",
            "beta",
            "gamma",
            "delta",
            "beta",
        )
    )
    base = type("_Base", (set_base,), {"alpha": alpha, "beta": beta, "gamma": gamma})
    middle = type("_Middle", (base,), {})
    child = type("_Child", (middle,), {"delta": delta, "beta": own_beta, "alpha": None})

    collected = _declarations(child, collection_attr)

    expected = [("beta", own_beta), ("gamma", gamma), ("delta", delta)]
    assert (type(collected), list(collected.items())) == (OrderedDict, expected)
    owner_attr = gamma._owner_attr
    assert read_attr(gamma, owner_attr) is base
    assert read_attr(own_beta, owner_attr) is child


def test_expanded_once() -> None:
    """Expansion returns a cached value, guards a cold build and delegates reentry."""

    class _ProbeSet:
        # The slot ``cache_attr`` names; a bare annotation adds nothing to ``__dict__``.
        _cache: dict[str, bool]

    # If cached, returns cached without calling build
    _ProbeSet._cache = {"cached": True}
    res = expanded_once(
        _ProbeSet,
        cache_attr="_cache",
        guard_attr="_guard",
        build=lambda: {"cached": False},
    )
    assert res == {"cached": True}

    # If not cached, executes build under guard
    class _UncachedSet:
        pass

    def _build_fn() -> dict[str, bool]:
        assert getattr(_UncachedSet, "_guard", False) is True
        return {"built": True}

    res2 = expanded_once(
        _UncachedSet,
        cache_attr="_cache",
        guard_attr="_guard",
        build=_build_fn,
    )
    assert res2 == {"built": True}
    assert getattr(_UncachedSet, "_guard", False) is False

    # Reentry fallback when mid-expansion
    class _CycleSet:
        _guard = True

    res3 = expanded_once(
        _CycleSet,
        cache_attr="_cache",
        guard_attr="_guard",
        build=lambda: {"never": True},
        on_reentry=lambda: {"fallback": True},
    )
    assert res3 == {"fallback": True}


def test_set_lifecycle_attrs() -> None:
    """``SetLifecycleAttrs.binding_attrs`` concatenates owner/cache/guard/extra.

    Attr-name descriptor consumed by ``registry.clear()``. No wire shape.
    """
    lifecycle = SetLifecycleAttrs(
        owner="_owner",
        cache="_cache",
        guard="_guard",
        extra=("_extra1", "_extra2"),
    )
    assert lifecycle.owner == "_owner"
    assert lifecycle.cache == "_cache"
    assert lifecycle.guard == "_guard"
    assert lifecycle.extra == ("_extra1", "_extra2")
    assert lifecycle.binding_attrs == (
        "_owner",
        "_cache",
        "_guard",
        "_extra1",
        "_extra2",
    )


def test_active_input_permission_mixin_hooks() -> None:
    """Default family hooks are no-ops; inactive input does not raise.

    Empty ``filter: {}`` / ``orderBy: []`` no-ops are live
    (``test_library_branches_empty_filter_input_is_noop_over_http``,
    ``test_library_branches_order_empty_list_and_null_direction_no_op``).
    This pin is that the mixin hooks exist as overridable no-ops.
    """

    class _ProbePermissionSet(ActiveInputPermissionMixin):
        _permission = ActiveInputPermissionAttrs(
            family_label="Probe",
            target_attr="probe",
            traversal=SetInputTraversal(
                related_attr="related_probe",
                field_specs={},
            ),
        )

    # Hooks execute cleanly as no-ops
    assert _ProbePermissionSet._permission_fields(None) == []
    _ProbePermissionSet._check_permission_depth(0)
    _ProbePermissionSet._run_logic_permission_checks(
        None,
        None,
        _fired={},
        _bare=_ProbePermissionSet(),
        _depth=0,
    )

    # _run_permission_checks short-circuits on inactive input value
    _ProbePermissionSet._run_permission_checks(None, None)


def test_lazy_related_class_mixin_fallback_and_non_class_types() -> None:
    """Non-class values pass through; an unresolvable relative string raises ImportError."""

    class _Scope:
        pass

    mixin = LazyRelatedClassMixin()

    # Non-callable non-string returned as-is
    sentinel = 12345
    assert mixin.resolve_lazy_class(sentinel, None) == sentinel

    # Unresolvable relative import with bound_class raises ImportError
    with pytest.raises(ImportError):
        mixin.resolve_lazy_class("NonExistentSiblingClass12345", _Scope)


def test_expanded_once_resets_guard_on_exception() -> None:
    """``expanded_once`` clears the reentry guard in ``finally`` after ``build`` raises."""

    class _ErrorSet:
        _guard = False

    def _failing_build() -> NoReturn:
        assert _ErrorSet._guard is True
        raise RuntimeError("simulated expansion error")

    with pytest.raises(RuntimeError, match="simulated expansion error"):
        expanded_once(
            _ErrorSet,
            cache_attr="_cache",
            guard_attr="_guard",
            build=_failing_build,
        )

    # Guard is reset via finally block
    assert _ErrorSet._guard is False


@_FAMILIES
def test_collect_related_declarations_diamond_tombstone(
    set_base: type[object],
    declaration: Callable[..., RelatedSetTargetMixin[object]],
    collection_attr: str,
) -> None:
    """An earlier base's class-level tombstone removes a later base's related declaration.

    Diamond MRO at metaclass collect time. No GraphQL spelling.
    """
    root = type("_Root", (set_base,), {})
    left = type("_Left", (root,), {"shared_rel": "tombstone_attribute"})
    right = type("_Right", (root,), {"shared_rel": declaration("unresolved.Target")})

    assert "shared_rel" in _declarations(right, collection_attr)
    assert not _declarations(type("_Diamond", (left, right), {}), collection_attr)


@_FAMILIES
def test_collect_related_declarations_tombstone_on_a_bases_ancestor(
    set_base: type[object],
    declaration: Callable[..., RelatedSetTargetMixin[object]],
    collection_attr: str,
) -> None:
    """A tombstone an earlier base inherits from its own ancestor still removes the declaration."""
    ancestor = type("_TombstoneAncestor", (), {"shared_rel": "tombstone_attribute"})
    left = type("_Left", (ancestor, set_base), {})
    right = type("_Right", (set_base,), {"shared_rel": declaration("unresolved.Target")})

    assert not _declarations(type("_Diamond", (left, right), {}), collection_attr)


@_FAMILIES
def test_collect_related_declarations_keeps_a_redeclaration_nearer_than_a_shared_tombstone(
    set_base: type[object],
    declaration: Callable[..., RelatedSetTargetMixin[object]],
    collection_attr: str,
) -> None:
    """A tombstone both bases inherit is farther in the MRO than the base redeclaring the name."""
    shared = type("_SharedAncestor", (), {"shared_rel": None})
    rel = declaration("unresolved.Target")
    left = type("_Left", (shared, set_base), {})
    right = type("_Right", (shared, set_base), {"shared_rel": rel})
    diamond = type("_Diamond", (left, right), {})

    assert _declarations(diamond, collection_attr) == {"shared_rel": rel}


def test_a_plain_filter_on_an_earlier_base_shadows_a_later_related_filter() -> None:
    """The nearest declaration of a name decides, a non-related one included."""

    class _Plain(FilterSet):
        shared_rel = CharFilter()

    class _Related(FilterSet):
        shared_rel = RelatedFilter("unresolved.Target")

    combined = type("_Combined", (_Plain, _Related), {})

    assert not _declarations(combined, "related_filters")
    declared = _declarations(combined, "declared_filters")
    assert declared == {"shared_rel": _Plain.declared_filters["shared_rel"]}


def test_active_input_permission_mixin_field_paths_and_branches() -> None:
    """Mixin walkers return active leaf paths and related branches on throwaway types.

    Nested/flat permission firing is live
    (``test_products_items_related_category_name_permission_fires_for_anonymous``,
    ``test_order_check_permission_denies_active_related_branch``). This pin is
    the walker return values themselves.
    """

    class _OtherSet(OrderSet):
        pass

    @dataclass
    class _ChildInput:
        sub_field: str = "val"

    @dataclass
    class _ParentInput:
        title: str = "hello"
        child: _ChildInput | None = None

    class _ChildSet(ActiveInputPermissionMixin):
        _permission = ActiveInputPermissionAttrs(
            family_label="ChildSet",
            target_attr="childset",
            traversal=SetInputTraversal(
                related_attr="related_children",
                # Keyed by ANOTHER set class: the class-keyed lookup finds no spec for this one.
                field_specs={
                    (_OtherSet, "sub_field"): GeneratedInputFieldSpec(
                        "sub_field",
                        "sub_field",
                        "sub_field",
                    ),
                },
            ),
        )

    class _ParentSet(ActiveInputPermissionMixin):
        related_children = {
            "child": types.SimpleNamespace(
                _resolved_target=lambda: _ChildSet,
                _target=_ChildSet,
            ),
        }
        _permission = ActiveInputPermissionAttrs(
            family_label="ParentSet",
            target_attr="childset",
            traversal=SetInputTraversal(
                related_attr="related_children",
                # Keyed by ANOTHER set class: the class-keyed lookup finds no spec for this one.
                field_specs={
                    (_OtherSet, "title"): GeneratedInputFieldSpec("title", "title", "title"),
                },
            ),
        )

    parent_input = _ParentInput(title="custom_title", child=_ChildInput(sub_field="sub"))

    # The active leaf source paths, then each active branch: its gate, its declaration and
    # the child inputs the walk recurses into (the branch's value, by default).
    paths, branches = _ParentSet._active_permission_targets(
        iter_active_fields(_ParentSet, parent_input, _ParentSet._permission.traversal) or (),
    )
    assert paths == ["title"]
    child = _ParentSet.related_children["child"]
    assert branches == [("child", child, (_ChildInput(sub_field="sub"),))]


def test_family_input_traversal_is_derived_from_the_permission_config() -> None:
    """The family's ``_permission.traversal`` carries its grammar and field specs.

    ``and``/``or``/``not`` and list ``orderBy`` are live; ``field_specs is``
    identity is not.
    """
    filter_traversal = FilterSet._permission.traversal
    assert isinstance(filter_traversal, SetInputTraversal)
    assert filter_traversal.related_attr == "related_filters"
    assert filter_traversal.logic_keys == frozenset({"and_", "or_", "not_"})
    assert filter_traversal.handle_top_level_list is False
    assert filter_traversal.field_specs is _filter_specs

    order_traversal = OrderSet._permission.traversal
    assert order_traversal.related_attr == "related_orders"
    assert order_traversal.logic_keys == frozenset()
    assert order_traversal.handle_top_level_list is True
    assert order_traversal.field_specs is _order_specs


class _ReadOnceShelfOrder(OrderSet):
    class Meta:
        model = library_models.Shelf
        fields = ["code"]


class _ReadOnceBookOrder(OrderSet):
    shelf = RelatedOrder(_ReadOnceShelfOrder, field_name="shelf")

    class Meta:
        model = library_models.Book
        fields = ["title"]


def test_order_normalizer_consumes_the_family_permission_traversal(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """``normalize_input_value`` drives ``iter_active_fields`` with ``cls._permission.traversal``.

    Monkeypatch of the helper; a request cannot observe which config object
    was passed. Order apply itself is live.
    """
    captured: dict[str, SetInputTraversal] = {}

    def _spy(
        _set_cls: type[object],
        _input_value: object,
        config: SetInputTraversal,
    ) -> list[object]:
        captured["config"] = config
        return []

    monkeypatch.setattr(order_sets, "iter_active_fields", _spy)

    spec_a = GeneratedInputFieldSpec("a", "a", "a")

    class _StubFamily(OrderSet):
        _permission = ActiveInputPermissionAttrs(
            family_label="StubFamily",
            target_attr="stubset",
            traversal=SetInputTraversal(
                related_attr="related_stub",
                field_specs={(OrderSet, "a"): spec_a},
                logic_keys=frozenset({"custom_op"}),
                handle_top_level_list=True,
            ),
        )

    assert order_inputs.normalize_input_value(_StubFamily, None) == []
    config = captured["config"]
    assert config.related_attr == "related_stub"
    assert config.handle_top_level_list is True
    assert config.field_specs == {(OrderSet, "a"): spec_a}
    assert config.logic_keys == frozenset({"custom_op"})


@pytest.mark.parametrize(
    ("order_input", "levels"),
    [
        ([{"title": "ASC"}], ["_ReadOnceBookOrder"]),
        (
            [{"title": "ASC"}, {"shelf": {"code": "ASC"}}],
            ["_ReadOnceBookOrder", "_ReadOnceShelfOrder"],
        ),
    ],
)
def test_the_order_gates_read_each_input_level_once(
    monkeypatch: pytest.MonkeyPatch,
    order_input: list[dict[str, object]],
    levels: list[str],
) -> None:
    """With its field specs built, the permission pass walks each input level once.

    A request cannot observe how often its input is walked.
    """
    _ReadOnceBookOrder._run_permission_checks(order_input, None)
    reads: list[str] = []

    def _spy(
        set_cls: type[object],
        input_value: object,
        config: SetInputTraversal,
    ) -> list[ActiveField] | None:
        reads.append(set_cls.__name__)
        return iter_active_fields(set_cls, input_value, config)

    monkeypatch.setattr(sm, "iter_active_fields", _spy)
    monkeypatch.setattr(order_sets, "iter_active_fields", _spy)
    _ReadOnceBookOrder._run_permission_checks(order_input, None)
    assert reads == levels


def test_filter_normalizer_consumes_the_family_permission_traversal(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """``FilterSet._normalize_input`` classifies through the derived config.

    The filter-side twin of
    ``test_order_normalizer_consumes_the_family_permission_traversal``: the
    normalizer drives ``iter_active_fields`` with ``cls._permission.traversal``, so
    the grammar the apply path reads is the one ``_permission`` declares.
    """
    captured = {}

    def _spy(
        _set_cls: type[object],
        _input_value: object,
        config: SetInputTraversal,
    ) -> list[object]:
        captured["config"] = config
        return []

    monkeypatch.setattr(filter_sets, "iter_active_fields", _spy)

    assert FilterSet._normalize_input({"title": "anything"}) == {}
    assert captured["config"] == FilterSet._permission.traversal


def test_re_readable_gate_message_names_the_receipt_and_the_contract() -> None:
    """The rejection names the offending class, the received type, and what IS accepted."""

    class _Probe:
        pass

    with pytest.raises(ConfigurationError) as excinfo:
        require_field_names(
            _Probe,
            (name for name in ["code"]),
            subject="OrderSet",
            accepted="'__all__' or a re-readable collection of field names",
        )
    message = str(excinfo.value)
    assert "OrderSet" in message
    assert "Meta.fields" in message
    assert "generator" in message
    assert "re-readable collection of field names" in message
    assert "not a one-shot iterator or generator" in message


def test_two_related_filters_on_one_relation_are_refused() -> None:
    """Two branches with one ``field_name`` raise at class creation, naming both and the relation.

    The flat spellings of a branch (a flat filter leaf, an order term, a flat-path
    gate) carry only its ORM path, so a second declaration on the relation would
    leave them reading the other branch's visibility, ``queryset=`` and gate.
    """
    with pytest.raises(ConfigurationError) as excinfo:

        @definition_raises
        class _Owner(FilterSet):
            visible_shelf = RelatedFilter(FilterSet, field_name="shelf")
            any_shelf = RelatedFilter(FilterSet, field_name="shelf")

    message = str(excinfo.value)
    assert "_Owner" in message
    assert "RelatedFilters 'visible_shelf' and 'any_shelf'" in message
    assert "the relation 'shelf'" in message


@pytest.mark.parametrize("first_path", ["venue", "venue__lendingdesk"])
@pytest.mark.parametrize("flat", [True, False], ids=["flat", "nested"])
def test_related_filters_on_one_resolved_descendant_relation_are_refused(
    first_path: str,
    *,
    flat: bool,
) -> None:
    """Distinct declarations claiming one descendant path fail at expansion, without row reads.

    A callable target stays lazy during class creation. Both declarations reach
    the same ``SelfServeDesk`` relation once their targets resolve, so the
    duplicate-relation refusal names both and the effective path.
    """
    calls: list[None] = []

    class _Kiosk(FilterSet):
        class Meta:
            model = library_models.SelfServeDesk
            fields = {"kiosk_code": ["exact"]}

    def target() -> type[FilterSet]:
        calls.append(None)
        return _Kiosk

    class _Tickets(FilterSet):
        first = RelatedFilter(target, field_name=first_path, flat=flat)
        second = RelatedFilter(
            target,
            field_name="venue__lendingdesk__selfservedesk",
            flat=flat,
        )

        class Meta:
            model = library_models.RepairTicket
            fields = []

    assert not calls
    with pytest.raises(ConfigurationError) as excinfo:
        _Tickets.get_filters()

    assert str(excinfo.value) == (
        f"{_Tickets.__qualname__}: RelatedFilters 'first' and 'second' both declare the "
        "relation 'venue__lendingdesk__selfservedesk'. A set declares each relation once, "
        "since its flat leaves, order terms and permission gates read a relation path as "
        "the one declaration on it; keep one of them."
    )


#: The relation of ``RepairTicket`` to its venue, then that path continued down the parent links.
_VENUE = "venue"
_DESK = "venue__lendingdesk"
_KIOSK = "venue__lendingdesk__selfservedesk"

#: One branch: its relation, then its target set's model and ``Meta.fields`` names.
_Branch = tuple[str, type[Model], list[str]]

_VENUE_BRANCH: _Branch = (_VENUE, library_models.Venue, ["name"])
_VENUE_TO_DESK: _Branch = (_VENUE, library_models.LendingDesk, ["window_count"])
_VENUE_TO_KIOSK: _Branch = (_VENUE, library_models.SelfServeDesk, ["kiosk_code"])
_VENUE_TO_FAULTS: _Branch = (_VENUE, library_models.SelfServeDesk, ["faults__note"])
_DESK_BRANCH: _Branch = (_DESK, library_models.LendingDesk, ["window_count"])
_DESK_INTO_KIOSK: _Branch = (_DESK, library_models.LendingDesk, ["selfservedesk__kiosk_code"])
_DESK_TO_KIOSK: _Branch = (_DESK, library_models.SelfServeDesk, ["kiosk_code"])
_KIOSK_BRANCH: _Branch = (_KIOSK, library_models.SelfServeDesk, ["kiosk_code"])
_FAULTS_BRANCH: _Branch = (f"{_KIOSK}__faults", library_models.KioskFault, ["note"])
_DESK_TO_KIOSK_KEY: _Branch = (_DESK, library_models.SelfServeDesk, ["pk"])
_DESK_PARENT: _Branch = (f"{_DESK}__venue_ptr", library_models.Venue, ["name"])
_DESK_KEY: _Branch = (f"{_DESK}__pk", library_models.Venue, ["name"])
_FAULT_VENUE_KEY: _Branch = ("kiosk", library_models.Venue, ["pk"])
_FAULT_DESK_KEY: _Branch = ("kiosk", library_models.LendingDesk, ["pk"])
_FAULT_DESK: _Branch = ("kiosk__lendingdesk_ptr", library_models.LendingDesk, ["window_count"])
_FAULT_VENUE: _Branch = ("kiosk__venue_ptr", library_models.Venue, ["name"])
_SHELF_BRANCH: _Branch = ("shelf", library_models.Shelf, ["code"])
_SHELF_COLUMN: _Branch = ("shelf_id", library_models.Shelf, ["code"])
_SHELF_INTO_BRANCH_COLUMN: _Branch = ("shelf", library_models.Shelf, ["branch_id"])
_SHELF_BRANCH_BRANCH: _Branch = ("shelf__branch", library_models.Branch, ["name"])


def _filter_set(target: type[Model], names: list[str]) -> type[FilterSet]:
    """Build a filter set over ``target`` with an exact lookup on each of ``names``.

    ``["pk"]`` is one declared filter, since ``Meta.fields`` refuses the alias.
    """
    if names == ["pk"]:

        class _Keyed(FilterSet):
            key = NumberFilter(field_name="pk")

            class Meta:
                model = target
                fields = []

        return _Keyed

    class _Target(FilterSet):
        class Meta:
            model = target
            fields = {name: ["exact"] for name in names}

    return _Target


def _order_set(target: type[Model], names: list[str]) -> type[OrderSet]:
    """Build an order set over ``target`` publishing ``names``."""

    class _Target(OrderSet):
        class Meta:
            model = target
            fields = names

    return _Target


def _filter_pair(owner: type[Model], one: _Branch, two: _Branch) -> type[FilterSet]:
    """Expand a filter set over ``owner`` declaring ``one`` as ``first``, ``two`` as ``second``."""

    class _Owner(FilterSet):
        first = RelatedFilter(_filter_set(one[1], one[2]), field_name=one[0])
        second = RelatedFilter(_filter_set(two[1], two[2]), field_name=two[0])

        class Meta:
            model = owner
            fields = []

    _ = _Owner.get_filters()
    return _Owner


def _order_pair(owner: type[Model], one: _Branch, two: _Branch) -> type[OrderSet]:
    """Expand an order set over ``owner`` declaring ``one`` as ``first``, ``two`` as ``second``."""

    class _Owner(OrderSet):
        first = RelatedOrder(_order_set(one[1], one[2]), field_name=one[0])
        second = RelatedOrder(_order_set(two[1], two[2]), field_name=two[0])

        class Meta:
            model = owner
            fields = []

    _ = _Owner.get_fields()
    return _Owner


#: What expands a pair of branches on one set, per family.
_ExpandPair = Callable[[type[Model], _Branch, _Branch], type[FilterSet] | type[OrderSet]]

_both_families = pytest.mark.parametrize(
    "expand",
    [_filter_pair, _order_pair],
    ids=["filters", "orders"],
)
_either_order = pytest.mark.parametrize("swapped", [False, True], ids=["as-listed", "swapped"])


@_both_families
@pytest.mark.parametrize(
    ("owner", "branches", "relation"),
    [
        pytest.param(
            library_models.RepairTicket,
            (_VENUE_TO_KIOSK, _KIOSK_BRANCH),
            _KIOSK,
            id="continued-onto-declared",
        ),
        pytest.param(
            library_models.RepairTicket,
            (_VENUE_TO_DESK, _DESK_TO_KIOSK),
            _DESK,
            id="continued-onto-a-continuing-one",
        ),
        pytest.param(
            library_models.RepairTicket,
            (_VENUE_TO_KIOSK, _DESK_TO_KIOSK),
            _KIOSK,
            id="both-continued",
        ),
        pytest.param(
            library_models.Book,
            (_SHELF_BRANCH, _SHELF_COLUMN),
            "shelf",
            id="named-by-its-column",
        ),
    ],
)
@_either_order
def test_two_branches_answering_for_one_relation_are_refused(
    expand: _ExpandPair,
    owner: type[Model],
    branches: tuple[_Branch, _Branch],
    relation: str,
    *,
    swapped: bool,
) -> None:
    """Both families refuse two branches the relation-path walk matches on one relation.

    A branch answers for its ``field_name`` and, into a set over a multi-table descendant,
    for that path continued down the parent links; a relation's column names the relation.
    The declaration order never decides which branch a path reads.
    """
    one, two = reversed(branches) if swapped else branches
    with pytest.raises(ConfigurationError) as excinfo:
        _ = expand(owner, one, two)
    assert (
        f"'first' and 'second' both declare the relation {relation!r}. A set declares each "
        "relation once"
    ) in str(excinfo.value)


@_both_families
@pytest.mark.parametrize(
    ("owner", "branches", "refusal"),
    [
        pytest.param(
            library_models.RepairTicket,
            (_DESK_INTO_KIOSK, _VENUE_TO_KIOSK),
            f"declares the relation {_KIOSK!r}, which continues the relation {_DESK!r} of "
            "{taken!r} into 'selfservedesk', a path the target",
            id="by-a-continued-branch",
        ),
        pytest.param(
            library_models.Book,
            (_SHELF_INTO_BRANCH_COLUMN, _SHELF_BRANCH_BRANCH),
            "declares the relation 'shelf__branch', which continues the relation 'shelf' of "
            "{taken!r} into 'branch', a path the target",
            id="through-a-relation-column",
        ),
        pytest.param(
            library_models.RepairTicket,
            (_DESK_TO_KIOSK_KEY, _DESK_PARENT),
            f"declares the relation '{_DESK}__venue_ptr', which continues the relation {_DESK!r} "
            "of {taken!r} into 'venue_ptr', a path the target",
            id="through-the-key-of-a-descendants-set",
        ),
        pytest.param(
            library_models.KioskFault,
            (_FAULT_VENUE_KEY, _FAULT_DESK),
            "declares the relation 'kiosk__lendingdesk_ptr', which continues the relation 'kiosk' "
            "of {taken!r} into 'lendingdesk_ptr', a path the target",
            id="through-the-key-of-an-ancestors-set",
        ),
    ],
)
@_either_order
def test_a_branch_taking_another_ones_paths_in_any_spelling_is_refused(
    expand: _ExpandPair,
    owner: type[Model],
    branches: tuple[_Branch, _Branch],
    refusal: str,
    *,
    swapped: bool,
) -> None:
    """A branch is refused beside one whose paths it would take, however either is spelled.

    The taking branch may reach its relation down the parent links, and the path taken may
    name a relation by its column or by ``pk``: the key of the model the branch's relation
    reaches, whichever model of its inheritance chain the target set is over.
    """
    one, two = reversed(branches) if swapped else branches
    taken, taking = ("second", "first") if swapped else ("first", "second")
    with pytest.raises(ConfigurationError) as excinfo:
        _ = expand(owner, one, two)
    assert f"{taking!r} {refusal.format(taken=taken)}" in str(excinfo.value)


@pytest.mark.parametrize("taking", [_DESK_PARENT, _DESK_KEY], ids=["parent-link", "pk"])
@pytest.mark.parametrize("shape", ["own-key", "order-on-the-key", "key-two-branches-down"])
@_either_order
def test_a_related_order_taking_the_key_below_a_branch_is_refused(
    shape: str,
    taking: _Branch,
    *,
    swapped: bool,
) -> None:
    """A kiosk set's ``pk`` below a branch reaching the desk is the desk's own parent link.

    The kiosk set names the key, declares a ``RelatedOrder`` on it, or is itself reached
    through another branch. The taking branch may spell the key ``pk`` too, which only the
    order family accepts.
    """
    key_set = _order_set(library_models.SelfServeDesk, ["pk"])

    class _KioskOrder(OrderSet):
        desk = RelatedOrder(_order_set(library_models.LendingDesk, ["name"]), field_name="pk")

        class Meta:
            model = library_models.SelfServeDesk
            fields = []

    class _VenueOrder(OrderSet):
        desk = RelatedOrder(key_set, field_name="lendingdesk")

        class Meta:
            model = library_models.Venue
            fields = []

    relation, target = {
        "own-key": (_DESK, key_set),
        "order-on-the-key": (_DESK, _KioskOrder),
        "key-two-branches-down": (_VENUE, _VenueOrder),
    }[shape]
    taken = RelatedOrder(target, field_name=relation)
    parent = RelatedOrder(_order_set(taking[1], taking[2]), field_name=taking[0])

    class _TicketOrder(OrderSet):
        first, second = (parent, taken) if swapped else (taken, parent)

        class Meta:
            model = library_models.RepairTicket
            fields = []

    with pytest.raises(ConfigurationError) as excinfo:
        _ = _TicketOrder.get_fields()
    assert (
        f"declares the relation '{_DESK}__venue_ptr', which continues the relation {relation!r} of "
    ) in str(excinfo.value)


@_either_order
def test_a_related_filter_taking_a_branches_continued_copies_is_refused(*, swapped: bool) -> None:
    """A filter branch's flat copies carry the continued path, so a branch taking it is refused."""
    branches = (_VENUE_TO_FAULTS, _FAULTS_BRANCH)
    one, two = reversed(branches) if swapped else branches
    taken, taking = ("second", "first") if swapped else ("first", "second")
    with pytest.raises(ConfigurationError) as excinfo:
        _ = _filter_pair(library_models.RepairTicket, one, two)
    assert (
        f"{taking!r} declares the relation '{_KIOSK}__faults', which continues the relation "
        f"{_KIOSK!r} of {taken!r} into 'faults', a path the target"
    ) in str(excinfo.value)


@_both_families
@pytest.mark.parametrize(
    (
        "owner",
        "one",
        "two",
        "paths",
    ),
    [
        pytest.param(
            library_models.RepairTicket,
            _VENUE_BRANCH,
            _KIOSK_BRANCH,
            ("venue__name", f"{_KIOSK}__kiosk_code"),
            id="venue-and-kiosk",
        ),
        pytest.param(
            library_models.RepairTicket,
            _VENUE_TO_DESK,
            _KIOSK_BRANCH,
            (f"{_DESK}__window_count", f"{_KIOSK}__kiosk_code"),
            id="desk-and-kiosk",
        ),
        pytest.param(
            library_models.RepairTicket,
            _VENUE_BRANCH,
            _DESK_BRANCH,
            ("venue__name", f"{_DESK}__window_count"),
            id="venue-and-desk",
        ),
        pytest.param(
            library_models.RepairTicket,
            _DESK_TO_KIOSK,
            _DESK_PARENT,
            (f"{_KIOSK}__kiosk_code", f"{_DESK}__venue_ptr__name"),
            id="a-column-and-the-parent-link",
        ),
        pytest.param(
            library_models.KioskFault,
            _FAULT_DESK_KEY,
            _FAULT_VENUE,
            ("kiosk__pk", "kiosk__venue_ptr__name"),
            id="the-key-and-another-parent-link",
        ),
    ],
)
def test_overlapping_branches_whose_paths_never_meet_each_read_their_own(
    expand: _ExpandPair,
    owner: type[Model],
    one: _Branch,
    two: _Branch,
    paths: tuple[str, str],
) -> None:
    """A pair is accepted when the walk reads each branch's paths as that branch's."""
    expanded = expand(owner, one, two)
    walked = [walk_declared_relation_path(expanded, path)[0] for path in paths]
    assert [[hop.declared_attr for hop in hops] for hops in walked] == [["first"], ["second"]]


def _head_filterset(
    name: str,
    model: type[Model],
    base: type[FilterSet] = FilterSet,
    /,
    **branches: RelatedFilter,
) -> type[FilterSet]:
    """Build a filter set over ``model`` publishing ``branches`` and no filter of its own."""
    meta = type("Meta", (), {"model": model, "fields": {}})
    return type(name, (base,), {"Meta": meta, **branches})


def _branch_placeholder(method: Callable[..., object] | None = None) -> RelatedFilter:
    """Build a ``RelatedFilter(None)`` on ``branch`` a raw form can still name."""
    queryset = library_models.Branch.objects.all()
    return RelatedFilter(None, field_name="branch", queryset=queryset, method=method)


def _ordered(pair: dict[str, RelatedFilter], *, swapped: bool) -> dict[str, RelatedFilter]:
    """Return ``pair`` in its declaration order, reversed when ``swapped``.

    django-filter orders a set's declarations by ``creation_counter``, so that is reversed too.
    """
    if not swapped:
        return pair
    counters = [declaration.creation_counter for declaration in pair.values()]
    for declaration, counter in zip(pair.values(), reversed(counters), strict=True):
        declaration.creation_counter = counter
    return dict(reversed(pair.items()))


def _by_head(queryset: object, _name: str, _value: object) -> object:
    """Return ``queryset``, as a ``method=`` head's handler applying nothing."""
    return queryset


@_either_order
def test_a_branch_taking_a_placeholder_head_is_refused(*, swapped: bool) -> None:
    """A copied ``RelatedFilter(None)`` head runs as declared, so no branch may scope its path."""
    shelf = _head_filterset("_Shelf", library_models.Shelf, branch=_branch_placeholder())
    pair = {
        "shelf": RelatedFilter(shelf, field_name="shelf"),
        "direct": RelatedFilter(
            _filter_set(library_models.Branch, ["name"]),
            field_name="shelf__branch",
        ),
    }
    owner = _head_filterset("_Book", library_models.Book, **_ordered(pair, swapped=swapped))
    with pytest.raises(ConfigurationError) as excinfo:
        _ = owner.get_filters()
    assert (
        "_Book: a raw form's key 'shelf__branch' belongs to RelatedFilter 'shelf' and walks "
        "'shelf__branch', but RelatedFilter 'direct' answers for the relation 'shelf__branch'."
    ) in str(excinfo.value)
    assert "mark 'shelf' flat=False" in str(excinfo.value)


@_either_order
def test_a_branch_taking_a_heads_crossing_lookup_is_refused(*, swapped: bool) -> None:
    """A head whose ``lookup_expr`` crosses into another branch's relation is refused beside it.

    ``shelf`` compares a shelf of its own shelf's branch. No flag takes a branch's own head
    off the form, so the refusal names none.
    """
    pair = {
        "shelf": RelatedFilter(
            _head_filterset("_Shelf", library_models.Shelf),
            field_name="shelf",
            lookup_expr="branch__shelves",
        ),
        "direct": RelatedFilter(
            _head_filterset("_Branch", library_models.Branch),
            field_name="shelf__branch",
        ),
    }
    owner = _head_filterset("_Book", library_models.Book, **_ordered(pair, swapped=swapped))
    with pytest.raises(ConfigurationError) as excinfo:
        _ = owner.get_filters()
    assert str(excinfo.value).endswith(
        "'shelf' belongs to RelatedFilter 'shelf' and walks 'shelf__branch__shelves', but "
        "RelatedFilter 'direct' answers for the relation 'shelf__branch'. A path is read as the "
        "longest relation a declaration answers for, so the key would be scoped by 'direct'; "
        "drop one of them.",
    )


@pytest.mark.parametrize(
    (
        "owner",
        "branch",
        "head",
        "taken",
    ),
    [
        pytest.param(
            library_models.RepairTicket,
            (_DESK, library_models.LendingDesk),
            ("selfservedesk", library_models.SelfServeDesk),
            (_VENUE, _KIOSK),
            id="continued",
        ),
        pytest.param(
            library_models.Venue,
            ("lead_ticket", library_models.RepairTicket),
            ("venue", library_models.Venue),
            ("lead_ticket__venue", "lead_ticket__venue"),
            id="declared",
        ),
    ],
)
@_either_order
def test_a_refused_head_names_the_path_its_taker_answers_for(
    owner: type[Model],
    branch: tuple[str, type[Model]],
    head: tuple[str, type[Model]],
    taken: tuple[str, str],
    *,
    swapped: bool,
) -> None:
    """The refusal names the path the walk matched ``kiosk`` on, in either spelling.

    ``kiosk`` answers for its declared relation and for that path continued down the parent
    links to its target's model. ``taken`` holds the relation declared and the path matched.
    """
    link = RelatedFilter(None, field_name=head[0], queryset=head[1]._default_manager.all())
    pair = {
        "near": RelatedFilter(
            _head_filterset("_Near", branch[1], link=link),
            field_name=branch[0],
        ),
        "kiosk": RelatedFilter(
            _head_filterset("_Kiosk", library_models.SelfServeDesk),
            field_name=taken[0],
        ),
    }
    refused = _head_filterset("_Owner", owner, **_ordered(pair, swapped=swapped))
    with pytest.raises(ConfigurationError) as excinfo:
        _ = refused.get_filters()
    assert str(excinfo.value).endswith(
        f"'near__link' belongs to RelatedFilter 'near' and walks '{branch[0]}__{head[0]}', but "
        f"RelatedFilter 'kiosk' answers for the relation {taken[1]!r}. A path is read as the "
        "longest relation a declaration answers for, so the key would be scoped by 'kiosk'; drop "
        "one of them, or mark 'near' flat=False, which keeps its copies off the form.",
    )


_Reshape = Callable[[OrderedDict[str, Filter]], None]


def _reshaped(reshape: _Reshape) -> type[FilterSet]:
    """Build a base publishing what ``reshape`` makes of a set declaring ``shelf``."""

    class _Reshaped(FilterSet):
        @classmethod
        @override
        def get_filters(cls) -> OrderedDict[str, Filter]:
            filters = super().get_filters()
            if "shelf" in filters:
                reshape(filters)
            return filters

    return _Reshaped


def _crossing_shelf() -> RelatedFilter:
    """Build a ``shelf`` head whose ``lookup_expr`` crosses into the shelf's branch."""
    return RelatedFilter(
        _head_filterset("_Shelf", library_models.Shelf),
        field_name="shelf",
        lookup_expr="branch__shelves",
    )


def _copying_shelf() -> RelatedFilter:
    """Build a ``shelf`` whose set declares a placeholder, so its owner copies a head."""
    return RelatedFilter(
        _head_filterset("_Shelf", library_models.Shelf, branch=_branch_placeholder()),
        field_name="shelf",
    )


def _crossing_direct() -> RelatedFilter:
    """Build a ``direct`` branch on the shelf's branch, its ``lookup_expr`` crossing back."""
    return RelatedFilter(
        _head_filterset("_Branch", library_models.Branch),
        field_name="shelf__branch",
        lookup_expr="shelves__branch",
    )


def _copy_shelf(filters: OrderedDict[str, Filter]) -> None:
    filters["shelf"] = copy.deepcopy(filters["shelf"])


def _rename_shelf(filters: OrderedDict[str, Filter]) -> None:
    filters["by_shelf"] = filters.pop("shelf")


def _replace_shelf(filters: OrderedDict[str, Filter]) -> None:
    filters["shelf"] = filters["direct"]


def _replace_direct(filters: OrderedDict[str, Filter]) -> None:
    if "shelf__branch" in filters:
        filters["direct"] = filters.pop("shelf__branch")


def _drop_shelf(filters: OrderedDict[str, Filter]) -> None:
    del filters["shelf"]


def _move_copied_branch(filters: OrderedDict[str, Filter]) -> None:
    if "shelf__branch" in filters:
        filters["shelf__branch"].field_name = "genres"


@_either_order
def test_a_copy_of_a_refused_head_is_refused(*, swapped: bool) -> None:
    """A copy a ``get_filters()`` override publishes under the branch's name is its head."""
    pair = {"shelf": _crossing_shelf(), "direct": _crossing_direct()}
    owner = _head_filterset(
        "_Book",
        library_models.Book,
        _reshaped(_copy_shelf),
        **_ordered(pair, swapped=swapped),
    )
    with pytest.raises(ConfigurationError, match="a raw form's key 'shelf' belongs to"):
        _ = owner.get_filters()


@pytest.mark.parametrize(
    (
        "shelf",
        "reshape",
        "key",
        "why",
    ),
    [
        pytest.param(
            _crossing_shelf,
            _rename_shelf,
            "by_shelf",
            "where the class declares no RelatedFilter",
            id="renamed",
        ),
        pytest.param(
            _crossing_shelf,
            _replace_shelf,
            "shelf",
            "in place of the RelatedFilter the class declares there",
            id="replaced",
        ),
        pytest.param(
            _copying_shelf,
            _replace_direct,
            "direct",
            "in place of the RelatedFilter the class declares there",
            id="replaced-by-a-copied-head",
        ),
    ],
)
@_either_order
def test_a_branch_published_undeclared_is_refused_for_that_alone(
    shelf: Callable[[], RelatedFilter],
    reshape: _Reshape,
    key: str,
    why: str,
    *,
    swapped: bool,
) -> None:
    """No key another branch would scope is claimed for a head its branch does not declare."""
    pair = {"shelf": shelf(), "direct": _crossing_direct()}
    owner = _head_filterset(
        "_Book",
        library_models.Book,
        _reshaped(reshape),
        **_ordered(pair, swapped=swapped),
    )
    assert key in owner.get_filters()
    with pytest.raises(ConfigurationError) as excinfo:
        _ = FilterArgumentsFactory(owner).arguments
    assert f"its get_filters() publishes a RelatedFilter under {key!r}, {why}" in str(
        excinfo.value,
    )


@pytest.mark.parametrize(
    ("base", "shelf", "direct"),
    [
        pytest.param(
            FilterSet,
            lambda: RelatedFilter(
                _head_filterset("_Shelf", library_models.Shelf, branch=_branch_placeholder()),
                field_name="shelf",
                flat=False,
            ),
            lambda: _filter_set(library_models.Branch, ["name"]),
            id="a-branch-copying-no-head",
        ),
        pytest.param(
            FilterSet,
            _copying_shelf,
            lambda: None,
            id="two-placeholders",
        ),
        pytest.param(
            FilterSet,
            lambda: RelatedFilter(
                _head_filterset(
                    "_Shelf",
                    library_models.Shelf,
                    branch=_branch_placeholder(method=_by_head),
                ),
                field_name="shelf",
            ),
            lambda: _filter_set(library_models.Branch, ["name"]),
            id="a-method-head",
        ),
        pytest.param(
            _reshaped(_drop_shelf),
            _crossing_shelf,
            lambda: _filter_set(library_models.Branch, ["name"]),
            id="a-dropped-head",
        ),
        pytest.param(
            _reshaped(_move_copied_branch),
            _copying_shelf,
            lambda: _filter_set(library_models.Branch, ["name"]),
            id="a-moved-copy",
        ),
    ],
)
@_either_order
def test_a_head_no_other_branch_scopes_is_accepted(
    base: type[FilterSet],
    shelf: Callable[[], RelatedFilter],
    direct: Callable[[], type[FilterSet] | None],
    *,
    swapped: bool,
) -> None:
    """A longer branch stays allowed where it would scope no key that is another branch's.

    A ``flat=False`` branch copies no head, a head read as another placeholder runs as declared
    either way, a ``method=`` head walks nothing, and a ``get_filters()`` override may drop a
    branch's head or move a copied one to another relation.
    """
    queryset = library_models.Branch.objects.all()
    pair = {
        "shelf": shelf(),
        "direct": RelatedFilter(direct(), field_name="shelf__branch", queryset=queryset),
    }
    owner = _head_filterset("_Book", library_models.Book, base, **_ordered(pair, swapped=swapped))
    assert "direct" in owner.get_filters()


def _genres() -> RelatedFilter:
    """Build a branch on the book's genres, where no ``shelf`` path leads."""
    return RelatedFilter(_filter_set(library_models.Genre, ["name"]), field_name="genres")


def _nested_shelf() -> RelatedFilter:
    """Build a ``shelf`` copying a head from two branches down, the shelves of its branch."""
    shelves = library_models.Shelf.objects.all()
    branch = _head_filterset(
        "_Branch",
        library_models.Branch,
        shelves=RelatedFilter(None, field_name="shelves", queryset=shelves),
    )
    shelf = _head_filterset(
        "_Shelf",
        library_models.Shelf,
        branch=RelatedFilter(branch, field_name="branch"),
    )
    return RelatedFilter(shelf, field_name="shelf")


def _shelves_branch() -> RelatedFilter:
    """Build a branch on the shelves of the shelf's branch."""
    return RelatedFilter(
        _filter_set(library_models.Shelf, ["code"]),
        field_name="shelf__branch__shelves",
    )


def _crossing_branch_shelf() -> RelatedFilter:
    """Build a ``shelf`` copying a ``branch`` head whose ``lookup_expr`` crosses back."""
    branch = RelatedFilter(
        _head_filterset("_Branch", library_models.Branch),
        field_name="branch",
        lookup_expr="shelves__branch",
    )
    return RelatedFilter(
        _head_filterset("_Shelf", library_models.Shelf, branch=branch),
        field_name="shelf",
    )


def _branch_of_the_shelf() -> RelatedFilter:
    """Build a branch on the shelf's branch."""
    return RelatedFilter(_filter_set(library_models.Branch, ["name"]), field_name="shelf__branch")


@pytest.mark.parametrize(
    ("declare", "taker"),
    [
        pytest.param(
            lambda: {"shelf": _copying_shelf(), "shelf__branch": _branch_of_the_shelf()},
            "shelf__branch",
            id="on-its-path",
        ),
        pytest.param(
            lambda: {"shelf": _crossing_branch_shelf(), "shelf__branch": _shelves_branch()},
            "shelf__branch",
            id="on-a-longer-path",
        ),
        pytest.param(
            lambda: {
                "shelf": _copying_shelf(),
                "shelf__branch": _genres(),
                "direct": _branch_of_the_shelf(),
            },
            "direct",
            id="beside-a-third-branch",
        ),
        pytest.param(
            lambda: {"shelf": _nested_shelf(), "shelf__branch__shelves": _shelves_branch()},
            "shelf__branch__shelves",
            id="two-branches-down",
        ),
    ],
)
@_either_order
def test_a_copied_head_holding_a_declared_branches_key_is_refused(
    declare: Callable[[], dict[str, RelatedFilter]],
    taker: str,
    *,
    swapped: bool,
) -> None:
    """A copy that takes the key of a branch declared under it stays the head it was copied from."""
    declared = declare()
    key = next(name for name in declared if name.startswith("shelf__"))
    owner = _head_filterset("_Book", library_models.Book, **_ordered(declared, swapped=swapped))
    with pytest.raises(ConfigurationError) as excinfo:
        _ = owner.get_filters()
    message = str(excinfo.value)
    assert f"a raw form's key {key!r} belongs to RelatedFilter 'shelf' and walks" in message
    assert f"but RelatedFilter {taker!r} answers for the relation" in message


@_either_order
def test_a_borrowed_copy_declared_under_its_old_key_is_its_own_branch(*, swapped: bool) -> None:
    """A copy a class body declares is a branch of that set, whatever its record still names.

    ``shelf`` copies nothing over it, so its crossing lookup is refused as its own.
    """
    shelf = _copying_shelf()
    donor = _head_filterset("_Donor", library_models.Book, shelf=shelf)
    borrowed = copy.deepcopy(donor.get_filters()["shelf__branch"])
    assert isinstance(borrowed, RelatedFilter)
    borrowed.field_name, borrowed.lookup_expr = "genres", "books__shelf__branch"
    books = _head_filterset("_Books", library_models.Book)
    declared = {
        "shelf": RelatedFilter(shelf.filterset, field_name="shelf", flat=False),
        "shelf__branch": borrowed,
        "books": RelatedFilter(books, field_name="genres__books"),
    }
    owner = _head_filterset("_Book", library_models.Book, **_ordered(declared, swapped=swapped))
    with pytest.raises(ConfigurationError) as excinfo:
        _ = owner.get_filters()
    assert (
        "a raw form's key 'shelf__branch' belongs to RelatedFilter 'shelf__branch' and walks "
        "'genres__books__shelf__branch', but RelatedFilter 'books' answers for"
    ) in str(excinfo.value)


@_either_order
def test_a_branches_head_put_back_on_a_key_a_copy_took_is_its_own(*, swapped: bool) -> None:
    """An override may return the declaration to its key; its crossing lookup is refused as its own."""
    returned = RelatedFilter(
        _head_filterset("_Branch", library_models.Branch),
        field_name="shelf__branch",
        lookup_expr="shelves__branch",
    )

    def put_back(filters: OrderedDict[str, Filter]) -> None:
        filters["shelf__branch"] = returned

    declared = {"shelf": _copying_shelf(), "shelf__branch": returned, "shelves": _shelves_branch()}
    owner = _head_filterset(
        "_Book",
        library_models.Book,
        _reshaped(put_back),
        **_ordered(declared, swapped=swapped),
    )
    with pytest.raises(ConfigurationError) as excinfo:
        _ = owner.get_filters()
    assert (
        "a raw form's key 'shelf__branch' belongs to RelatedFilter 'shelf__branch' and walks "
        "'shelf__branch__shelves__branch', but RelatedFilter 'shelves' answers for"
    ) in str(excinfo.value)


@_either_order
def test_a_copied_head_holding_a_declared_branches_key_is_accepted_where_none_scopes_it(
    *,
    swapped: bool,
) -> None:
    """The head a key holds is judged, never the name: no branch answers for this one's path."""
    declared = {"shelf": _copying_shelf(), "shelf__branch": _genres()}
    owner = _head_filterset("_Book", library_models.Book, **_ordered(declared, swapped=swapped))
    assert owner.get_filters()["shelf__branch"].field_name == "shelf__branch"


def test_a_related_order_beside_a_branch_on_the_continued_path_reads_its_own() -> None:
    """An order term keeps its branch's declared path, so the continued one takes none of it."""
    owner = _order_pair(library_models.RepairTicket, _VENUE_TO_FAULTS, _FAULTS_BRANCH)
    walked = [
        walk_declared_relation_path(owner, path)[0]
        for path in ("venue__faults__note", f"{_KIOSK}__faults__note")
    ]
    assert [[hop.declared_attr for hop in hops] for hops in walked] == [["first"], ["second"]]


def test_an_order_set_resolves_only_the_targets_of_overlapping_branches() -> None:
    """Expanding an order set leaves a branch no other one overlaps unresolved."""
    resolved: list[str] = []

    def lazily(name: str, target: type[Model], names: list[str]) -> Callable[[], type[OrderSet]]:
        def resolve() -> type[OrderSet]:
            resolved.append(name)
            return _order_set(target, names)

        return resolve

    class _BookOrder(OrderSet):
        genres = RelatedOrder(lazily("genres", library_models.Genre, ["name"]))
        shelf = RelatedOrder(lazily("shelf", library_models.Shelf, ["code"]))
        shelf_branch = RelatedOrder(
            lazily("shelf_branch", library_models.Branch, ["name"]),
            field_name="shelf__branch",
        )

        class Meta:
            model = library_models.Book
            fields = ["title"]

    assert set(_BookOrder.get_fields()) == {
        "title",
        "genres",
        "shelf",
        "shelf_branch",
    }
    assert resolved == ["shelf", "shelf_branch"]


def test_two_related_orders_on_one_relation_are_refused() -> None:
    """The order family refuses two branches on one relation as the filter family does."""
    with pytest.raises(ConfigurationError) as excinfo:

        @definition_raises
        class _Owner(OrderSet):
            visible_shelf = RelatedOrder(OrderSet, field_name="shelf")
            any_shelf = RelatedOrder(OrderSet, field_name="shelf")

    message = str(excinfo.value)
    assert "_Owner" in message
    assert "RelatedOrders 'visible_shelf' and 'any_shelf'" in message
    assert "the relation 'shelf'" in message


def test_a_related_filter_named_after_another_ones_relation_is_refused() -> None:
    """A branch declaring no ``field_name`` declares the relation its attribute names."""
    with pytest.raises(ConfigurationError, match="'shelf' and 'home_shelf'"):

        @definition_raises
        class _Owner(FilterSet):
            shelf = RelatedFilter(FilterSet)
            home_shelf = RelatedFilter(FilterSet, field_name="shelf")


def test_a_related_order_named_after_another_ones_relation_is_refused() -> None:
    """A branch declaring no ``field_name`` declares the relation its attribute names."""
    with pytest.raises(ConfigurationError, match="'shelf' and 'home_shelf'"):

        @definition_raises
        class _Owner(OrderSet):
            shelf = RelatedOrder(OrderSet)
            home_shelf = RelatedOrder(OrderSet, field_name="shelf")


def test_a_subclass_related_filter_on_an_inherited_relation_is_refused() -> None:
    """An inherited branch claims its relation in every subclass."""

    class _Base(FilterSet):
        shelf = RelatedFilter(FilterSet, field_name="shelf")

    with pytest.raises(ConfigurationError, match="'shelf' and 'visible_shelf'"):

        @definition_raises
        class _Child(_Base):
            visible_shelf = RelatedFilter(FilterSet, field_name="shelf")


def test_a_subclass_related_order_on_an_inherited_relation_is_refused() -> None:
    """An inherited branch claims its relation in every subclass."""

    class _Base(OrderSet):
        shelf = RelatedOrder(OrderSet, field_name="shelf")

    with pytest.raises(ConfigurationError, match="'shelf' and 'visible_shelf'"):

        @definition_raises
        class _Child(_Base):
            visible_shelf = RelatedOrder(OrderSet, field_name="shelf")


def test_an_overriding_related_filter_and_an_overlapping_path_are_accepted() -> None:
    """A same-named override replaces the inherited branch; a longer path is another relation."""

    class _Base(FilterSet):
        shelf = RelatedFilter(FilterSet, field_name="shelf")

    class _Child(_Base):
        shelf = RelatedFilter(FilterSet, field_name="shelf")
        shelf_branch = RelatedFilter(FilterSet, field_name="shelf__branch")

    assert list(_Child.related_filters) == ["shelf", "shelf_branch"]
    assert _Child.related_filters["shelf"] is not _Base.related_filters["shelf"]


def test_an_overriding_related_order_and_an_overlapping_path_are_accepted() -> None:
    """A same-named override replaces the inherited branch; a longer path is another relation."""

    class _Base(OrderSet):
        shelf = RelatedOrder(OrderSet, field_name="shelf")

    class _Child(_Base):
        shelf = RelatedOrder(OrderSet, field_name="shelf")
        shelf_branch = RelatedOrder(OrderSet, field_name="shelf__branch")

    assert list(_Child.related_orders) == ["shelf", "shelf_branch"]
    assert _Child.related_orders["shelf"] is not _Base.related_orders["shelf"]


def test_a_longer_related_filter_capturing_a_branches_flat_leaves_is_refused() -> None:
    """``shelf__branch`` beside ``shelf`` takes ``shelf``'s flat leaves into ``branch``; refused.

    The flat leaf ``public_shelf__branch__name`` carries the path
    ``shelf__branch__name``, which the relation-path walk reads through the longer
    declaration, so ``public_shelf``'s ``queryset=`` would never apply to it.
    """

    class _BranchFilter(FilterSet):
        class Meta:
            model = library_models.Branch
            fields = {"name": ["exact"]}

    class _ShelfFilter(FilterSet):
        branch = RelatedFilter(_BranchFilter)

        class Meta:
            model = library_models.Shelf
            fields = {"topic": ["exact"]}

    class _BookFilter(FilterSet):
        public_shelf = RelatedFilter(
            _ShelfFilter,
            field_name="shelf",
            queryset=library_models.Shelf.objects.exclude(topic="secret"),
        )
        shelf_branch = RelatedFilter(_BranchFilter, field_name="shelf__branch")

        class Meta:
            model = library_models.Book
            fields = {"title": ["exact"]}

    with pytest.raises(ConfigurationError) as excinfo:
        _BookFilter.get_filters()
    message = str(excinfo.value)
    assert "RelatedFilter 'shelf_branch' declares the relation 'shelf__branch'" in message
    assert "continues the relation 'shelf' of 'public_shelf' into 'branch'" in message
    assert "_ShelfFilter of 'public_shelf' reaches" in message


def test_a_longer_related_filter_capturing_a_crossing_leaf_is_refused() -> None:
    """A leaf whose ``lookup_expr`` crosses into the continuation is captured by the longer branch.

    ``branch`` + ``shelves__code`` on the shelf set walks ``branch__shelves__code``, so beside
    ``shelf`` the declaration ``shelf__branch__shelves`` would take the flat leaf
    ``shelf__branch_shelf_codes``; the walk reads the path Django walks, never the
    ``field_name`` alone, and the pair is refused.
    """

    class _ShelfFilter(FilterSet):
        branch_shelf_codes = CharFilter(
            field_name="branch",
            lookup_expr="shelves__code",
        )

        class Meta:
            model = library_models.Shelf
            fields = {"topic": ["exact"]}

    class _OtherShelfFilter(FilterSet):
        class Meta:
            model = library_models.Shelf
            fields = {"code": ["exact"]}

    class _BookFilter(FilterSet):
        shelf = RelatedFilter(_ShelfFilter, field_name="shelf")
        sibling_shelves = RelatedFilter(_OtherShelfFilter, field_name="shelf__branch__shelves")

        class Meta:
            model = library_models.Book
            fields = {"title": ["exact"]}

    with pytest.raises(ConfigurationError) as excinfo:
        _BookFilter.get_filters()
    message = str(excinfo.value)
    assert "'sibling_shelves' declares the relation 'shelf__branch__shelves'" in message
    assert "continues the relation 'shelf' of 'shelf' into 'branch__shelves'" in message


def test_a_longer_related_order_capturing_a_branches_terms_is_refused() -> None:
    """The order twin: ``shelf: {branch: ...}`` normalizes to a path the longer declaration takes."""

    class _BranchOrder(OrderSet):
        class Meta:
            model = library_models.Branch
            fields = ["name"]

    class _ShelfOrder(OrderSet):
        branch = RelatedOrder(_BranchOrder, field_name="branch")

        class Meta:
            model = library_models.Shelf
            fields = ["topic"]

    class _BookOrder(OrderSet):
        shelf = RelatedOrder(_ShelfOrder, field_name="shelf")
        shelf_branch = RelatedOrder(_BranchOrder, field_name="shelf__branch")

    with pytest.raises(ConfigurationError, match="'shelf_branch' declares the relation"):
        _BookOrder.get_fields()


@pytest.mark.parametrize(
    ("shelf_fields", "longer", "branch_target"),
    [
        (["branch__name"], "shelf__branch", None),
        (["topic"], "shelf__branch__shelves", ["shelves__code"]),
    ],
    ids=["own-path", "through-a-branch"],
)
def test_a_longer_related_order_reaching_a_target_path_is_refused(
    shelf_fields: list[str],
    longer: str,
    branch_target: list[str] | None,
) -> None:
    """A continuation reached by a path of the target's own, or through its branch, is refused."""

    class _BranchOrder(OrderSet):
        class Meta:
            model = library_models.Branch
            fields = branch_target or ["name"]

    class _ShelfOrder(OrderSet):
        branch = RelatedOrder(_BranchOrder, field_name="branch")
        # A branch off the continuation is passed over.
        books = RelatedOrder(OrderSet, field_name="books")
        # basedpyright: a non-string field_name names no relation
        odd = RelatedOrder(OrderSet, field_name=7)  # pyright: ignore[reportArgumentType]

        class Meta:
            model = library_models.Shelf
            fields = shelf_fields

    class _BookOrder(OrderSet):
        shelf = RelatedOrder(_ShelfOrder, field_name="shelf")
        longer_branch = RelatedOrder(OrderSet, field_name=longer)

    with pytest.raises(ConfigurationError, match=f"the relation '{longer}'"):
        _BookOrder.get_fields()


def test_a_longer_related_order_the_target_never_reaches_is_accepted() -> None:
    """An overlap no path through the shorter branch reaches reads unambiguously.

    The shape of kanban's ``target_version`` beside ``target_version__milestone``;
    a placeholder ``None`` target generates no input, so nothing runs through it,
    whether it is the shorter branch's or one its target declares.
    """

    class _BranchOrder(OrderSet):
        class Meta:
            model = library_models.Branch
            fields = ["name"]

    class _ShelfOrder(OrderSet):
        branch = RelatedOrder(_BranchOrder, field_name="branch")
        books = RelatedOrder(None, field_name="books")
        alt_branches = RelatedOrder(None, field_name="alt_branches")

        class Meta:
            model = library_models.Shelf
            fields = ["topic"]

    class _BookOrder(OrderSet):
        shelf = RelatedOrder(_ShelfOrder, field_name="shelf")
        shelf_branch_shelves = RelatedOrder(OrderSet, field_name="shelf__branch__shelves")
        shelf_books_loans = RelatedOrder(OrderSet, field_name="shelf__books__loans")
        shelf_alt_branches = RelatedOrder(OrderSet, field_name="shelf__alt_branches")
        genres = RelatedOrder(None, field_name="genres")
        genres_books = RelatedOrder(OrderSet, field_name="genres__books")

    assert set(_BookOrder.get_fields()) == {
        "shelf",
        "shelf_branch_shelves",
        "shelf_books_loans",
        "shelf_alt_branches",
        "genres",
        "genres_books",
    }


def test_resolve_lazy_class_owner_scope_matrix() -> None:
    """Owner scope decides attempt 2, never the outcome kind.

    An owner that is not a class (``None``, ``0``) propagates the attempt-1
    error; a class owner retries against its own module; absolute paths,
    factories, classes, and ``None`` resolve without consulting scope.
    """
    resolve = LazyRelatedClassMixin().resolve_lazy_class
    with pytest.raises(ImportError, match="No module named 'no'"):
        resolve("no.such.module.TargetXYZ", None)
    with pytest.raises(ImportError, match="No module named 'no'"):
        # basedpyright: a non-class owner is the shape under test; the parameter is a class or None
        resolve("no.such.module.TargetXYZ", 0)  # pyright: ignore[reportArgumentType]
    assert resolve("OrderSet", OrderSet) is OrderSet
    with pytest.raises(ImportError, match="django_strawberry_framework"):
        resolve("no.such.module.TargetXYZ", OrderSet)

    class HonestOrder(OrderSet):
        pass

    with pytest.raises(ImportError, match="test_sets_mixins"):
        resolve("no.such.module.TargetXYZ", HonestOrder)
    assert resolve("django_strawberry_framework.orders.OrderSet", None) is OrderSet
    assert resolve(lambda: OrderSet, None) is OrderSet
    assert resolve(OrderSet, None) is OrderSet
    assert resolve(None, None) is None

    def _factory() -> NoReturn:
        raise RuntimeError("factory-boom")

    with pytest.raises(RuntimeError, match="factory-boom"):
        resolve(_factory, None)


def test_re_readable_gate_message_is_pinned() -> None:
    """The one-shot ``Meta.fields`` rejection message, byte for byte."""

    class _Probe:
        pass

    one_shot = iter(["code"])
    with pytest.raises(ConfigurationError) as excinfo:
        require_field_names(
            _Probe,
            one_shot,
            subject="OrderSet",
            accepted="'__all__' or a re-readable collection of field names",
        )
    assert str(excinfo.value) == (
        f"OrderSet {_Probe.__qualname__}.Meta.fields must be '__all__' or a re-readable "
        f"collection of field names; got list_iterator ({one_shot!r}). Accepted: a "
        "re-readable collection of field names -- list, tuple, set, frozenset, dict "
        "keys/values, or another sized collection; not a one-shot iterator or generator, "
        "and not a bare string."
    )


def _unevaluated(value: object) -> object:
    """A lazy proxy of ``value`` whose factory fails the test if anything evaluates it."""

    def setup() -> object:
        pytest.fail(f"the lazy proxy of {value!r} was evaluated")

    return SimpleLazyObject(setup)


class _LazyShelfFilter(FilterSet):
    class Meta:
        model = library_models.Shelf
        fields = {"code": ["exact"]}


class _LazyShelfOrder(OrderSet):
    class Meta:
        model = library_models.Shelf
        fields = ["code"]


@pytest.mark.parametrize(
    "field_name",
    ["shelves", SimpleLazyObject(lambda: "shelves"), gettext_lazy("shelves")],
    ids=["str", "simple-lazy-object", "gettext-lazy"],
)
def test_a_lazily_named_duplicate_relation_is_refused_as_its_plain_spelling(
    field_name: str,
) -> None:
    """A lazy ``field_name`` claims the relation its text names, so both families refuse it.

    Beside a plain ``"shelves"`` declaration, the lazy spelling of ``shelves`` is a second
    declaration on that relation.
    """
    with pytest.raises(ConfigurationError, match="'shelves' and 'lazy' both declare the relation"):

        @definition_raises
        class _Filters(FilterSet):
            shelves = RelatedFilter(_LazyShelfFilter, field_name="shelves")
            lazy = RelatedFilter(_LazyShelfFilter, field_name=field_name)

    with pytest.raises(ConfigurationError, match="'shelves' and 'lazy' both declare the relation"):

        @definition_raises
        class _Orders(OrderSet):
            shelves = RelatedOrder(_LazyShelfOrder, field_name="shelves")
            lazy = RelatedOrder(_LazyShelfOrder, field_name=field_name)


def test_a_flat_copy_whose_field_name_is_a_lazy_proxy_publishes_it_unread() -> None:
    """``_published_path`` answers a non-``str`` copy ``field_name`` as itself, unevaluated."""

    class _Flat(FilterSet):
        shelves = RelatedFilter(_LazyShelfFilter, field_name="shelves", flat=True)

        class Meta:
            model = library_models.Branch
            fields = {"name": ["exact"]}

    copies = [leaf for leaf in _Flat.get_filters().values() if _expansion_record(leaf) is not None]
    assert copies
    lazy = _unevaluated("shelves__code")
    vars(copies[0])["field_name"] = lazy
    assert filter_sets._published_path(_Flat, copies[0]) is lazy


def test_a_lazy_proxy_of_an_import_path_is_no_import_path() -> None:
    """``resolve_lazy_class`` hands a lazy proxy on as itself, for the target gate to refuse."""
    lazy = _unevaluated("apps.library.filters.ShelfFilter")
    assert LazyRelatedClassMixin().resolve_lazy_class(lazy, None) is lazy


def test_should_cache_expansion_counts_a_lazy_proxy_target_as_resolved_unevaluated() -> None:
    """The cache predicate accepts a non-string placeholder without evaluating it."""
    entry = types.SimpleNamespace(target=_unevaluated("apps.library.filters.ShelfFilter"))
    owner = type("_LazyTargetCache", (), {"related": {"shelves": entry}})
    assert should_cache_expansion(owner, related_attr="related", target_slot="target") is True


def test_an_orderset_leaves_a_lazy_proxy_class_attribute_unevaluated() -> None:
    """The related-declaration collector asks each class-body value's real class."""

    class _Orders(OrderSet):
        stash = _unevaluated("name")

        class Meta:
            model = library_models.Branch
            fields = ["name"]

    assert dict(_Orders.related_orders) == {}


def test_a_lazy_proxy_lookup_is_refused_naming_it_unevaluated() -> None:
    """A ``Meta.fields`` lookup given as a lazy proxy is refused as ``SimpleLazyObject``."""
    with pytest.raises(
        ConfigurationError,
        match="entries must be lookup-name strings; got Simple",
    ):
        sm.require_lookup_names(_LazyShelfFilter, "code", [_unevaluated("exact")])
