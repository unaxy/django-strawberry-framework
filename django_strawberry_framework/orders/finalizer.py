"""Order family's phase-2.5 binding: its expansion, its audit and its binder.

``types/finalizer.py::finalize_django_types`` reads ``_bind_sidecar_family`` off the
loaded ``orders`` package and calls it; a process that never imported the package
binds nothing. The shared subpass order is ``types/finalizer.py::_bind_sidecar_sets``.
"""

from __future__ import annotations

from functools import partial
from typing import TYPE_CHECKING

from django_strawberry_framework.registry import registry
from django_strawberry_framework.types.finalizer import (
    _bind_orderset_owner,
    _bind_sidecar_sets,
    _format_orphan_sets_error,
    _SidecarBindingSpec,
)
from django_strawberry_framework.utils import introspection
from django_strawberry_framework.utils.relations import require_relation_path

from .factories import OrderArgumentsFactory
from .inputs import materialize_input_class
from .sets import _require_scoped_order_target

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence

    from django.db import models

    from .sets import OrderSet


def _expand_orderset(orderset_cls: type[OrderSet]) -> None:
    """Expand an orderset and resolve every related target it reaches.

    The field map can retain unresolved declarations. Read each reachable
    target here so its import failure is attributed to the wired root by
    the expansion pass.
    """
    _ = orderset_cls.get_fields()
    pending, seen = [orderset_cls], {orderset_cls}
    while pending:
        for related in pending.pop().related_orders.values():
            target = related.orderset
            if target is not None and target not in seen:
                seen.add(target)
                pending.append(target)


def _audit_related_order_targets(wired: Sequence[type[OrderSet]]) -> None:
    """Orders subpass 2.5: every ``RelatedOrder`` a wired set reaches is a relation its target scopes.

    The walk starts at each wired set with the model of each type serving it (the
    model its paths resolve against, spec-028 Decision 8) and crosses every
    declaration, transitively, with the model that declaration's relation reached:
    ``utils/relations.py::require_relation_path`` refuses a ``field_name`` that is
    not a path of relations, and ``orders/sets.py::_require_scoped_order_target`` a
    target bound to a type whose rows the hop cannot read as the reached model's.
    ``OrderSet._scoped_hops`` asks the same at every apply, for an order applied
    directly to a queryset or a target bound after this pass. Every target it reads
    was resolved at subpass 2 (``_expand_orderset``). A ``None`` target
    expands nothing; cyclic declarations end at a ``(set, model)`` already walked.
    """
    pending: list[tuple[type[OrderSet], type[models.Model]]] = [
        (set_cls, definition.model)
        for _type_cls, definition in registry.iter_definitions()
        if (set_cls := definition.orderset_class) is not None and set_cls in wired
    ]
    seen = set(pending)
    while pending:
        orderset_cls, model = pending.pop()
        for name, related in orderset_cls.related_orders.items():
            relation = (
                name if related.field_name is None else introspection.text(related.field_name)
            )
            reached = require_relation_path(
                ("OrderSet", "RelatedOrder"),
                orderset_cls,
                name,
                relation,
                model,
            )
            target = related.orderset
            _ = _require_scoped_order_target(orderset_cls, name, relation, reached, target)
            if target is not None and (target, reached) not in seen:
                seen.add((target, reached))
                pending.append((target, reached))


def orderset_binder(helper_ledger: set[type[OrderSet]]) -> Callable[[], None]:
    """Return the order family's phase-2.5 bind over ``helper_ledger``.

    The bind checks ``OrderInput[...]`` and ``order_input_type(...)`` references for a
    wired owner and publishes generated classes in ``orders.inputs``. A loaded family
    enters the driver even when it has only helper references.
    """
    return partial(
        _bind_sidecar_sets,
        _SidecarBindingSpec(
            read_set=lambda definition: definition.orderset_class,
            expand_label_noun="orderset",
            related_noun="related-order",
            bind_owner=_bind_orderset_owner,
            helper_ledger=helper_ledger,
            factory_cls=OrderArgumentsFactory,
            materialize=materialize_input_class,
            format_orphans=partial(
                _format_orphan_sets_error,
                family="OrderSet",
                helper="OrderInput[...] / order_input_type(...)",
                meta_key="orderset_class",
            ),
            expand=_expand_orderset,
            post_expand_audit=_audit_related_order_targets,
        ),
    )
