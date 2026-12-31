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
- The order-expression builder (``_order_steps``): a term
  ending on a forward ``ForeignObject`` orders by each of its carrier
  columns (``utils/relations.py::order_column_paths``), a to-many term by the
  ``Min`` / ``Max`` a subquery of its own reads, and a term reading a related row
  a type hides as a missing one.
- The resolver-facing classmethod pair ``apply_sync`` /
  ``apply_async`` (no ``apply(...)`` dispatcher per spec-028 Decision 8).
- The classmethod permission pipeline, inherited from
  ``ActiveInputPermissionMixin`` (``_run_permission_checks`` /
  ``_active_permission_targets`` / ``_request_from_info``) that drives
  active-input-only per-field ``check_<field>_permission`` dispatch per
  spec-028 Decision 8.
- ``_normalize_input`` emits flat path and direction pairs. ``get_flat_orders``
  copies the list before ``_order_steps`` builds Django expressions.
"""

from __future__ import annotations

import contextlib
from collections import OrderedDict
from typing import TYPE_CHECKING, ClassVar, TypeVar

from asgiref.sync import sync_to_async
from django.db import models
from django.db.models.constants import LOOKUP_SEP
from typing_extensions import override

from django_strawberry_framework.exceptions import ConfigurationError, PathResolutionError
from django_strawberry_framework.optimizer.predicates import (
    correlates_joined_rows,
    related_extreme,
    visible_row_exists,
    visible_value,
)
from django_strawberry_framework.sets_mixins import (
    ActiveInputPermissionAttrs,
    ActiveInputPermissionMixin,
    ClassBasedTypeNameMixin,
    SetLifecycleAttrs,
    collect_related_declarations,
    declaration_map,
    expanded_once,
    reject_captured_branches,
    reject_unknown_exclude_names,
    require_field_names,
    require_sweep_model,
    should_cache_expansion,
)
from django_strawberry_framework.utils import introspection
from django_strawberry_framework.utils.input_values import SetInputTraversal, iter_active_fields
from django_strawberry_framework.utils.inputs import (
    plain_set_meta_fields,
    read_set_meta_fields,
    reject_unknown_meta_keys,
)
from django_strawberry_framework.utils.permissions import (
    declared_relation_text,
    descendant_relation_path_of,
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
    field_named_path,
    is_model_class,
    order_column_paths,
    relation_path_target,
)

from .base import RelatedOrder
from .inputs import (
    Ordering,
    _build_input_fields,
    _field_specs,
    _get_concrete_field_names_for_order,
    normalize_input_value,
)

if TYPE_CHECKING:
    from collections.abc import Iterator
    from typing import TypeAlias

    from django.db.models.expressions import OrderBy

    from django_strawberry_framework.types.base import DjangoType
    from django_strawberry_framework.types.definition import DjangoTypeDefinition
    from django_strawberry_framework.utils.input_values import ActiveField
    from django_strawberry_framework.utils.querysets import VisibleRowExists
    from django_strawberry_framework.utils.relations import ClassifiedPath
    from django_strawberry_framework.utils.typing import ModelField

    #: The rows a scoping ``DjangoType``'s ``get_queryset`` lets one apply see, per type.
    _VisibleRows: TypeAlias = dict[type[DjangoType], models.QuerySet[models.Model]]

_M = TypeVar("_M", bound=models.Model)
#: Recourse for an async-only ``get_queryset`` behind a related order term on ``apply_sync``.
_ORDER_ASYNC_RECOURSE = (
    "A related order term reads its target type's get_queryset; await "
    "OrderSet.apply_async from an async resolver instead, or redefine get_queryset "
    "as a sync method."
)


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

        # Later bases' names come first, then earlier ones', then the class body's.
        inherited = (
            order_name
            for base in reversed(bases)
            for order_name in declaration_map(
                introspection.mro_attr(base, "related_orders", {}),
                RelatedOrder,
            )
        )
        _ = collect_related_declarations(
            new_class,
            (*inherited, *attrs),
            attrs.items(),
            declaration_type=RelatedOrder,
            collection_attr="related_orders",
            declarations_attr="related_orders",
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
                copies_continue=False,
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
        and ``frozenset`` declarations in one order under every ``PYTHONHASHSEED``, sorted
        by ``repr``. A mapping contributes its keys as field names.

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
        has no field names to check the rest against. Its shape gate is the one
        ``Meta.fields`` entries pass (``sets_mixins.py::require_field_names``).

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
        model = introspection.mro_attr(meta, "model", None)
        meta_fields = read_set_meta_fields(meta)
        exclude = plain_set_meta_fields(introspection.mro_attr(meta, "exclude", None))
        if meta_fields is None and exclude is None:
            return fields
        excluded: list[str] = []
        if exclude is not None:
            excluded = require_field_names(
                cls,
                exclude,
                subject="OrderSet",
                accepted="a re-readable collection of field names",
                meta_attr="exclude",
            )
        listed: list[str] = []
        sweep = meta_fields == "__all__" or meta_fields is None
        if sweep:
            model = require_sweep_model(
                cls,
                model,
                fields_declared=meta_fields is not None,
                noun="order",
            )
        else:
            listed = require_field_names(
                cls,
                meta_fields,
                subject="OrderSet",
                accepted="'__all__' or a re-readable collection of field names",
            )
        if excluded:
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
            if field_path in excluded:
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

    # ------------------------------------------------------------------
    # Resolver-facing API (spec-028 Decision 8)
    # ------------------------------------------------------------------

    @classmethod
    def _input_has_active_terms(cls, input_value: object) -> bool:
        """Return True if input_value contains at least one non-null ordering direction."""
        return bool(cls._active_orders(input_value))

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
    def _permission_fields(cls, input_value: object) -> list[ActiveField]:
        """Return the input level's active fields, for the gates and the normalizer alike.

        The order family builds its field specs lazily, so a direct call can arrive before
        this class has any: they are built only when a supplied field has none, then read again.
        One read for both keeps a gate from firing for a field the normalizer discards.
        """
        traversal = cls._permission.traversal
        fields = iter_active_fields(cls, input_value, traversal) or []
        if all(field.spec is not None for field in fields):
            return fields
        _ = _build_input_fields(cls)
        return iter_active_fields(cls, input_value, traversal) or []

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
            relation = declared_relation_text(hop.declared_attr, hop.related_obj)
            path = descendant_relation_path_of(model, relation, hop.related_obj, "orderset")
            reached = relation_path_target(model, path)
            if reached is None:
                return field_path
            paths.append(path)
            model = reached
        return LOOKUP_SEP.join((*paths, *rest))

    @classmethod
    def _classified_order_path(cls, model: type[models.Model], field_path: str) -> ClassifiedPath:
        """Classify a term's path on ``model``, the applied queryset's own.

        ``Meta.model`` may be absent, or name a base of it. A path that does not resolve as
        declared is read again continued to its branches' targets, whose own columns only that
        spelling reaches. A path neither resolves raises ``ConfigurationError``.
        """
        try:
            return classify_path(model, field_path)
        except PathResolutionError as exc:
            # Inherited columns keep a short path that already resolves.
            with contextlib.suppress(PathResolutionError):
                return classify_path(model, cls._continued_order_path(model, field_path))
            raise ConfigurationError(
                f"OrderSet {cls.__qualname__} received invalid order path "
                f"{field_path!r} for model {introspection.kind(model)}: {exc}",
            ) from exc

    @classmethod
    def _scoped_hops(
        cls,
        declared_path: str,
        order: ClassifiedPath,
    ) -> tuple[tuple[str, type[DjangoType], ModelField], ...]:
        """Return ``(joined path, scoping type, relation)`` per hop of a term that hides rows.

        The relations are ``order``'s, each reaching the model Django's join reaches; a
        ``pk`` segment on a model keyed by a relation is that relation, named by its field. Each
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
        if not order.hops:
            return ()
        # Relation ``n`` starts at ``reached[n]`` and reaches ``reached[n + 1]``.
        reached = (order.model, *(hop.target_model for hop in order.hops))
        named = field_named_path(order.model, order.path).split(LOOKUP_SEP)
        scopes: list[type[DjangoType] | None] = []
        root = set_bound_type(cls)
        declared, _remainder = walk_declared_relation_path(cls, declared_path)
        for hop in declared:
            start = len(scopes)
            source = reached[start]
            declaration = declared_relation_text(hop.declared_attr, hop.related_obj)
            relation = descendant_relation_path_of(
                source,
                declaration,
                hop.related_obj,
                "orderset",
            )
            end = start + len(relation.split(LOOKUP_SEP))
            if LOOKUP_SEP.join(named[start:end]) != field_named_path(source, relation):
                # The path spells the hop as declared, short of its descendant target.
                relation = declaration
                end = start + len(relation.split(LOOKUP_SEP))
            scopes += (
                relation_target_type(model, root=root) for model in reached[start + 1 : end + 1]
            )
            # A declaration naming a column, which only finalize refuses, ends on no relation.
            if len(scopes) == end:
                bound = _require_scoped_order_target(
                    hop.owner,
                    hop.declared_attr,
                    relation,
                    reached[end],
                    hop.target,
                )
                scopes[-1] = bound or scopes[-1]
            root = set_bound_type(hop.target)
        scopes += (relation_target_type(model, root=root) for model in reached[len(scopes) + 1 :])
        return tuple(
            (
                LOOKUP_SEP.join(named[: index + 1]),
                scope,
                reached[index]._meta.get_field(named[index]),
            )
            for index, scope in enumerate(scopes)
            if scope is not None and scope.has_custom_get_queryset()
        )

    @classmethod
    def _active_orders(cls, input_value: object) -> list[tuple[str, Ordering]]:
        """Return the ``(path, direction)`` terms ``input_value`` orders by.

        ``get_flat_orders`` has the last say; a ``None`` direction is no term, whatever its path.
        Nothing is applied: a list field asks again (``_input_has_active_terms``).
        """
        flat_orders = cls.get_flat_orders(cls._normalize_input(input_value))
        return [(path, direction) for path, direction in flat_orders if direction is not None]

    @classmethod
    def _order_steps(
        cls,
        input_value: object,
        queryset: models.QuerySet[_M],
        visible_rows: _VisibleRows,
        expressions: list[OrderBy],
    ) -> Iterator[tuple[type[DjangoType], models.QuerySet[models.Model]]]:
        """Fill ``expressions`` with ``input_value``'s terms, asking for each hiding type's rows.

        The whole pipeline past the gates, for both entries. Each step names a type whose
        ``get_queryset`` hides rows a term crosses, with every row of its model on
        ``queryset``'s alias; the entry stores what that hook leaves in ``visible_rows`` before
        it resumes, the one thing ``apply_sync`` and ``apply_async`` do differently. Every
        term's path is checked before the first step.

        A term reads only related rows the request may see. Each relation it crosses whose type
        hides rows (``_scoped_hops``) contributes one ``optimizer/predicates.py::visible_row_exists``
        test, and its value is ``optimizer/predicates.py::visible_value``: ``NULL`` where a test
        fails, so a hidden related row orders the parent as a missing one does.

        A path ending on a forward ``ForeignObject`` is one key per carrier column
        (``utils/relations.py::order_column_paths``), every other path one key. A key past a
        to-many relation is one value of the parent row, the ``Min`` of the related values
        ascending and their ``Max`` descending, each read by a correlated subquery of its own
        (``optimizer/predicates.py::related_extreme``). An order only arranges the rows a hook
        returned: with no join or ``GROUP BY`` added to the outer statement, no parent is
        multiplied and the hook's annotations, ``count()``, ``DISTINCT`` and row lock read what
        they read without the order (spec-030 Decision 11 -- aggregate-ordering coexistence).
        """
        model = queryset.model
        terms = [
            (path, direction, cls._classified_order_path(model, path))
            for path, direction in cls._active_orders(input_value)
        ]
        for path, direction, order in terms:
            tests: list[VisibleRowExists] = []
            for joined, scope, relation in cls._scoped_hops(path, order):
                if scope not in visible_rows:
                    yield scope, related_queryset(model_for(scope), using=queryset.db)
                tests.append(visible_row_exists(visible_rows[scope], joined, relation))
            extreme = models.Min if direction.is_ascending else models.Max
            for column_path in order_column_paths(order.path, order.terminal):
                value = visible_value(column_path, tests) if tests else column_path
                if order.first_many_index is not None:
                    value = related_extreme(model, value, extreme)
                expressions.append(direction.resolve(value))

    @classmethod
    def apply_sync(
        cls,
        input_value: object,
        queryset: models.QuerySet[_M],
        info: object,
    ) -> models.QuerySet[_M]:
        """Order ``queryset`` by ``input_value`` from a sync resolver (spec-028 Decision 8).

        1. Resolve the request via ``_request_from_info``, whatever the input holds.
        2. Run the per-field / per-branch permission checks: a denial is raised before the
           input's keys, directions and paths are judged.
        3. Build the terms (``_order_steps``), reading each hiding type's rows once.
        4. ``order_by(*expressions)`` when there is a term; otherwise ``queryset`` itself, its
           own order kept (spec-028 Decision 8 -- term-less input returns the queryset
           unchanged; Edge cases -- null-direction no-op).
        """
        cls._run_permission_checks(input_value, cls._request_from_info(info))
        visible_rows: _VisibleRows = {}
        expressions: list[OrderBy] = []
        for scope, rows in cls._order_steps(input_value, queryset, visible_rows, expressions):
            visible_rows[scope] = apply_type_visibility_sync(
                scope,
                rows,
                info,
                async_recourse=_ORDER_ASYNC_RECOURSE,
            )
        return queryset.order_by(*expressions) if expressions else queryset

    @classmethod
    async def apply_async(
        cls,
        input_value: object,
        queryset: models.QuerySet[_M],
        info: object,
    ) -> models.QuerySet[_M]:
        """Async sibling of ``apply_sync`` per spec-028 Decision 8 sync/async-split.

        The permission checks run in one ``sync_to_async`` worker, so a consumer's
        ``check_*_permission`` hook that performs a blocking ORM read does not block the event
        loop, and each hiding type's ``get_queryset`` is awaited, so an async-only one works.
        ``get_flat_orders`` and ``queryset.order_by(...)`` are NOT wrapped: they do no I/O.
        """
        request = cls._request_from_info(info)
        await sync_to_async(cls._run_permission_checks)(input_value, request)
        visible_rows: _VisibleRows = {}
        expressions: list[OrderBy] = []
        for scope, rows in cls._order_steps(input_value, queryset, visible_rows, expressions):
            visible_rows[scope] = await apply_type_visibility_async(scope, rows, info)
        return queryset.order_by(*expressions) if expressions else queryset


# ``orders.base`` cannot import this module, so the gate's base class is stored here.
RelatedOrder._family_class = OrderSet
