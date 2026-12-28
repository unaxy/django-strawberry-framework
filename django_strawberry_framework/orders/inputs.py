"""Order input namespace, direction enum, and input-data adapters.

Generated order input classes MUST become real globals of this module
because ``strawberry.lazy("django_strawberry_framework.orders.inputs")``
resolves through ``module.__dict__`` (spec-028 Decision 9). This module
pairs the constant (``INPUTS_MODULE_PATH``) and the public direction enum
(``Ordering``) with the module-global materialization / ledger /
namespace-clear trio (``materialize_input_class`` / ``_materialized_names`` /
``clear_order_input_namespace``), the input-data adapters
(``_build_input_fields`` / ``normalize_input_value``), the
``Meta.fields = "__all__"`` helper (``_get_concrete_field_names_for_order``),
and the per-(orderset, attr) provenance ledger (``_field_specs``).

``utils/inputs.py::make_set_input_namespace`` registers ``clear_order_input_namespace``
into ``registry.clear()`` (owner ``orders.input_namespace``,
``before_bind=True``). The separate ``_helper_referenced_ordersets`` ledger
in ``orders/__init__.py`` clears through its own registration (owner
``orders.helper_references``) per spec-028 Decision 9 -- not via a
cycle-safe local import inside ``TypeRegistry.clear``.
"""

from __future__ import annotations

import enum
from typing import TYPE_CHECKING

import strawberry
from django.db.models import F

from django_strawberry_framework.exceptions import ConfigurationError
from django_strawberry_framework.sets_mixins import undeclared_branch_refusal
from django_strawberry_framework.utils import introspection
from django_strawberry_framework.utils._narrowing import require_instance
from django_strawberry_framework.utils.input_values import RELATED, ActiveField, iter_active_fields
from django_strawberry_framework.utils.inputs import (
    GeneratedInputFieldSpec,
    emit_set_input_field_triples,
    make_set_input_namespace,
)
from django_strawberry_framework.utils.permissions import declared_relation_text
from django_strawberry_framework.utils.relations import (
    carrier_backed_link,
    is_model_class,
    is_stored_column,
)

from .base import RelatedOrder

if TYPE_CHECKING:
    from collections.abc import Callable

    from django.db.models.expressions import BaseExpression, OrderBy

    from django_strawberry_framework.types.definition import DjangoTypeDefinition
    from django_strawberry_framework.utils.inputs import MaterializeFn

    from .sets import OrderSet

INPUTS_MODULE_PATH: str = "django_strawberry_framework.orders.inputs"


@strawberry.enum
class Ordering(enum.Enum):
    """Direction enum for ordering leaves per spec-028 Decision 5.

    Members map one-to-one to Django ``OrderBy`` expressions via
    ``resolve(value)``. ``NULLS_FIRST`` / ``NULLS_LAST`` variants set the
    matching Django sentinel kwarg to ``True``; the bare ``ASC`` / ``DESC``
    members set BOTH ``nulls_first`` and ``nulls_last`` to ``None`` so the
    database's default null-ordering applies (per spec-028 Decision 5's
    True-or-None semantics).

    Portability note: a bare ``ASC`` / ``DESC`` over a NULLABLE column defers
    NULL placement to the backend - SQLite and MySQL sort NULLs first on
    ``ASC`` and last on ``DESC``; Postgres sorts them last on ``ASC`` and first
    on ``DESC`` - so the NULL partition (and thus the page boundaries of a
    connection paged over a nullable column) differs across databases.
    This does NOT break cursor stability WITHIN one
    backend (positional cursors only need a stable order across requests on the
    same database); use the explicit ``ASC_NULLS_FIRST`` / ``ASC_NULLS_LAST``
    (and ``DESC_*``) variants for a backend-independent NULL partition.
    """

    ASC = "ASC"
    DESC = "DESC"
    ASC_NULLS_FIRST = "ASC_NULLS_FIRST"
    ASC_NULLS_LAST = "ASC_NULLS_LAST"
    DESC_NULLS_FIRST = "DESC_NULLS_FIRST"
    DESC_NULLS_LAST = "DESC_NULLS_LAST"

    @property
    def is_ascending(self) -> bool:
        """Whether the direction is ascending.

        ``resolve`` uses this decision to order an expression, and
        ``OrderSet._resolve_order_expressions`` uses it to select Min or Max
        for a to-many term.
        """
        return self.name.startswith("ASC")

    def resolve(self, value: str | BaseExpression) -> OrderBy:
        """Translate this direction into a Django ``OrderBy`` expression.

        ``value`` is the ORM field path (e.g. ``"title"`` or
        ``"shelf__code"``), read as ``F(value)``, or an expression ordered as
        it is. The result is ``<value>.asc(...)`` or ``<value>.desc(...)`` with
        ``nulls_first`` / ``nulls_last`` sentinels derived from the enum
        member's name. The ``True``-or-``None`` ternary matches Django's
        sentinel semantics: passing ``None`` lets the database choose, while
        ``True`` forces the corresponding clause.
        """
        nulls_first = True if "NULLS_FIRST" in self.name else None
        nulls_last = True if "NULLS_LAST" in self.name else None
        expression = F(value) if isinstance(value, str) else value
        if self.is_ascending:
            return expression.asc(nulls_first=nulls_first, nulls_last=nulls_last)
        return expression.desc(nulls_first=nulls_first, nulls_last=nulls_last)


# The shared namespace reset clears this family's ledger and field specs.
# A field spec is addressed by ``(OrderSet subclass, Python input name)``.
# The shared reset leaves materialized classes in the module for lazy references.
# ``OrderSet._active_permission_targets`` also reads the field specs.
# The helper references clear through their own ``orders.helper_references`` registration.
_materialized_names: dict[str, type[object]]
_field_specs: dict[tuple[type[object], str], GeneratedInputFieldSpec]
materialize_input_class: MaterializeFn
clear_order_input_namespace: Callable[[], None]
_materialized_names, _field_specs, materialize_input_class, clear_order_input_namespace = (
    make_set_input_namespace(INPUTS_MODULE_PATH, "OrderSet", owner="orders.input_namespace")
)


def _get_concrete_field_names_for_order(model: object) -> list[str]:
    """Return the field names ``Meta.fields = "__all__"`` publishes as order leaves for ``model``.

    Backs ``OrderSet._expand_meta_fields`` when ``Meta.fields = "__all__"``
    per spec-028 Decision 3. Django's ``Options.fields`` already holds only
    the forward non-many-to-many fields, and ``utils/relations.py::is_stored_column``
    (Django's ``Options.concrete_fields``) keeps the ones with a database
    column. The one column-less field kept is a
    forward ``ForeignObject`` that is not a ``ForeignKey``
    (``utils/relations.py::carrier_backed_link``), whose value is its
    carrier columns and whose term orders by them
    (``utils/relations.py::order_column_paths``).

    Returned list includes scalar columns, forward ``ForeignKey`` /
    ``OneToOneField`` columns (their ``<field>_id`` column) and forward
    ``ForeignObject`` links, in model field order; it excludes reverse
    relations, M2M managers, ``GenericRelation`` and ``GenericForeignKey``.
    """
    if not is_model_class(model):
        raise ConfigurationError(
            f"Expected a Django Model class with '_meta.fields'; "
            f"got {introspection.kind(model)} ({model!r}).",
        )
    return [
        f.name
        for f in model._meta.fields
        if is_stored_column(f) or carrier_backed_link(f) is not None
    ]


def _build_input_fields(
    orderset_cls: type[OrderSet],
    owner_definition: DjangoTypeDefinition | None = None,
) -> list[tuple[str, object, dict[str, object]]]:
    """Emit optional direction fields and related-input references for expanded members.

    A related branch whose target resolves to ``None`` is omitted. The shared emitter records
    each published field's Python name and Django source path. For ``shelf__code`` these are
    ``shelf_code`` and ``shelf__code``. Strawberry's default schema converter exposes
    ``shelfCode``.

    Mirror of ``filters/inputs.py::_build_input_fields`` with three
    deliberate simplifications: no per-field operator-bag class build
    (every leaf is ``Ordering | None``), no ``_build_logic_fields`` call
    (no ``and_`` / ``or_`` / ``not_`` operator bag on the order side),
    no ``HIDE_FLAT_FILTERS`` skip (the order side does not expose flat
    ``*__lookup`` paths through ``django-filter`` expansion).

    Terms and permission gates read a branch from ``related_orders``, so one a
    ``get_fields()`` override adds, renames or replaces is refused.
    """
    # The shared factory hook accepts an owner definition. Order leaves have the fixed
    # ``Ordering | None`` type (spec-028 Decision 5).
    del owner_definition
    fields = orderset_cls.get_fields()
    for name, published in fields.items():
        declaration = orderset_cls.related_orders.get(name)
        if published is not declaration:
            raise undeclared_branch_refusal(
                orderset_cls,
                name,
                published,
                declared=declaration is not None,
                words=(
                    "OrderSet",
                    "get_fields",
                    "RelatedOrder",
                    "term",
                ),
            )
    return emit_set_input_field_triples(
        orderset_cls,
        list(fields.items()),
        related_of=lambda top_name, entry: (
            None if entry is None else (entry.orderset, declared_relation_text(top_name, entry))
        ),
        leaf_of=lambda top_name, _python_attr, _entry: (Ordering | None, top_name),
        module_path=INPUTS_MODULE_PATH,
        field_specs=_field_specs,
    )


def normalize_input_value(
    orderset_cls: type[OrderSet],
    input_value: object,
) -> list[tuple[str, Ordering | None]]:
    """Flatten supplied order directions into ``(django_source_path, Ordering)`` pairs.

    Read a Strawberry input dataclass or a dictionary of Python input names.
    Concatenate a top-level list in element order. A supplied related branch prefixes
    each emitted child path with its declared Django relation path (spec-028 Decision 8).
    Omitted fields, ``None`` and ``strawberry.UNSET`` contribute no term. A supplied key
    that names no order input field raises ``ConfigurationError``, and so does a value,
    at the top or under a related branch, that is not a list, a dict or a dataclass
    instance (``iter_active_fields``).

    An omitted field and an explicit GraphQL ``null`` direction have
    identical no-op semantics: neither contributes an ordering term
    nor fires that field's permission gate.

    Mirror of ``filters/inputs.py::normalize_input_value`` with the
    operator-bag layer removed (no ``GlobalIDFilter`` /
    ``BaseCSVFilter`` / ``RangeFilter`` / ``ChoiceFilter`` /
    ``ListFilter`` branches -- ordering has no leaf-shape divergence
    per spec-028 Decision 5).

    The dataclass-vs-dict walk, the top-level ``list[<T>]`` flattening, the
    inactive-value skip, the ``_field_specs`` lookup, and the
    leaf-vs-related classification are the shared traversal mechanics owned by
    ``utils/input_values.py::iter_active_fields``, driven by the family's ONE
    canonical traversal config, ``OrderSet._permission.traversal`` -- the same
    object the permission walkers classify through. This function
    owns the order-specific recursion and direction handling.
    ``handle_top_level_list`` is set on the family config because the
    resolver-facing order argument shape is ``list[<T>OrderInputType] | None``.
    """
    result: list[tuple[str, Ordering | None]] = []
    # Direct input can arrive before the factory emits field metadata. Build it on
    # the first supplied value so shorthand and related paths can be expanded.
    for field in _ensure_field_specs(orderset_cls, input_value):
        if field.spec is None:
            raise ConfigurationError(
                f"OrderSet {orderset_cls.__qualname__}: {field.python_attr!r} is not an "
                "order input field; it would apply nothing.",
            )
        if field.kind == RELATED:
            # ``RelatedOrder`` branch -- recurse into the target orderset and
            # prefix every child path with this branch's django source path.
            # ``related_orders`` holds only the ``RelatedOrder`` declarations the
            # metaclass collected (``sets_mixins.py::collect_related_declarations``).
            child_orderset = require_instance(field.related_obj, RelatedOrder).orderset
            if child_orderset is None:
                continue
            prefix = field.spec.django_source_path
            for child_path, child_dir in normalize_input_value(child_orderset, field.raw_value):
                result.append((f"{prefix}__{child_path}", child_dir))
        else:
            # Leaf -- ``raw_value`` is an ``Ordering`` member (``None`` was
            # already skipped as inactive by the classifier).
            if not isinstance(field.raw_value, Ordering):
                owner_name = orderset_cls.__qualname__
                raise ConfigurationError(
                    f"OrderSet {owner_name} received invalid order direction "
                    f"{field.raw_value!r} for field {field.python_attr!r}; "
                    f"expected an Ordering enum member.",
                )
            result.append((field.spec.django_source_path, field.raw_value))
    return result


def _ensure_field_specs(orderset_cls: type[OrderSet], input_value: object) -> list[ActiveField]:
    """Populate provenance before direct normalization or permission checks; return the fields.

    Specs are built only when a supplied field has none, so a published owner reads no
    other owner's entries. The supplied-value gate is answered THROUGH the family
    classifier -- ``orderset_cls._permission.traversal`` drives
    ``iter_active_fields`` here exactly as it drives ``normalize_input_value``
    and the permission walkers -- so every grammar fact (the top-level-list
    shape) is read only from ``orderset_cls._permission``; a gate that
    disagreed with the normalizer would skip spec building and silently
    discard the very fields the gates fired for. The classified fields come back, walked
    again only when specs were just built, so the normalizer reads this one walk.
    """
    traversal = orderset_cls._permission.traversal
    fields = iter_active_fields(orderset_cls, input_value, traversal) or []
    if all(field.spec is not None for field in fields):
        return fields
    if callable(getattr(orderset_cls, "get_fields", None)):
        _ = _build_input_fields(orderset_cls)
    return iter_active_fields(orderset_cls, input_value, traversal) or []
