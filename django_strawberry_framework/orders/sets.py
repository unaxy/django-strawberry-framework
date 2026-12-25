"""``OrderSet`` + ``OrderSetMetaclass`` - declaration, validation, and the apply pipeline.

The metaclass is a direct port of
``django_graphene_filters/orderset.py::OrderSetMetaclass``: inherited
declarations are collected through the shared
``sets_mixins.py::collect_related_declarations`` walk; ``OrderSet`` mixes the
cookbook's cycle-safe ``get_fields`` (the Layer-4 expansion) over
``ClassBasedTypeNameMixin`` from ``..sets_mixins``.

On top of that skeleton the module carries:

- The ``"__all__"`` expansion via the
  ``_get_concrete_field_names_for_order`` walk, narrowed by
  ``Meta.exclude`` as the filter family narrows it.
- The order-expression builder (``_resolve_order_expressions``): a term
  ending on a forward ``ForeignObject`` orders by each of its carrier
  columns (``utils/relations.py::order_column_paths``), a to-many term by a
  ``Min`` / ``Max`` aggregate, and a term reading a related row a type hides
  as a missing one.
- The resolver-facing classmethod pair ``apply_sync`` /
  ``apply_async`` (no ``apply(...)`` dispatcher per spec-028 Decision 8).
- The classmethod permission pipeline, inherited from
  ``ActiveInputPermissionMixin`` (``_run_permission_checks`` /
  ``_active_permission_targets`` / ``_request_from_info``) that drives
  active-input-only per-field ``check_<field>_permission`` dispatch per
  spec-028 Decision 8.
- ``_normalize_input`` emits flat path and direction pairs. ``get_flat_orders``
  copies the list before ``_resolve_order_expressions`` builds Django expressions.
"""

from __future__ import annotations

from collections import OrderedDict
from collections.abc import Callable
from typing import TYPE_CHECKING, ClassVar, NamedTuple, TypeVar

from asgiref.sync import sync_to_async
from django.db import models
from django.db.models.constants import LOOKUP_SEP
from typing_extensions import override

from django_strawberry_framework.exceptions import ConfigurationError, PathResolutionError
from django_strawberry_framework.optimizer.predicates import (
    correlates_joined_rows,
    visible_row_exists,
    visible_value,
)
from django_strawberry_framework.sets_mixins import (
    ActiveInputPermissionAttrs,
    ActiveInputPermissionMixin,
    ClassBasedTypeNameMixin,
    SetLifecycleAttrs,
    collect_related_declarations,
    expanded_once,
    reject_captured_branches,
    reject_unknown_exclude_names,
    require_field_names,
    require_sweep_model,
    should_cache_expansion,
)
from django_strawberry_framework.utils import introspection
from django_strawberry_framework.utils.input_values import SetInputTraversal
from django_strawberry_framework.utils.inputs import (
    plain_set_meta_fields,
    read_set_meta_fields,
    reject_unknown_meta_keys,
)
from django_strawberry_framework.utils.permissions import (
    _set_model,
    declared_relation_text,
    set_bound_type,
    walk_declared_relation_path,
)
from django_strawberry_framework.utils.querysets import (
    apply_type_visibility_async,
    apply_type_visibility_sync,
    model_for,
    related_queryset,
    relation_target_type,
)
from django_strawberry_framework.utils.relations import (
    classify_path,
    descendant_relation_path,
    field_named_path,
    is_model_class,
    leading_relation_hops,
    order_column_paths,
    relation_path_target,
)
from django_strawberry_framework.utils.relations import (
    path_traverses_to_many as _path_traverses_to_many,
)
from django_strawberry_framework.utils.strings import flatten_lookup_path

from .base import RelatedOrder
from .inputs import (
    Ordering,
    _ensure_field_specs,
    _field_specs,
    _get_concrete_field_names_for_order,
    normalize_input_value,
)

if TYPE_CHECKING:
    from django.db.models.expressions import OrderBy

    from django_strawberry_framework.types.base import DjangoType
    from django_strawberry_framework.types.definition import DjangoTypeDefinition
    from django_strawberry_framework.utils.permissions import DeclaredHop
    from django_strawberry_framework.utils.typing import ModelField

_M = TypeVar("_M", bound=models.Model)
#: The rows a scoping ``DjangoType``'s ``get_queryset`` lets one request see, per type.
_VisibleRows = Callable[["type[DjangoType]"], "models.QuerySet[models.Model]"]

#: Recourse for an async-only ``get_queryset`` behind a related order term on ``apply_sync``.
_ORDER_ASYNC_RECOURSE = (
    "A related order term reads its target type's get_queryset; await "
    "OrderSet.apply_async from an async resolver instead, or redefine get_queryset "
    "as a sync method."
)


class _OrderTerm(NamedTuple):
    """One active order term: its position, declared and resolved paths, direction and field.

    ``resolved_path`` is ``declared_path`` continued through an inherited column's parent
    link where only that spelling resolves; ``terminal`` is the field it ends on, the
    ``terminal`` of the one ``classify_path`` that validates it.
    """

    position: int
    declared_path: str
    resolved_path: str
    direction: Ordering
    terminal: ModelField


def _classify_declared_path(model: object, field_path: str) -> None:
    """Validate a ``Meta.fields`` path against ``Meta.model``, raising ``PathResolutionError``.

    A ``model`` that is not a model class resolves no segment, so it is refused as
    ``classify_path`` refuses a model lacking the path's first segment.
    """
    if not is_model_class(model):
        raise PathResolutionError(model, field_path, field_path.split(LOOKUP_SEP, maxsplit=1)[0])
    _ = classify_path(model, field_path)


def _require_scoped_order_target(
    owner: type[object],
    declared_attr: str,
    relation: str,
    reached: type[models.Model],
    target: type[object] | None,
) -> type[DjangoType] | None:
    """Return the type ``target`` is bound to, refusing one whose model the hop cannot scope by.

    A declared hop orders by the rows of the type its target set is bound to
    (``OrderSet._scoped_hops``), tested against the row the hop's join reached by
    primary key, or by the link columns of a relation keyed by others
    (``optimizer/predicates.py::visible_row_exists``), so that type's
    model must be one whose rows that test reads as rows of ``reached``
    (``optimizer/predicates.py::correlates_joined_rows``): ``reached``'s concrete
    model, a proxy, or a multi-table-inheritance parent or child keyed by the same
    column. Any other model's rows decide which joined rows read as hidden, so a
    row the reached model's own type hides orders its parent. An unbound target
    (or ``None``) answers for nothing: the hop reads the relation's own type.
    """
    scope = set_bound_type(target)
    if target is None or scope is None:
        return None
    scope_model = model_for(scope)
    if correlates_joined_rows(reached, scope_model):
        return scope
    raise ConfigurationError(
        f"OrderSet {owner.__qualname__}: RelatedOrder {declared_attr!r} has field_name "
        f"{relation!r}, which reaches {reached.__qualname__}, but its target OrderSet "
        f"{target.__qualname__} is bound to {scope.__qualname__}, whose model is "
        f"{scope_model.__qualname__}. A RelatedOrder's target OrderSet must be bound to a "
        f"type of {reached.__qualname__}, a proxy of it, or a multi-table-inheritance "
        "parent or child of it keyed by the same column.",
    )


#: The ``Meta`` keys an ``OrderSet`` reads (``OrderSet._expand_meta_fields``); a class
#: body's own ``Meta`` declaring any other key is refused at class creation.
_ALLOWED_ORDERSET_META_KEYS: frozenset[str] = frozenset({"model", "fields", "exclude"})


def _order_join_path(model: type[models.Model], hop: DeclaredHop) -> str:
    """Read the declaration's path from ``model``, continued to its descendant target set."""
    relation = declared_relation_text(hop.declared_attr, hop.related_obj)
    target = _set_model(hop.target)
    return (
        descendant_relation_path(model, relation, target) if is_model_class(target) else relation
    )


class OrderSetMetaclass(type):
    """Metaclass for collection and first-owner binding of ``RelatedOrder`` declarations.

    The collector gives class-local declarations precedence over inherited declarations
    and carries shadowing across bases. Each declaration keeps its first owning class,
    including when a subclass inherits it.
    """

    def __new__(
        cls: type[OrderSetMetaclass],
        name: str,
        bases: tuple[type[object], ...],
        attrs: dict[str, object],
    ) -> OrderSetMetaclass:
        """Collect and bind declarations during class construction."""
        # A class body declaring its own ``Meta`` declares only the keys the
        # expansion reads; a misspelt key (``fiels``) would otherwise narrow nothing.
        if "Meta" in attrs:
            _ = reject_unknown_meta_keys(
                f"OrderSet {name}",
                attrs["Meta"],
                _ALLOWED_ORDERSET_META_KEYS,
            )
        new_class = super().__new__(cls, name, bases, attrs)

        # Collect bases in reverse so earlier bases take precedence, then apply class-local overrides.
        _ = collect_related_declarations(
            new_class,
            bases,
            own_items=attrs.items(),
            declaration_type=RelatedOrder,
            collection_attr="related_orders",
            inherit_from_bases=True,
        )
        return new_class


class OrderSet(ClassBasedTypeNameMixin, ActiveInputPermissionMixin, metaclass=OrderSetMetaclass):
    """Consumer-facing ``OrderSet`` foundation.

    Layer-3 + Layer-4 + resolver-API port of
    ``django_graphene_filters/orderset.py::AdvancedOrderSet``. Inherits
    ``type_name_for`` from ``ClassBasedTypeNameMixin`` (the shared
    ``{cls.__name__}InputType`` naming rule), the Decision-8 permission
    facade from ``ActiveInputPermissionMixin``, and its
    ``related_orders`` collection via ``OrderSetMetaclass``.

    The resolver-facing surface is the classmethod pair ``apply_sync`` /
    ``apply_async`` per spec-028 Decision 8. Each carries ``info``
    end-to-end so per-field ``check_<field>_permission`` gates and
    active-input-only scope run consistently. There is **no**
    ``apply(...)`` dispatcher (spec-028 Decision 8): the
    ``SyncMisuseError`` an async-only related order target raises out of
    ``apply_sync`` is already a ``RuntimeError`` naming ``apply_async``,
    so there is no second spelling for a dispatcher to translate.

    The order side does NOT override ``_field_type_suffix`` -- the
    cookbook's upstream ``AdvancedOrderSet`` keeps the default
    ``"InputType"`` for both root and per-field suffixes (the cookbook
    declares both explicitly at the same value; this port relies on the
    mixin defaults instead). This is the deliberate divergence from
    ``FilterSet`` (which overrides to ``"FilterInputType"`` for the
    per-field operator-bag types); the order side has no per-field
    operator bag.
    """

    # Binding seam - populated by ``finalize_django_types`` phase 2.5 per
    # spec-028 Decision 6 and read only as the class's own slot
    # (``utils/permissions.py::set_bound_definition``), so a subclass is
    # unbound until a ``DjangoType`` wires it. Same shape as the filter side's
    # ``FilterSet._owner_definition``.
    _owner_definition: DjangoTypeDefinition | None = None

    # The name-keyed ``RelatedOrder`` declarations ``OrderSetMetaclass`` stores on every
    # class it builds (``sets_mixins.py::collect_related_declarations``, an ``OrderedDict``).
    # Annotation only: the metaclass is the one writer.
    related_orders: ClassVar[dict[str, RelatedOrder]]

    # Cached field expansion for this class.
    _expanded_fields: ClassVar[OrderedDict[str, RelatedOrder | None] | None] = None
    # Expansion reentry-guard slot (named by ``_lifecycle.guard``):
    # ``sets_mixins.expanded_once`` sets it around ``get_fields``'s build and
    # clears it in a ``finally``. No reentry branch reads it, because the
    # build never re-enters ``get_fields`` -- ``_expand_meta_fields`` expands
    # this class's own ``Meta.fields`` and never calls ``get_fields`` on a
    # ``RelatedOrder`` target -- so the order side passes no ``on_reentry``.
    _is_expanding_fields: ClassVar[bool] = False

    # The single source for the lifecycle attr names ``get_fields`` (via
    # ``expanded_once``) and ``registry.clear()`` (via
    # ``clear_order_input_namespace``'s ``binding_attrs``) reference, instead of
    # re-spelling the tuple.
    # Mirrors ``FilterSet._lifecycle`` with the order-side slot names.
    _lifecycle: ClassVar[SetLifecycleAttrs] = SetLifecycleAttrs(
        owner="_owner_definition",
        cache="_expanded_fields",
        guard="_is_expanding_fields",
    )

    # The permission-facade config, shared with ``FilterSet`` through
    # ``ActiveInputPermissionMixin``. Order inputs are a top-level list with
    # ``UNSET`` / ``None`` for omitted fields, no operator-bag logic keys.
    _permission: ClassVar[ActiveInputPermissionAttrs] = ActiveInputPermissionAttrs(
        family_label="OrderSet",
        target_attr="orderset",
        traversal=SetInputTraversal(
            field_specs=_field_specs,
            related_attr="related_orders",
            handle_top_level_list=True,
        ),
    )

    @classmethod
    def get_fields(cls) -> OrderedDict[str, RelatedOrder | None]:
        """Return ``Meta.fields`` expansion merged with ``related_orders``.

        Each class reads its own cached expansion. Cache publication requires the class's
        own ``related_orders`` map and the absence of strings in the declarations' raw ``_orderset``
        slots.

        ``Meta.fields = "__all__"`` expands via
        ``_get_concrete_field_names_for_order``
        (spec-028 Decision 3), narrowed by ``Meta.exclude``
        (``_expand_meta_fields``); a declared ``RelatedOrder`` is merged after
        that narrowing, so an exclude naming one is refused there.
        """

        def _build() -> OrderedDict[str, RelatedOrder | None]:
            fields = cls._expand_meta_fields()
            fields.update(cls.related_orders)
            reject_captured_branches(
                cls,
                cls.related_orders,
                family=OrderSet,
                related_attr="related_orders",
                target_attr="orderset",
                reached_paths=lambda target: target._expand_meta_fields().keys(),
            )

            if should_cache_expansion(cls, related_attr="related_orders", target_slot="_orderset"):
                cls._expanded_fields = fields
            return fields

        # The class-level expansion cache + reentry-guard skeleton is shared with
        # ``FilterSet.get_filters`` through ``sets_mixins.expanded_once``.
        # The order side passes no ``on_reentry``: its
        # expansion never re-enters ``get_fields`` (the filter side's
        # self-referential-cycle fallback has no order analogue).
        return expanded_once(
            cls,
            cache_attr=cls._lifecycle.cache,
            guard_attr=cls._lifecycle.guard,
            build=_build,
        )

    @classmethod
    def _expand_meta_fields(cls) -> OrderedDict[str, RelatedOrder | None]:
        """Expand ``Meta.fields`` minus ``Meta.exclude`` into an ``OrderedDict`` keyed by field name.

        The ``"__all__"`` shorthand (spec-028 Decision 3) includes every column-backed
        model field and each forward ``ForeignObject`` link, which orders by its carrier
        columns. The sweep covers forward FK columns and omits M2M managers, reverse
        relations and generic relations. ``read_set_meta_fields`` expands unordered ``set``
        and ``frozenset`` declarations in one order under every ``PYTHONHASHSEED``, using
        ``utils/canonical.py::canonical_sort_key``. A mapping contributes its keys as field
        names.

        ``Meta.exclude`` narrows the expansion the way it narrows the filter
        family's (``filters/sets.py::FilterSet.get_fields``): a name it lists
        is dropped from the ``"__all__"`` sweep (the primary key included) or
        from the declared names, by exact name; ``Meta.exclude`` with no
        ``Meta.fields`` is the ``"__all__"`` sweep minus the excluded names,
        so it needs ``Meta.model`` too (``sets_mixins.py::require_sweep_model``).
        A declared ``RelatedOrder`` is published whatever the exclude says, so
        excluding one is refused (disable an inherited one with ``name = None``),
        and so is a name that is no field of ``Meta.model`` and no ``Meta.fields``
        entry (``sets_mixins.py::reject_unknown_exclude_names``); a model-less set
        has no field names to check the rest against. ``_read_meta_exclude`` owns
        its shape gate.

        Two declaration contracts are enforced at this gate:

        - ``meta_fields`` must be a RE-READABLE collection (any
          ``collections.abc.Collection`` that is not a text atom: list /
          tuple / set / frozenset / dict / dict view / ``range`` / a custom
          collection). An uncached expansion can re-read the collection.
        - Every entry is a field-name STRING, model or no model. A
          model-less related-only set defers path validation to the
          concrete ``queryset.model`` at apply time, but the entry type is
          checked here so a ``None`` / bytes / non-hashable entry raises the
          typed declaration error instead of silently landing in the
          expansion (or raising raw ``TypeError`` from the dict write). A
          ``str`` subclass (a ``StrEnum`` member) is a string: the shared
          reader has already read it as the plain text it spells
          (``utils/inputs.py::plain_set_meta_fields``), so the shared
          exact-``str`` gate (``sets_mixins.py::require_field_names``) sees only
          the entries that are not strings at all.
        """
        fields: OrderedDict[str, RelatedOrder | None] = OrderedDict()
        meta = introspection.mro_attr(cls, "Meta", None)
        meta_fields = read_set_meta_fields(meta)
        excluded = cls._read_meta_exclude(meta)
        if meta_fields is None and excluded is None:
            return fields
        sweep = meta_fields == "__all__" or meta_fields is None
        if sweep:
            model = require_sweep_model(
                cls,
                introspection.mro_attr(meta, "model", None),
                fields_declared=meta_fields is not None,
                noun="order",
            )
            listed: list[str] = []
        else:
            listed = require_field_names(
                cls,
                meta_fields,
                subject="OrderSet",
                accepted="'__all__' or a re-readable collection of field names",
            )
            model = introspection.mro_attr(meta, "model", None)
        if excluded is not None:
            reject_unknown_exclude_names(
                cls,
                excluded,
                subject="OrderSet",
                model=model,
                listed=listed,
                declared=cls.related_orders,
                declared_kind="RelatedOrder branches",
            )
        for field_path in _get_concrete_field_names_for_order(model) if sweep else listed:
            if excluded is not None and field_path in excluded:
                continue
            if not sweep and model is not None:
                try:
                    _classify_declared_path(model, field_path)
                except PathResolutionError as exc:
                    raise ConfigurationError(
                        f"OrderSet {cls.__qualname__}.Meta.fields contains invalid "
                        f"order path {field_path!r} for model {introspection.kind(model)}: {exc}",
                    ) from exc
            fields[field_path] = None
        return fields

    @classmethod
    def _read_meta_exclude(cls, meta: object) -> frozenset[str] | None:
        """Return ``Meta.exclude`` as a set of plain field names, or ``None`` when unset.

        Read without mutating class Meta, through the MRO
        (``utils/introspection.py::mro_attr``), so a subclass inheriting its parent's ``Meta``
        inherits the exclusion. Every name is read as plain ``str`` text
        (``utils/inputs.py::plain_set_meta_fields``), as the filter family
        reads its ``Meta.exclude``. The shape gate is the filter family's
        (``sets_mixins.py::require_field_names`` under ``meta_attr="exclude"``): a bare
        string would exclude by character and a one-shot iterator only on the first of
        the expansion's re-runs, so both are refused. An entry that is not a field-name
        string is refused as ``Meta.fields`` entries are by the same gate, instead of
        silently matching nothing.
        """
        if meta is None:
            return None
        exclude = plain_set_meta_fields(introspection.mro_attr(meta, "exclude", None))
        if exclude is None:
            return None
        return frozenset(
            require_field_names(
                cls,
                exclude,
                subject="OrderSet",
                accepted="a re-readable collection of field names",
                meta_attr="exclude",
            ),
        )

    # ------------------------------------------------------------------
    # Resolver-facing API (spec-028 Decision 8)
    # ------------------------------------------------------------------

    @classmethod
    def _input_has_active_terms(cls, input_value: object) -> bool:
        """Return True if input_value contains at least one non-null ordering direction."""
        return any(direction is not None for _, direction in cls._prepared_orderings(input_value))

    @classmethod
    def _normalize_input(cls, input_value: object) -> list[tuple[str, Ordering | None]]:
        """Normalize client order input into an internal term representation.

        An override is expected to be a pure function of ``input_value`` (documented, not
        enforced): a ``DjangoListField`` request carrying ``orderBy`` and a positive
        ``offset`` normalizes the input again for its active-term check.
        """
        return normalize_input_value(cls, input_value)

    @classmethod
    @override
    def _prepare_permission_input(cls, _input_value: object) -> None:
        """Initialize direct-call provenance before active permission traversal.

        The order family builds its field specs lazily, so a direct call can
        reach the shared facade before this class has any. Implemented as the
        mixin's family hook rather than an override so the facade itself stays
        single-sourced on ``ActiveInputPermissionMixin``.
        """
        _ = _ensure_field_specs(cls, _input_value)

    @classmethod
    def get_flat_orders(
        cls,
        order_data: list[tuple[str, Ordering | None]],
    ) -> list[tuple[str, Ordering | None]]:
        """Return a list copy of the normalized order terms.

        ``_normalize_input`` supplies flat path and direction pairs. The expression builder
        turns those pairs into Django ordering expressions (spec-028 Decision 8).
        """
        return list(order_data)

    @classmethod
    def _continued_order_path(cls, model: type[models.Model], field_path: str) -> str:
        """Continue each declared hop to its target when the short term cannot resolve."""
        hops, rest = walk_declared_relation_path(cls, field_path)
        paths: list[str] = []
        for hop in hops:
            path = _order_join_path(model, hop)
            reached = relation_path_target(model, path)
            if reached is None:
                return field_path
            paths.append(path)
            model = reached
        return LOOKUP_SEP.join((*paths, *rest))

    @classmethod
    def _active_order_terms(
        cls,
        flat_orders: list[tuple[str, Ordering | None]],
        *,
        model: type[models.Model],
    ) -> list[_OrderTerm]:
        """Return each term with a direction as an ``_OrderTerm``.

        A ``None`` direction contributes no term. A path
        ``classify_path`` cannot resolve against ``model`` raises ``ConfigurationError``
        naming the term.
        """
        terms: list[_OrderTerm] = []
        for index, (field_path, direction) in enumerate(flat_orders):
            if direction is None:
                continue
            resolved_path = field_path
            try:
                terminal = classify_path(model, resolved_path).terminal
            except PathResolutionError as exc:
                # Inherited columns keep a short path that already resolves.
                resolved_path = cls._continued_order_path(model, field_path)
                try:
                    terminal = classify_path(model, resolved_path).terminal
                except PathResolutionError:
                    raise ConfigurationError(
                        f"OrderSet {cls.__qualname__} received invalid order path "
                        f"{field_path!r} for model {introspection.kind(model)}: {exc}",
                    ) from exc
            terms.append(_OrderTerm(index, field_path, resolved_path, direction, terminal))
        return terms

    @classmethod
    def _scoped_hops(
        cls,
        model: type[models.Model],
        field_path: str,
        *,
        declared_path: str | None = None,
    ) -> tuple[tuple[str, type[DjangoType], ModelField], ...]:
        """Return ``(joined path, scoping type, relation)`` per hop of ``field_path`` that hides rows.

        The relations are ``utils/relations.py::leading_relation_hops``'s over
        ``model``, each reaching the model Django's join reaches; a ``pk`` segment
        on a model keyed by a relation is that relation, named by its field. Each
        answers for one ``DjangoType``: a relation a ``RelatedOrder`` declares
        (``utils/permissions.py::walk_declared_relation_path``) for the type its
        target set is bound to, any other relation, the intermediate models of a
        declaration whose ``field_name`` spans several relations included, for
        ``utils/querysets.py::relation_target_type``'s type, a path re-entering
        the table of the set it walks from (the same ``_meta.concrete_model``: a
        proxy shares its concrete model's table, a multi-table-inheritance parent
        and child do not) reading the type that set is bound to. A relation
        whose type keeps the identity ``get_queryset``, or whose model no type
        registers, hides nothing and is left out, so a path crossing only such
        relations orders by its plain column. A declared relation whose target
        set is bound to a type of a model its test cannot read as the rows the
        join reached raises ``ConfigurationError``
        (``_require_scoped_order_target``); finalize refuses the same
        declaration on every set a wired set reaches, so this answers for an
        order a caller applies directly.

        The declared path still chooses the scope after a descendant-only term continues
        through parent links. The joined path of a hop is what ``visible_row_exists`` correlates to,
        and the relation is the field that path ends on (``classify_path``'s
        terminal for it), so a hop keyed by columns other than the related pk
        (``utils/relations.py::non_pk_forward_link``) is tested on its carriers
        rather than by joining the relation, wherever the path goes on past it.
        """
        joins = leading_relation_hops(model, field_path)
        if not joins:
            return ()
        segments = field_path.split(LOOKUP_SEP)
        declared, _remainder = walk_declared_relation_path(cls, declared_path or field_path)
        # The set each join is walked from (its re-entry root) and, for the join a
        # declaration ends on, that declaration, whose target set's bound type the
        # join answers for when ``_require_scoped_order_target`` accepts it.
        root = set_bound_type(cls)
        roots: dict[int, type[DjangoType] | None] = {}
        ends: dict[int, tuple[DeclaredHop, str]] = {}
        start = 0
        for hop in declared:
            source_model = model if start == 0 else joins[start - 1].target_model
            relation = _order_join_path(source_model, hop)
            end = start + len(relation.split(LOOKUP_SEP))
            left = field_named_path(source_model, LOOKUP_SEP.join(segments[start:end]))
            if left != field_named_path(source_model, relation):
                # The path spells the hop as declared, short of its descendant target.
                relation = declared_relation_text(hop.declared_attr, hop.related_obj)
                end = start + len(relation.split(LOOKUP_SEP))
            roots.update(dict.fromkeys(range(start, end), root))
            root = set_bound_type(hop.target)
            ends[end - 1] = (hop, relation)
            start = end
        types: list[type[DjangoType] | None] = []
        for position, join in enumerate(joins):
            ending = ends.get(position)
            scope = None
            if ending is not None:
                hop, relation = ending
                scope = _require_scoped_order_target(
                    hop.owner,
                    hop.declared_attr,
                    relation,
                    join.target_model,
                    hop.target,
                )
            types.append(
                scope or relation_target_type(join.target_model, root=roots.get(position, root)),
            )
        reached = model
        joined: list[str] = []
        scoped: list[tuple[str, type[DjangoType], ModelField]] = []
        for segment, join, target_type in zip(segments, joins, types, strict=False):
            joined.append(reached._meta.pk.name if segment == "pk" else segment)
            reached = join.target_model
            if target_type is not None and target_type.has_custom_get_queryset():
                joined_path = LOOKUP_SEP.join(joined)
                relation = classify_path(model, joined_path).terminal
                scoped.append((joined_path, target_type, relation))
        return tuple(scoped)

    @classmethod
    def _resolve_order_expressions(
        cls,
        flat_orders: list[tuple[str, Ordering | None]],
        *,
        model: type[models.Model],
        visible_rows: _VisibleRows,
    ) -> tuple[dict[str, models.Aggregate], list[OrderBy]]:
        """Build ``(annotations, order_expressions)`` from flat ``(path, direction)`` pairs.

        A term reads only related rows the request may see. Each relation the
        path crosses whose type hides rows (``_scoped_hops``) contributes one
        ``optimizer/predicates.py::visible_row_exists`` test over that type's
        rows (``visible_rows``), correlated to the row the term's own join
        reaches; the term's value is ``optimizer/predicates.py::visible_value``,
        ``NULL`` wherever a test fails, so a hidden related row orders the parent
        exactly as a missing one does. A path crossing no such relation orders
        by its plain column. A test never removes a row the plain term keeps:
        each hop over a relation keyed by columns other than the related pk (a
        ``to_field`` key, a ``ForeignObject`` onto other columns) correlates on
        the link's carrier / target pairs instead of joining the relation, at any
        position on the path, so a value Django trims to the carriers
        (``shelf__code``, ``viaslot__slot__id``) adds no join, and a row whose
        carriers match no related row stays and reads as missing. Rows of a
        scoping type whose model lacks a target column (a multi-table-inheritance
        parent of a model keyed by a ``to_field`` the child declares) are matched
        to the related row the carriers name inside the test's own subquery
        (``visible_row_exists``), so they join nothing either.

        A path ending on a forward ``ForeignObject`` that is not a
        ``ForeignKey`` names a relation held in carrier columns rather than a
        column of its own; ``utils/relations.py::order_column_paths`` expands it
        to one key per carrier in link order, each under the term's direction
        and the same visibility tests, as Django's ``order_by("<link>")`` does
        (the related model's ``Meta.ordering`` never applied). Every other path
        is one key, and a to-many term aggregates each of its keys under its
        own alias.

        A term whose ``field_path`` traverses a **to-many** relation (reverse FK
        or M2M -- ``_path_traverses_to_many``) is ordered by an AGGREGATE of that
        value rather than the raw fan-out path: ``Min`` for an ascending
        direction, ``Max`` for a descending one, applied through an
        ``.annotate(<alias>=Min/Max(...))`` and then ordered by ``<alias>``. A
        raw ``order_by("rel__col")`` across a to-many relation adds a JOIN that
        multiplies parent rows (one per matching child), which silently
        duplicates / skips nodes under the connection's positional cursors and
        inflates ``totalCount``; the aggregate keeps exactly one row per parent
        (the annotation forces a GROUP BY on the parent), so cursors index
        distinct nodes and ``.count()`` counts distinct parents
        (spec-030 Decision 11 -- aggregate-ordering coexistence). A hidden child's
        value is ``NULL`` inside the aggregate, which ``Min`` / ``Max`` skip, so a
        parent whose related rows are all hidden sorts like a parent with none.
        Scalar columns and to-one relation paths (forward FK / O2O, reverse O2O --
        which never multiply) are ordered directly, unchanged.

        NULLS positioning carries onto the aggregate's ``OrderBy`` because the
        alias is resolved through the same ``Ordering.resolve``; mixed scalar +
        to-many terms in one ``orderBy`` annotate independently and compose.

        Connection pagination preserves this shape without stacking incompatible
        query layers. A root ``DjangoConnectionField`` applies this grouped
        queryset before its normal cursor slice. A synthesized nested relation
        connection carrying ``orderBy:`` is deliberately not window/lateral
        planned and runs the per-parent connection pipeline instead. Therefore a
        to-many aggregate order never sits below the optimizer's
        ``_dst_row_number`` window annotation; both SQLite and PostgreSQL execute
        the grouped root page or the unwindowed nested fallback directly.

        ``model`` is the concrete ``queryset.model`` supplied by
        ``_apply_orderings``. Order paths execute against that queryset, so its
        model is the only authoritative metadata root: ``Meta.model`` may be
        absent for a related-only set, or may name a base model while a valid
        direct caller applies the set to a concrete descendant carrying
        additional relations. Inferring from class/binding metadata makes
        correctness depend on declaration history and can miss a concrete
        to-many path, leaving the raw fan-out join this method exists to prevent.
        """
        annotations: dict[str, models.Aggregate] = {}
        expressions: list[OrderBy] = []
        for term in cls._active_order_terms(flat_orders, model=model):
            tests = [
                visible_row_exists(visible_rows(scope), joined, relation)
                for joined, scope, relation in cls._scoped_hops(
                    model,
                    term.resolved_path,
                    declared_path=term.declared_path,
                )
            ]
            to_many = _path_traverses_to_many(model, term.resolved_path)
            for column_path in order_column_paths(term.resolved_path, term.terminal):
                value = visible_value(column_path, tests) if tests else column_path
                if to_many:
                    # ``flatten_lookup_path``: LOOKUP_SEP must never survive into a
                    # generated alias (one owner for the mangle).
                    alias = f"_dst_order_{term.position}_{flatten_lookup_path(column_path)}"
                    # Ascending vs descending: ``Ordering.is_ascending`` (same rule
                    # ``Ordering.resolve`` uses) picks Min / Max for the aggregate.
                    aggregate = models.Min if term.direction.is_ascending else models.Max
                    annotations[alias] = aggregate(value)
                    expressions.append(term.direction.resolve(alias))
                else:
                    expressions.append(term.direction.resolve(value))
        return annotations, expressions

    @classmethod
    def _visible_rows_sync(cls, queryset: models.QuerySet[_M], info: object) -> _VisibleRows:
        """Return a reader of each scoping type's visible rows, derived on first use.

        A type's rows are its ``get_queryset`` over that type's model on
        ``queryset``'s database alias (``apply_type_visibility_sync``, which raises
        ``SyncMisuseError`` for an async-only hook), derived once per call.
        """
        derived: dict[type[DjangoType], models.QuerySet[models.Model]] = {}

        def rows(scope: type[DjangoType]) -> models.QuerySet[models.Model]:
            found = derived.get(scope)
            if found is None:
                seed = related_queryset(model_for(scope), using=queryset.db)
                found = derived[scope] = apply_type_visibility_sync(
                    scope,
                    seed,
                    info,
                    async_recourse=_ORDER_ASYNC_RECOURSE,
                )
            return found

        return rows

    @classmethod
    async def _visible_rows_async(
        cls,
        flat_orders: list[tuple[str, Ordering | None]],
        queryset: models.QuerySet[_M],
        info: object,
    ) -> _VisibleRows:
        """Await every scoping type's visible rows the active terms read, before the sync tail.

        ``_visible_rows_sync``'s rows, derived up front with
        ``apply_type_visibility_async`` so an async-only ``get_queryset`` works:
        the order expressions are built synchronously and read only this map.
        """
        derived: dict[type[DjangoType], models.QuerySet[models.Model]] = {}
        for term in cls._active_order_terms(flat_orders, model=queryset.model):
            hops = cls._scoped_hops(
                queryset.model,
                term.resolved_path,
                declared_path=term.declared_path,
            )
            for _joined, scope, _relation in hops:
                if scope not in derived:
                    seed = related_queryset(model_for(scope), using=queryset.db)
                    derived[scope] = await apply_type_visibility_async(scope, seed, info)
        return derived.__getitem__

    @classmethod
    def _prepared_orderings(cls, input_value: object) -> list[tuple[str, Ordering | None]]:
        """Return the flat ``(field_path, direction)`` orders for ``input_value``.

        Materialized here, once: ``apply_async`` enumerates the result twice
        (visible-rows derivation, then expression building), so a
        ``get_flat_orders`` override returning a one-shot iterable would
        otherwise order sync applies and silently order nothing async.
        """
        return list(cls.get_flat_orders(cls._normalize_input(input_value)))

    @classmethod
    def _apply_orderings(
        cls,
        queryset: models.QuerySet[_M],
        flat_orders: list[tuple[str, Ordering | None]],
        visible_rows: _VisibleRows,
    ) -> models.QuerySet[_M]:
        """Apply the prepared orderings to ``queryset`` - the un-colored tail.

        The shared body behind ``apply_sync`` / ``apply_async`` (the order-side
        mirror of the filter side's ``_apply_common_prelude``): ``flat_orders`` is
        ``_prepared_orderings``'s result, and
        ``visible_rows`` reads each scoping type's rows (``_visible_rows_sync``,
        or ``_visible_rows_async``'s awaited map).
        ``_resolve_order_expressions`` (``None`` directions filtered; hidden
        related rows read as missing; to-many paths ordered via the
        row-preserving ``Min`` / ``Max`` aggregate annotation) -> conditional
        ``annotate(**annotations)`` -> ``order_by(*expressions)``; a term-less
        input returns ``queryset`` unchanged. Omitted fields and explicit
        GraphQL ``null`` directions both produce no term, preserving any
        pre-existing queryset order. Pure Python parsing + queryset-method calls
        that do no I/O, so the sync and async colorings differ ONLY in the
        permission-check and visibility colorings they run before this.
        """
        annotations, expressions = cls._resolve_order_expressions(
            flat_orders,
            model=queryset.model,
            visible_rows=visible_rows,
        )
        if not expressions:
            return queryset
        if annotations:
            queryset = queryset.annotate(**annotations)
        return queryset.order_by(*expressions)

    @classmethod
    def apply_sync(
        cls,
        input_value: object,
        queryset: models.QuerySet[_M],
        info: object,
    ) -> models.QuerySet[_M]:
        """Sync resolver entry point per spec-028 Decision 8.

        Steps:

        1. Resolve the request via ``_request_from_info``.
        2. Run per-field / per-branch permission checks BEFORE any
           ``order_by(...)`` clause touches the queryset
           (spec-028 Decision 8 -- denial gates raise pre-mutation).
        3. Normalize the input into a flat
           ``[(field_path, Ordering | None), ...]`` list.
        4. Convert each ``(field_path, direction)`` pair into a Django
           ``OrderBy`` expression via ``_resolve_order_expressions`` --
           scalar / to-one paths order directly via ``direction.resolve``,
           while a to-many path orders by an aggregate annotation
           (``Min`` / ``Max``) so the parent row is not multiplied
           (spec-030 Decision 11 -- aggregate-ordering coexistence); a related
           row a scoping type hides reads as missing (``_visible_rows_sync``
           derives each such type's rows); ``None`` directions are filtered
           (spec-028 Decision 8 -- term-less input returns the queryset
           unchanged; Edge cases -- null-direction no-op).
        5. ``annotate(**annotations)`` (when any to-many term produced one) then
           ``order_by(*expressions)`` when at least one expression survived;
           otherwise return ``queryset`` unchanged.
        """
        request = cls._request_from_info(info)
        cls._run_permission_checks(input_value, request)
        flat_orders = cls._prepared_orderings(input_value)
        return cls._apply_orderings(queryset, flat_orders, cls._visible_rows_sync(queryset, info))

    @classmethod
    async def apply_async(
        cls,
        input_value: object,
        queryset: models.QuerySet[_M],
        info: object,
    ) -> models.QuerySet[_M]:
        """Async sibling of ``apply_sync`` per spec-028 Decision 8 sync/async-split.

        Wraps ``_run_permission_checks`` in ``sync_to_async``
        so a consumer's ``check_*_permission`` hook that performs a
        blocking ORM read does not block the event loop.
        It then awaits the visible rows of every type scoping a relation
        the active terms cross (``_visible_rows_async``), so an async-only
        target ``get_queryset`` works. ``get_flat_orders`` and
        ``queryset.order_by(...)`` are NOT wrapped -- they are pure-Python
        parsing + a queryset-method call that does no I/O (per spec-028
        Decision 8).
        """
        request = cls._request_from_info(info)
        await sync_to_async(cls._run_permission_checks)(input_value, request)
        flat_orders = cls._prepared_orderings(input_value)
        visible_rows = await cls._visible_rows_async(flat_orders, queryset, info)
        return cls._apply_orderings(queryset, flat_orders, visible_rows)
