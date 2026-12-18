"""Order family's phase-2.5 binding: its expansion, its audit and its binder.

``types/finalizer.py::finalize_django_types`` reads ``_bind_sidecar_family`` off the
loaded ``orders`` package and calls it; a process that never imported the package
binds nothing. The shared subpass order is ``types/finalizer.py::_bind_sidecar_sets``.
"""

from __future__ import annotations

from functools import partial
from typing import TYPE_CHECKING

from django.db.models.constants import LOOKUP_SEP

from django_strawberry_framework.registry import registry
from django_strawberry_framework.types.finalizer import (
    _bind_orderset_owner,
    _bind_sidecar_sets,
    _format_orphan_sets_error,
    _SidecarBindingSpec,
)
from django_strawberry_framework.utils import introspection
from django_strawberry_framework.utils._narrowing import read_attr, require
from django_strawberry_framework.utils.permissions import declared_relation_text
from django_strawberry_framework.utils.relations import (
    descendant_relation_path,
    is_model_class,
    leading_relation_hops,
    require_relation_path,
)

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


def _reached(path: str, model: type[models.Model] | None) -> type[models.Model] | None:
    """Return the model ``path`` reaches from ``model``, ``None`` without one or off the relations."""
    if model is None:
        return None
    hops = leading_relation_hops(model, path)
    return hops[-1].target_model if len(hops) == len(path.split(LOOKUP_SEP)) else None


def _audit_related_order_targets(wired: Sequence[type[OrderSet]]) -> None:
    """Orders subpass 2.5: every ``RelatedOrder`` a wired set reaches is a relation its target scopes.

    The walk starts at each wired set with the model of each type serving it (the
    model its paths resolve against, spec-028 Decision 8) and crosses every
    declaration, transitively, under the two readings a term through it has
    (``OrderSet._active_order_terms``): its relations as declared, from the model the
    walk reached, and every hop continued down to its target's multi-table-inheritance
    descendant (``OrderSet._continued_order_path``). A declaration either reading
    resolves passes; ``utils/relations.py::require_relation_path`` refuses one neither
    does, naming the declared reading's model while it lasts.
    ``orders/sets.py::_require_scoped_order_target`` refuses a target bound to a type
    whose rows the hop cannot read as the reached model's, judged on the declared
    reading when it resolves, else on the continued one. ``OrderSet._scoped_hops``
    asks the same at every apply, for an order applied directly to a queryset or a
    target bound after this pass. Every target it reads was resolved at subpass 2
    (``_expand_orderset``). A ``None`` target expands nothing; cyclic declarations end
    at a ``(set, model, model)`` already walked.
    """
    pending: list[tuple[type[OrderSet], type[models.Model] | None, type[models.Model] | None]] = [
        (set_cls, definition.model, definition.model)
        for _type_cls, definition in registry.iter_definitions()
        if (set_cls := definition.orderset_class) is not None and set_cls in wired
    ]
    seen = set(pending)
    while pending:
        orderset_cls, model, descended = pending.pop()
        for name, related in orderset_cls.related_orders.items():
            relation = declared_relation_text(name, related)
            target = related.orderset
            # The target's ``Meta.model``, read as ``orders/sets.py::_order_join_path`` reads it.
            target_model = introspection.mro_attr(read_attr(target, "Meta", None), "model")
            continued = (
                descendant_relation_path(descended, relation, target_model)
                if descended is not None and is_model_class(target_model)
                else relation
            )
            reached, further = _reached(relation, model), _reached(continued, descended)
            if reached is None and further is None:
                _ = require_relation_path(
                    ("OrderSet", "RelatedOrder"),
                    orderset_cls,
                    name,
                    relation,
                    require(model or descended, is_model_class),
                )
            if reached is not None:
                _ = _require_scoped_order_target(orderset_cls, name, relation, reached, target)
            elif further is not None:
                _ = _require_scoped_order_target(orderset_cls, name, continued, further, target)
            if target is not None and (walk := (target, reached, further)) not in seen:
                seen.add(walk)
                pending.append(walk)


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
