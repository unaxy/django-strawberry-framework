"""Filter family's phase-2.5 binding: its expansion, its audits and its binder.

``types/finalizer.py::finalize_django_types`` reads ``_bind_sidecar_family`` off the
loaded ``filters`` package and calls it; a process that never imported the package
binds nothing. The shared subpass order is ``types/finalizer.py::_bind_sidecar_sets``.
"""

from __future__ import annotations

from functools import partial
from typing import TYPE_CHECKING

from django_strawberry_framework.exceptions import ConfigurationError
from django_strawberry_framework.types.finalizer import (
    _bind_filterset_owner,
    _bind_sidecar_sets,
    _format_orphan_sets_error,
    _SidecarBindingSpec,
)
from django_strawberry_framework.utils._narrowing import is_class, read_attr

from .base import (
    ENCODE_ONLY_GLOBALID_STRATEGIES,
    GlobalIDFilter,
    GlobalIDMultipleChoiceFilter,
    _globalid_target,
    copied_declared_filter,
)
from .factories import FilterArgumentsFactory
from .inputs import _served_reach, materialize_input_class
from .sets import (
    ProjectedChildFilter,
    _decodes_before_binding,
    _expansion_record,
    _leaf_declaration,
)

if TYPE_CHECKING:
    from collections.abc import Callable

    from .sets import FilterSet


def _expand_filterset(filterset_cls: type[FilterSet]) -> None:
    """Expand the filterset and publish its filter table."""
    _ = filterset_cls._filter_table()


def _audit_unregistered_related_filter_targets(wired: list[type[FilterSet]]) -> None:
    """Filter-only subpass 2.5: every reachable ``RelatedFilter`` target must be registered.

    A related branch's visibility scoping runs the target type's
    ``get_queryset`` (spec-027 Decision 8); an unregistered target would
    make the branch unfulfillable even though its input field is materialized
    into the schema, so the misconfiguration surfaces here -- at finalize,
    naming the filterset -- instead of on the first request that activates the
    branch (where ``FilterSet._branch_visibility_seed`` raises the runtime
    sibling of this error). The walk is transitive with a visited set; cyclic
    cross-references (``BookFilter`` <-> ``ShelfFilter``) are legal.
    """
    seen_filtersets: set[type[FilterSet]] = set(wired)
    pending_filtersets: list[type[FilterSet]] = list(wired)
    while pending_filtersets:
        filterset_cls = pending_filtersets.pop()
        for field_name, related_filter in filterset_cls.related_filters.items():
            child_filterset = related_filter.filterset
            if child_filterset is not None and child_filterset not in seen_filtersets:
                seen_filtersets.add(child_filterset)
                pending_filtersets.append(child_filterset)
            if filterset_cls._target_type_for_related_filter(related_filter) is None:
                # Mirrors the runtime message ``FilterSet._branch_visibility_seed`` raises
                # for the same misconfiguration, so the two surfaces read as one contract.
                child_model = read_attr(read_attr(child_filterset, "_meta", None), "model", None)
                target = child_model.__qualname__ if is_class(child_model) else "<unresolved>"
                raise ConfigurationError(
                    f"Cannot finalize Django types: FilterSet "
                    f"{filterset_cls.__qualname__} declares RelatedFilter "
                    f"{field_name!r} targeting {target}, but no "
                    f"DjangoType is registered for that model. The related branch's visibility "
                    f"scoping runs the target type's get_queryset (spec-027 Decision 8); "
                    f"without a registered target the branch would silently return unfiltered "
                    f"rows at request time. Register a DjangoType for {target} or remove "
                    f"the RelatedFilter.",
                )


def _audit_globalid_filter_strategies(wired: list[type[FilterSet]]) -> None:
    """Filter-only subpass 2.5: refuse a GlobalID filter decoding against an encode-only type.

    Runs AFTER every Relay type's ``effective_globalid_strategy`` is stamped
    (Phase 2.5 install; see the ``filterset_binder`` docstring and
    ``install_globalid_typename_resolver``). Every set a wired set reaches is asked
    (``filters/inputs.py::_served_reach``: the wired set, and each set it reaches
    through a ``RelatedFilter``, wired or not), each ``GlobalIDFilter`` /
    ``GlobalIDMultipleChoiceFilter`` of its published table that decodes its value
    (``filters/sets.py::_decodes_before_binding``: a ``method=`` or a class-level
    ``filter`` override reads the value as consumer code, and is skipped). The
    request's own routing answers where each runs
    (``filters/sets.py::FilterSet._globalid_decode_sites``: over a declared hop's
    target set, an undeclared hop's face, or the set itself) and the runtime's
    resolver answers the definition it decodes against there
    (``filters/base.py::_globalid_target``, read with a stable registry), so the build
    reads the type a request validates against, a secondary type a re-entry is bound to
    included.

    When that target's ``effective_globalid_strategy`` is ``callable`` or
    ``custom``, the strategy is encode-only: ``decode_global_id`` has no decode
    path for it, so the filter input refuses every nonempty value
    (``GLOBALID_UNVALIDATABLE``); refusing the schema at build also removes the
    ``null`` and ``[]`` values such a leaf answers without decoding. A rebound flat copy
    is asked where it is published, since its walk starts on that set, and is named by
    the declaration it stands for (``filters/sets.py::_leaf_declaration``). Every reached
    set's own leaves are asked before any expansion copy, so a leaf a wired set declares
    is refused as that set's own, ahead of a flat copy another wired set publishes of it.
    A leaf whose path starts at a ``FilteredRelation`` alias is not judged here: the alias
    exists only on a queryset consumer code builds (a type's ``get_queryset``, the
    queryset handed to the set, a ``filter_queryset`` override), which the build never
    runs, so such a leaf resolves no target and its encode-only target is refused per
    request (``GLOBALID_UNVALIDATABLE``), as on a set no wired type serves.
    """
    reached = list(_served_reach(wired))
    for copies in (False, True):
        for root, filterset_cls, through in reached:
            for key, filter_instance in filterset_cls._filter_table().items():
                if (
                    not isinstance(filter_instance, GlobalIDFilter | GlobalIDMultipleChoiceFilter)
                    or (_expansion_record(filter_instance) is not None) is not copies
                    # A projected copy runs its child filter in the child set, asked there.
                    or isinstance(filter_instance, ProjectedChildFilter)
                    or not _decodes_before_binding(filter_instance)
                ):
                    continue
                for site in filterset_cls._globalid_decode_sites(filter_instance):
                    target = _globalid_target(site, stable=True)
                    if target is None:
                        continue
                    strategy = target.definition.effective_globalid_strategy
                    if strategy in ENCODE_ONLY_GLOBALID_STRATEGIES:
                        declaration = _leaf_declaration(filter_instance, filterset_cls)
                        request_key = "__".join(
                            [step.rpartition(".")[2] for step in through] + [key],
                        )
                        # The RelatedFilter attributes the leaf is reached across; empty
                        # for the wired set's own declaration.
                        routed = (*through, *declaration.through)
                        attribute = (
                            declaration.attribute
                            if declaration.attribute is not None
                            else f"{filterset_cls.__name__}.{key}"
                        )
                        route = (
                            f" ({attribute}, reached through RelatedFilter "
                            f"{', then '.join(routed)})"
                            if routed
                            else ""
                        )
                        type_name = target.definition.graphql_type_name
                        raise ConfigurationError(
                            f"Cannot finalize Django types: filterset "
                            f"{root.__qualname__} {'serves' if routed else 'declares'} "
                            f"GlobalID filter {request_key!r}{route} targeting "
                            f"{type_name}, whose "
                            f"globalid strategy is '{strategy}'. The '{strategy}' strategy "
                            "is encode-only (no decode path exists), so this filter input "
                            "could never validly consume the IDs its target emits. Remove "
                            "the filter, read its value in `method=`, or give "
                            f"{type_name} a decodable globalid strategy "
                            "(model / type / type+model).",
                        )


def _audit_filter_copies(wired: list[type[FilterSet]]) -> None:
    """Filter-only subpass 2.5: every filter a request copies survives a deep copy.

    django-filter deep-copies a ``FilterSet`` class's ``base_filters`` into each
    instance, and the package's request pipeline copies its published table
    (``filters/sets.py::FilterSet._publish_filters``: what ``cls.get_filters()``
    makes of the expansion, a consumer override's additions, borrowings, renames and
    in-place edits included), so a filter a deep copy refuses could serve no request.
    Every set a wired set serves is asked (``filters/inputs.py::_served_reach``: the
    wired set, and each set it reaches through a ``RelatedFilter``, which a nested
    branch or a projected leaf builds an instance of), and each filter of its
    published table (``filters/sets.py::FilterSet._filter_table``), its ``RelatedFilter``
    heads and flat copies included, is copied once through
    ``filters/base.py::copied_declared_filter``, which refuses the first one naming the
    set, the key it is published under and the ``RelatedFilter`` attributes it was
    reached through. A child filter an expansion copies along a path whose sets the
    child reaches back to never publishes as a table of its own; that copy refuses it
    (``filters/sets.py::_expand_related_filter``).
    """
    for _root, filterset_cls, through in _served_reach(wired):
        via = ", then ".join(through)
        for name, published in filterset_cls._filter_table().items():
            _ = copied_declared_filter(published, filterset_cls, name, via=via)


def _audit_filterset_subpass_2_5(wired: list[type[FilterSet]]) -> None:
    """Run every filter-only subpass-2.5 audit in order over the wired filtersets.

    1. ``_audit_filter_copies`` -- every filter of every published table a wired set
       serves survives the deep copy each request makes of it.
    2. ``_audit_unregistered_related_filter_targets`` -- every reachable
       ``RelatedFilter`` target must be registered.
    3. ``_audit_globalid_filter_strategies`` -- no ``GlobalIDFilter`` /
       ``GlobalIDMultipleChoiceFilter`` a wired set serves, its own or a reached set's,
       may decode against an encode-only (``callable`` / ``custom``) strategy.

    The copy audit runs first, so a filter no request can copy is refused before any
    audit asks it anything. The related-target audit runs before the GlobalID audit:
    an unregistered relation target makes the relation head unresolvable, so running
    it first keeps the GlobalID audit's target resolution operating on a validated
    relation graph.
    """
    _audit_filter_copies(wired)
    _audit_unregistered_related_filter_targets(wired)
    _audit_globalid_filter_strategies(wired)


def filterset_binder(helper_ledger: set[type[FilterSet]]) -> Callable[[], None]:
    """Return the filter family's phase-2.5 bind over ``helper_ledger``.

    The bind checks ``FilterInput[...]`` and ``filter_input_type(...)`` references for a
    wired owner and publishes generated classes in ``filters.inputs``. A loaded family
    enters the driver even when it has only helper references.
    """
    return partial(
        _bind_sidecar_sets,
        _SidecarBindingSpec(
            read_set=lambda definition: definition.filterset_class,
            expand_label_noun="filterset",
            related_noun="related-filter",
            bind_owner=_bind_filterset_owner,
            helper_ledger=helper_ledger,
            factory_cls=FilterArgumentsFactory,
            materialize=materialize_input_class,
            format_orphans=partial(
                _format_orphan_sets_error,
                family="FilterSet",
                helper="FilterInput[...] / filter_input_type(...)",
                meta_key="filterset_class",
            ),
            expand=_expand_filterset,
            post_expand_audit=_audit_filterset_subpass_2_5,
        ),
    )
