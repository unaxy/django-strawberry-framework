"""Mixins and lifecycle machinery shared by the ``FilterSet`` and ``OrderSet`` families.

Ported from ``django_graphene_filters/mixins.py`` and refactored to this
package's structure (Strawberry, not Graphene) and dependencies. This module
lives at the package root so the shipped ``filters`` / ``orders`` subpackages
and future ``aggregates`` / ``fieldsets`` subpackages all import shared
set-machinery from one neutral home rather than from each other.

The three foundational mixins the shipped ``FilterSet`` / ``OrderSet`` use:

- ``ClassBasedTypeNameMixin`` -- class-derived GraphQL type naming
  (``type_name_for``), the single naming rule every set's arguments factory
  shares (the cookbook uses it for filterset, orderset, AND aggregateset).
- ``LazyRelatedClassMixin`` -- string / callable class-reference resolution
  used by ``RelatedFilter`` / ``RelatedOrder``.
- ``ActiveInputPermissionMixin`` -- the spec-027 / spec-028 Decision 8 permission facade
  (``_request_from_info`` / ``_run_permission_checks`` / active-field
  walkers) parameterized by ``ActiveInputPermissionAttrs``. The gate-firing
  mechanics live in ``utils/permissions.py``; this mixin is the one layer both
  families share.

Plus the set-family DECLARATION-LIFECYCLE substrate single-sited here, so a
future set family does not copy the related-declaration +
metaclass + expansion lifecycle a third time:

- ``RelatedSetTargetMixin`` -- the idempotent owner-bind + lazy target-class
  property machinery and the resolved-target gate, parameterized by the
  per-family attr names, gate wording and family class.
- ``collect_related_declarations`` -- the metaclass collect-and-bind step.
- ``expanded_once`` -- the class-level expansion cache + reentry-guard skeleton
  shared by ``FilterSet.get_filters`` / ``OrderSet.get_fields``.
- ``require_field_names`` -- the ``Meta.fields`` / ``Meta.exclude`` shape and
  entry gate both families run before their first consumption, since both
  expansions may re-run and a one-shot declaration is exhausted by the first walk.
- ``reject_unknown_exclude_names`` / ``require_sweep_model`` -- the refusal of an
  exclude name it cannot remove (a declaration or an unknown name) and the
  model-less sweep refusal, so both families refuse one declaration error in one
  wording.
- ``SetLifecycleAttrs`` -- the per-family binding-state descriptor naming the
  ``registry.clear()`` reset attrs (owner / expansion cache / reentry guard) in
  one place instead of re-spelled tuples.

The cookbook's other shared helpers (``get_concrete_field_names``,
``InputObjectTypeFactoryMixin``, ``ObjectTypeFactoryMixin``) are intentionally
NOT ported: no set uses them, and the package's 100%-coverage gate would flag
them as dead. They land with their consuming sets.
"""

from __future__ import annotations

from collections import OrderedDict
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING, ClassVar, Generic, TypeVar, cast

from django.db.models.constants import LOOKUP_SEP
from django.utils.functional import Promise
from django.utils.module_loading import import_string

from .exceptions import ConfigurationError
from .utils import introspection
from .utils._narrowing import (
    class_namespace,
    is_class,
    is_mapping,
    is_real_instance,
    is_str,
    read_attr,
    require,
    require_class,
    require_instance,
)
from .utils.input_values import (
    LEAF,
    RELATED,
    SetInputTraversal,
    assert_set_traversal_depth,
    is_inactive_value,
    iter_active_fields,
)
from .utils.inputs import is_re_readable_field_declaration
from .utils.permissions import invoke_permission_method, relation_path_gates, request_from_info
from .utils.relations import is_model_class
from .utils.strings import pascal_case

#: Django's ``import_string``: django-stubs types its result ``Any``; a lazy reference names
#: an arbitrary object, which the family gate then checks.
_import_object: Callable[[str], object] = import_string

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable, Mapping

    from .filters.sets import FilterSetMetaclass
    from .orders.sets import OrderSetMetaclass
    from .utils.input_values import RelatedBranch

_T = TypeVar("_T")
_FamilyT = TypeVar("_FamilyT")
_SetT_co = TypeVar("_SetT_co", covariant=True)
_D = TypeVar("_D", bound="RelatedSetTargetMixin[object]")


class ClassBasedTypeNameMixin:
    """Class-derived GraphQL naming through a ``type_name_for()`` classmethod.

    Subclasses tune two class attributes:

    - ``_root_type_suffix`` -- appended to ``cls.__name__`` for the root type
      (``FilterSet`` keeps the default ``"InputType"`` -> ``FooFilterInputType``).
    - ``_field_type_suffix`` -- appended after a PascalCased field path for the
      per-field operator-bag type (``FilterSet`` overrides to
      ``"FilterInputType"`` -> ``FooFilterBarFilterInputType``).

    A single implementation handles both the root name (``field_path is None``)
    and a ``LOOKUP_SEP``-separated nested path. Centralising it here means the
    shipped ``OrderSet`` and future ``AggregateSet`` reuse the exact same naming
    rule with their own suffixes instead of re-deriving the convention inline.

    Port of ``django_graphene_filters/mixins.py::ClassBasedTypeNameMixin``,
    using this package's ``utils/strings.py::pascal_case`` in place of
    the cookbook's ``stringcase.pascalcase``.
    """

    _root_type_suffix: str = "InputType"
    _field_type_suffix: str = "InputType"

    @classmethod
    def type_name_for(cls, field_path: str | None = None) -> str:
        """Return the GraphQL type name for this class, or for a sub-field path.

        Raises ``ConfigurationError`` when ``field_path`` contains no
        word-character tokens (e.g. ``""``, ``"_"``, ``"__"``); without the
        guard the per-field segment would silently collapse to an empty
        string and the resulting type name would collide with the root
        ``f"{cls.__name__}{cls._root_type_suffix}"`` (or with a sibling
        field's bag class). ``utils/strings.py::pascal_case`` splits on
        ``"_"`` and drops empty tokens, so a ``LOOKUP_SEP`` (``"__"``)
        boundary PascalCases each path segment, matching the cookbook's
        per-segment split. Raising here surfaces the real cause at the
        call site for every consumer (``_build_input_fields`` operator-bag
        naming; the order side mints root names only, and a future
        ``AggregateSet`` shares the per-field rule).

        The result is not unique per declaration: the class name and the
        PascalCase stem concatenate, so ``BookFilter`` + ``set_code`` and
        ``BookFilterSet`` + ``code`` both spell ``BookFilterSetCodeFilterInputType``,
        and ``pascal_case`` drops letter case and collapses interior underscore
        runs. The arguments factory claims every generated name through
        ``utils/inputs.py::claim_generated_type_name``, which merges identical
        fields and refuses two shapes in any schema that serves both.
        """
        cls_name = cls.__name__
        if field_path is None:
            return f"{cls_name}{cls._root_type_suffix}"
        pascal = pascal_case(field_path)
        if not pascal:
            raise ConfigurationError(
                f"{cls_name}.type_name_for received field_path {field_path!r} "
                "which contains no word characters; rename the filter / field so "
                "its name has at least one alphanumeric token.",
            )
        return f"{cls_name}{pascal}{cls._field_type_suffix}"


class LazyRelatedClassMixin:
    """Lazy resolution for a class reference that may be a string, callable, or class.

    Port of `django_graphene_filters/mixins.py::LazyRelatedClassMixin`, with upstream's
    resolution order.
    Used by `RelatedFilter` to break cycles between filtersets declared in
    the same module without forcing an `if TYPE_CHECKING` dance on the
    consumer.
    """

    def resolve_lazy_class(self, class_ref: object, bound_class: type[object] | None) -> object:
        """Resolve `class_ref`: strings via import, callables via zero-arg call, everything else as-is.

        Strings resolve via two attempts:

        1. As an absolute import path through `import_string`.
        2. On `ImportError`, prefixed with `bound_class.__module__` so an
           unqualified `"ManagerFilter"` resolves against the owning
           filterset's module.

        If attempt 1 raises and `bound_class` is not a class (`None` when
        unbound), the original `ImportError` propagates unchanged.

        Callables that are not classes are invoked as zero-arg factories
        (their exceptions propagate); everything else is returned as-is.
        The owner's module is its ``__module__``.
        """
        if is_str(class_ref):
            ref = introspection.text(class_ref)
            try:
                return _import_object(ref)
            except ImportError:
                if is_class(bound_class):
                    return _import_object(f"{bound_class.__module__}.{ref}")
                raise
        if callable(class_ref) and not is_class(class_ref):
            return class_ref()
        return class_ref


class RelatedSetTargetMixin(LazyRelatedClassMixin, Generic[_SetT_co]):
    """Idempotent owner-bind + lazy target-class resolution for a related-set declaration.

    The machinery shared by ``RelatedFilter`` / ``RelatedOrder``: ``_bind_owner``, which records
    the owning set ONCE (a second, possibly divergent, bind is a no-op - strict
    cross-owner mismatch is caught later at finalize), and a lazy ``.<target>``
    property that resolves a string / callable target through
    ``resolve_lazy_class`` and validates it through the family gate. Later reads
    and declaration copies can reuse the accepted class by identity.

    Parameterized by class attributes a subclass sets:

    - ``_target_attr`` -- the slot holding the possibly-lazy target
      (``"_filterset"`` / ``"_orderset"``).
    - ``_owner_attr`` -- the slot the bind records the owner under, and the
      resolution scope for an unqualified string target
      (``"bound_filterset"`` / ``"bound_orderset"``).
    - ``_gate_words`` -- the refusal's wording: the declaration class name, the
      family set with its article, the twin set with its article, and the verb.

    Plus one family-supplied hook: ``_family_class`` returns the family's set
    base (a deferred import, since each family's ``sets`` module imports its
    ``base``). ``_validate_target`` is the resolved-target TYPE gate (a
    ``ConfigurationError`` for anything outside the family, else the set class
    it proved). Firing it inside ``_resolved_target`` -- not inline in each
    family's property getter -- means each new target is family-checked
    at the one seam all of them share (the Layer-5 BFS enqueue in
    ``utils/inputs.py::GeneratedInputArgumentsFactory._ensure_built``, the
    families' expansions, the finalizer's target audit, the permission
    traversal). Without the gate the mis-wiring survives declaration, binding
    and expansion and first detonates inside a consumer (the BFS builder's
    ``target.type_name_for()``) as a raw ``AttributeError``, or, for a target
    shaped like the twin family, walks the twin's fields through the wrong
    input builder.

    Subclasses keep their family-named target property (``.filterset`` /
    ``.orderset``) as a thin wrapper over ``_resolved_target`` / ``_set_target``.
    """

    _target_attr: str
    _owner_attr: str
    _gate_words: tuple[str, str, str, str]
    _validated_target_memo: type[_SetT_co] | None = None

    def _bind_owner(self, owner: FilterSetMetaclass | OrderSetMetaclass) -> None:
        """Bind the owning set once; a second (possibly divergent) bind is a no-op."""
        if not hasattr(self, self._owner_attr):
            setattr(self, self._owner_attr, owner)

    def _resolved_target(self) -> type[_SetT_co] | None:
        """Resolve and validate the target, reusing the previous successful class by identity.

        A substituted target goes through the family gate after resolution. A
        failed read leaves the slot resolved and raises again on every retry.
        """
        current = read_attr(self, self._target_attr)
        memo = self._validated_target_memo
        if memo is not None and current is memo:
            return memo
        # ``_bind_owner`` is the one writer of the owner slot, and it stores a set class.
        owner: type[object] | None = getattr(self, self._owner_attr, None)
        resolved = self.resolve_lazy_class(current, owner)
        setattr(self, self._target_attr, resolved)
        if resolved is None:
            # ``None`` is the shared skip-silently placeholder (the branch is
            # skipped at input emission and BFS enqueue) -- it never reaches
            # the family gate.
            return None
        validated = self._validate_target(resolved)
        self._validated_target_memo = validated
        return validated

    def _family_class(self) -> type[_SetT_co]:
        """Family hook: return the family's set base for the target gate."""
        raise NotImplementedError(f"{introspection.kind(self)} must supply `_family_class()`.")

    def _validate_target(self, resolved: object) -> type[_SetT_co]:
        """Return a resolved target as the family's set class, or raise ``ConfigurationError``.

        Called with every non-``None`` RESOLVED target -- strings / callables
        have already been through ``resolve_lazy_class``.
        """
        family_class = self._family_class()
        if not (is_class(resolved) and issubclass(resolved, family_class)):
            # ``_bind_owner`` is the one writer of the owner slot, and it stores a set class.
            owner: type[object] | None = getattr(self, self._owner_attr, None)
            owner_label = owner.__qualname__ if is_class(owner) else "<unbound>"
            declaration, family, twin, verb = self._gate_words
            raise ConfigurationError(
                f"{owner_label} declares {declaration} {read_attr(self, 'field_name')!r} "
                f"targeting {introspection.kind(resolved)}, which is not {family} subclass. "
                f"{declaration} targets must resolve to {family} subclass (a class, "
                "an import-path string, or a zero-arg factory returning one); "
                f"{twin} or unrelated class cannot {verb} a relation branch. "
                f"Declare the branch with {family} or remove it.",
            )
        return resolved

    def _set_target(self, value: object) -> None:
        """Substitute the target class (the ``.<target>`` setter seam).

        A pure store, deliberately unvalidated: the setter accepts the same
        possibly-lazy shapes as the constructor (string / callable / class /
        ``None``), and validating here would either import eagerly on
        assignment (breaking the lazy-string contract) or fork the acceptance
        rules. The substituted value is family-checked on the next read
        through ``_resolved_target`` -- the seam that owns resolution owns
        validation.
        """
        setattr(self, self._target_attr, value)


def declaration_map(stored: object, declaration_type: type[_D], /) -> dict[str, _D]:
    """Return a set class's stored declaration map as a name-keyed ``dict`` of ``declaration_type``.

    The set metaclasses store the map ``collect_related_declarations`` builds under a class
    attribute the type system cannot see; a value that is not a mapping of names to
    ``declaration_type`` instances raises ``TypeError``.
    """
    return {
        require_instance(name, str): require_instance(declaration, declaration_type)
        for name, declaration in require(stored, is_mapping).items()
    }


def collect_related_declarations(
    new_class: FilterSetMetaclass | OrderSetMetaclass,
    bases: tuple[type[object], ...],
    *,
    own_items: Iterable[tuple[str, object]],
    declaration_type: type[_D],
    collection_attr: str,
    inherit_from_bases: bool,
    class_items: Iterable[tuple[str, object]] | None = None,
    base_declarations_attr: str | None = None,
) -> OrderedDict[str, _D]:
    """Collect a metaclass's related-set declarations onto ``new_class`` and bind each.

    The shared ``FilterSetMetaclass`` / ``OrderSetMetaclass`` collect-and-bind
    step: build an ``OrderedDict`` of the
    ``declaration_type`` instances, store it on ``new_class`` under
    ``collection_attr``, and call each declaration's ``_bind_owner(new_class)``
    (the ``RelatedSetTargetMixin`` idempotent owner bind).

    ``inherit_from_bases`` selects the MRO-merge policy:

    - ``False`` (filter side): ``own_items`` is ``declared_filters.items()``,
      whose upstream MRO merge establishes the candidate order before the final
      precedence reconciliation below.
    - ``True`` (order side): the plain ``type`` metaclass does no merge, so each
      base's existing ``collection_attr`` is copied first (reverse iteration lets
      earlier bases override later ones, matching Python's MRO) and then
      ``own_items`` (the class body's ``attrs``) override inherited same-named
      declarations.

    A non-declaration class attribute shadows and removes an inherited declaration.
    The final base-precedence reconciliation also preserves that removal through
    diamond inheritance: an earlier base's tombstone must not let a declaration
    from a later base reappear. ``class_items`` preserves the raw class body when
    an upstream metaclass mutates it, while ``base_declarations_attr`` identifies
    that family's complete declaration map (including non-related declarations).

    A set declares each relation once (``reject_shared_relations``); a longer
    relation overlapping a shorter branch is checked once targets resolve
    (``reject_captured_branches``).
    """
    own_items = tuple(own_items)
    class_values = dict(own_items if class_items is None else class_items)
    base_declarations_attr = base_declarations_attr or collection_attr

    collected: OrderedDict[str, _D] = OrderedDict()
    if inherit_from_bases:
        for base in reversed(bases):
            # Every family class's ``collection_attr`` is the map this function stores below.
            inherited = declaration_map(
                introspection.mro_attr(base, collection_attr, {}),
                declaration_type,
            )
            for name, inherited_declaration in inherited.items():
                collected[name] = inherited_declaration
    for name, declaration in own_items:
        if is_real_instance(declaration, declaration_type):
            collected[name] = declaration
        elif name in collected:
            del collected[name]

    # Resolve every inherited candidate against direct-base precedence. A base
    # with the name in its complete declaration map owns that slot; otherwise a
    # normal class attribute anywhere in that base's MRO is a tombstone. This
    # catches the diamond case that a flattened declaration map cannot represent.
    missing = object()
    for name in tuple(collected):
        if name in class_values:
            continue
        for base in bases:
            # Each family class keeps its complete declaration map under this name.
            declarations = require(
                introspection.mro_attr(base, base_declarations_attr, {}),
                is_mapping,
            )
            if name in declarations:
                selected = declarations[name]
                if is_real_instance(selected, declaration_type):
                    collected[name] = selected
                else:
                    del collected[name]
                break
            if introspection.class_mro_attr(base, name, missing) is not missing:
                del collected[name]
                break
    reject_shared_relations(
        new_class.__qualname__,
        (
            (name, declaration, _declared_relation(name, declaration))
            for name, declaration in collected.items()
        ),
    )
    setattr(new_class, collection_attr, collected)
    for declaration in collected.values():
        declaration._bind_owner(new_class)
    return collected


def reject_shared_relations(
    owner_name: str,
    relations: Iterable[tuple[str, RelatedSetTargetMixin[object], tuple[str, ...]]],
) -> None:
    """Raise when two declarations claim the same relation segments.

    The collector supplies declared paths. ``FilterSet.get_filters`` also checks
    the resolved runtime paths its branches reach after descendant continuation.
    A flat filter leaf, an order term and a flat-path permission gate carry only
    that ORM path, and ``utils/permissions.py::walk_declared_relation_path`` reads it as the one
    declaration on the relation, so a second declaration on the same relation
    would leave the flat spelling reading the other one's target visibility,
    ``queryset=`` and gate.
    """
    claimed: dict[tuple[str, ...], str] = {}
    for name, declaration, relation in relations:
        prior = claimed.setdefault(relation, name)
        if prior != name:
            raise ConfigurationError(
                f"{owner_name}: {introspection.kind(declaration)}s "
                f"{prior!r} and {name!r} both declare the relation "
                f"{LOOKUP_SEP.join(relation)!r}. A set declares "
                "each relation once, since its flat leaves, order terms and permission gates "
                "read a relation path as the one declaration on it; keep one of them.",
            )


def _declared_relation(name: str, declaration: object) -> tuple[str, ...]:
    """Return the relation segments a declaration names.

    The relation is the declaration's ``field_name`` (the ORM accessor), or its
    attribute name when it declares none, read as the text it renders, so a lazy
    ``field_name`` names what its plain ``str`` spelling names, as
    ``utils/permissions.py::walk_declared_relation_path`` matches it.
    """
    field_name: object = getattr(declaration, "field_name", None)
    relation = name if field_name is None else field_name
    return tuple(introspection.text(relation).split(LOOKUP_SEP))


def reject_captured_branches(
    set_cls: type[object],
    related: Mapping[str, object],
    *,
    family: type[_FamilyT],
    related_attr: str,
    target_attr: str,
    reached_paths: Callable[[type[_FamilyT]], Iterable[str]],
) -> None:
    """Raise when a longer declaration's relation captures paths through a shorter branch.

    ``utils/permissions.py::walk_declared_relation_path`` reads the longest
    declaration a path starts with, so beside ``shelf`` a declaration on
    ``shelf__branch`` takes every path through ``shelf`` that continues into
    ``branch``: a flat filter leaf expanded from ``shelf``, or a nested order term
    under it, would read the longer declaration's target visibility, ``queryset=``
    and gate instead of ``shelf``'s. The pair is refused when ``shelf``'s target
    set reaches that continuation, through a path of its own (``reached_paths``)
    or through its related declarations, recursively; an overlap the target set
    never reaches (kanban's ``target_version`` beside
    ``target_version__milestone``) reads unambiguously and stays allowed. Runs
    when the set expands, since it reads resolved targets; ``related`` is the
    set's own declarations, the targets' are read under ``related_attr``. A target that
    is not a ``family`` class generates no input, so no path runs through it.
    """
    relations = [
        (name, declaration, _declared_relation(name, declaration))
        for name, declaration in related.items()
    ]
    for short_name, short, short_relation in relations:
        for long_name, long_declaration, long_relation in relations:
            if (
                len(long_relation) <= len(short_relation)
                or long_relation[: len(short_relation)] != short_relation
            ):
                continue
            target = read_attr(short, target_attr)
            remainder = long_relation[len(short_relation) :]
            if not (is_class(target) and issubclass(target, family)) or not _target_reaches(
                target,
                remainder,
                family=family,
                related_attr=related_attr,
                target_attr=target_attr,
                reached_paths=reached_paths,
            ):
                continue
            raise ConfigurationError(
                f"{set_cls.__qualname__}: {introspection.kind(long_declaration)} "
                f"{long_name!r} declares the relation {LOOKUP_SEP.join(long_relation)!r}, "
                f"which continues the relation {LOOKUP_SEP.join(short_relation)!r} of "
                f"{short_name!r} into {LOOKUP_SEP.join(remainder)!r}, a path the target "
                f"{target.__qualname__} of {short_name!r} reaches. Every "
                f"path through {short_name!r} into it would read {long_name!r} instead; drop "
                "one of them.",
            )


def _target_reaches(
    target: type[_FamilyT],
    remainder: tuple[str, ...],
    *,
    family: type[_FamilyT],
    related_attr: str,
    target_attr: str,
    reached_paths: Callable[[type[_FamilyT]], Iterable[str]],
) -> bool:
    """Return whether a path ``target`` exposes starts with the ``remainder`` segments.

    A path of ``target``'s own (``reached_paths``) starting with them, a related
    declaration with a target whose relation they start with or that starts
    them, recursing into its target for the rest; each recursion consumes at
    least one segment.
    """
    if any(
        tuple(path.split(LOOKUP_SEP))[: len(remainder)] == remainder
        for path in reached_paths(target)
    ):
        return True
    related: Mapping[str, object] = getattr(target, related_attr, {})
    for name, declaration in related.items():
        relation = _declared_relation(name, declaration)
        if relation[: len(remainder)] != remainder[: len(relation)]:
            continue
        child = read_attr(declaration, target_attr)
        # A ``None`` placeholder target generates no input, so no path runs through it.
        if not (is_class(child) and issubclass(child, family)):
            continue
        if len(relation) >= len(remainder) or _target_reaches(
            child,
            remainder[len(relation) :],
            family=family,
            related_attr=related_attr,
            target_attr=target_attr,
            reached_paths=reached_paths,
        ):
            return True
    return False


def expanded_once(
    cls: type[object],
    *,
    cache_attr: str,
    guard_attr: str,
    build: Callable[[], _T],
    on_reentry: Callable[[], _T] | None = None,
) -> _T:
    """Run ``build()`` under a class-level expansion cache + reentry guard.

    ``build`` re-runs on every call while it declines the cache write (a lazy
    related target keeps ``should_cache_expansion`` false).

    The control-flow skeleton shared by ``FilterSet.get_filters`` / ``OrderSet.get_fields``:

    - Return ``cls.__dict__[cache_attr]`` when populated. Read from the class's
      OWN ``__dict__`` (NOT ``getattr``) so a subclass never inherits a parent's
      completed expansion cache via MRO, and so an in-flight class cannot serve
      a half-built result (on the filter side the upstream ``super().__new__``
      triggers ``get_filters()`` before ``related_filters`` is stamped).
    - ``on_reentry`` (filter side only): when set AND ``cls`` is already mid-
      expansion (``guard_attr`` truthy in its own ``__dict__``), return
      ``on_reentry()`` -- the result for a call reading ``cls`` again while its
      build runs (a check inside the build, or a second thread), returned
      without being published. The filter side builds the same surface again;
      its expansion ends cycles by path, never through this guard. The order
      side passes ``None`` (its expansion never re-enters ``get_fields``).
    - Otherwise set ``guard_attr`` ``True`` on ``cls``, run ``build()`` (which
      owns the family-specific expansion AND the cache-write decision), and
      clear the guard in a ``finally``.

    Single-threaded contract: ``guard_attr`` is a class-level flag, not a
    thread-local one. Expansion runs during ``finalize_django_types()``
    (single-threaded) and once per class; parallel test runs that exercise the
    same set class from different threads can race the flag (the second thread
    short-circuits via ``on_reentry``, so it repeats the build's work unpublished,
    and the order side's second thread builds once more). Do not introduce a
    ``threading.local`` here without a real consumer call path requiring it.
    """
    own = class_namespace(cls)
    cached = own.get(cache_attr)
    if cached is not None:
        return cast("_T", cached)  # the slot holds what ``build()`` stored for this class
    if on_reentry is not None and own.get(guard_attr, False):
        return on_reentry()
    setattr(cls, guard_attr, True)
    try:
        return build()
    finally:
        setattr(cls, guard_attr, False)


def should_cache_expansion(cls: type[object], *, related_attr: str, target_slot: str) -> bool:
    """Return whether a set class's expansion result may be cached.

    The two-condition cache-write gate ``FilterSet.get_filters`` and
    ``OrderSet.get_fields`` share, single-sited beside
    ``expanded_once`` so the string-lazy-target rule (a CORRECTNESS rule:
    caching too early pins a half-resolved expansion) has one owner. Cache only
    when:

    1. ``related_attr`` (``related_filters`` / ``related_orders``) is on this
       class's OWN ``__dict__`` - not inherited from the family base, which
       carries the empty ``OrderedDict`` the metaclass sets on the in-flight
       class AFTER ``super().__new__`` returns; and
    2. every related entry's ``target_slot`` (``_filterset`` / ``_orderset``)
       is a real class - no unresolved string forward references remain.

    What either family caches is the class's own expansion, rooted at that
    class (``FilterSet._expand_along`` / ``OrderSet.get_fields``), so a cached
    value never depends on which class expanded first.
    """
    own = class_namespace(cls)
    # The set metaclass stores ``related_attr`` as a name-keyed declaration map.
    return related_attr in own and all(
        not is_str(read_attr(entry, target_slot))
        for entry in require(own[related_attr], is_mapping).values()
    )


def require_field_names(
    set_cls: type[object],
    value: object,
    *,
    subject: str,
    accepted: str,
    meta_attr: str = "fields",
) -> list[str]:
    """Return a family's ``Meta.fields`` / ``Meta.exclude`` entries as field names, or fail closed.

    Fails closed when the declaration cannot be walked twice.

    Both set families re-run their expansion: ``FilterSetOptions`` stores
    ``Meta.fields`` verbatim and upstream ``get_fields`` consumes it into a
    fresh ``OrderedDict`` per call, and ``OrderSet._expand_meta_fields`` re-runs
    whenever a lazy related target keeps ``should_cache_expansion`` from writing
    the cache. A one-shot declaration therefore expands correctly on the first
    walk and silently to an EMPTY or partial field set on every later one, which
    is why the shape is rejected before the first iteration rather than after
    the divergence. The filter family's ``Meta.exclude`` is consumed the same
    way: upstream ``get_fields`` answers ``f not in exclude`` once per field, so
    a one-shot exclude is exhausted by the first membership test and every later
    field passes (the excluded column becomes a filter), and a bare string
    answers that test by substring. The same gate refuses both shapes there,
    and in the order family's ``Meta.exclude`` (``OrderSet._read_meta_exclude``).
    A lazy translation string is a bare string here: its proxy is no ``str``,
    but it iterates and answers membership as the text it stands for, so it is
    refused with the same message, naming its proxy class.

    Every entry of a re-readable declaration is then held to the field-name gate.
    Both families read a declaration through
    ``utils/inputs.py::plain_set_meta_fields`` first, so a ``str`` subclass (a
    ``StrEnum`` member) arrives as the plain text it spells and the exact-``str``
    test sees only entries that are not strings at all: a ``None``, bytes, a
    number or a nested list would otherwise match no field in an exclude (a
    silent no-op) and reach a raw ``AttributeError`` / ``TypeError`` in a
    field list.

    ``subject`` is the family label, ``accepted`` the family's own list of
    legal spellings for the declaration (the filter family's ``Meta.fields``
    also accepts a lookup-bag dict and both families' ``Meta.fields`` accept
    ``'__all__'``), and ``meta_attr`` the ``Meta`` attribute the message names;
    the contract sentence itself is shared.
    """
    if is_re_readable_field_declaration(value):
        names: list[str] = []
        for name in value:
            if type(name) is not str:
                raise ConfigurationError(
                    f"{subject} {set_cls.__qualname__}.Meta.{meta_attr} entries must be "
                    f"field-name strings; got {introspection.kind(name)} ({name!r}).",
                )
            names.append(name)
        return names
    raise ConfigurationError(
        f"{subject} {set_cls.__qualname__}.Meta.{meta_attr} must be {accepted}; got "
        f"{introspection.kind(value)} ({value!r}). Accepted: a re-readable collection of "
        "field names -- list, tuple, set, frozenset, dict keys/values, or another sized "
        "collection; not a one-shot iterator or generator, and not a bare string.",
    )


def require_lookup_names(set_cls: type[object], field_name: str, lookups: object) -> None:
    """Refuse a lookup-bag ``Meta.fields`` value that is no ``"__all__"`` or lookup-name list.

    The value gate beside ``require_field_names``' key gate in a FilterSet's dict
    declaration (``{"name": ["exact", "icontains"]}``). django-filter walks the value
    as the field's lookups, so a bare string is read letter by letter (``"exact"``
    becomes the lookup ``"e"``), ``None`` / a number / bytes or a non-string member
    reach a raw ``TypeError``, and a one-shot iterator is consumed by the first
    expansion and publishes no filters on every later one. The value must be the
    per-field ``"__all__"`` shorthand (a lazy translation string spelling it
    included, which upstream compares as the text it stands for) or a re-readable
    collection (``utils/inputs.py::is_re_readable_field_declaration``) of exact
    ``str`` lookup names; ``utils/inputs.py::plain_set_meta_fields`` has already
    read every ``str`` subclass member (a ``StrEnum`` lookup) as its text.
    """
    if type(lookups) is str or issubclass(type(lookups), Promise):
        if lookups == "__all__":
            return
    elif is_re_readable_field_declaration(lookups):
        for lookup in lookups:
            if type(lookup) is not str:
                raise ConfigurationError(
                    f"FilterSet {set_cls.__qualname__}.Meta.fields[{field_name!r}] entries "
                    f"must be lookup-name strings; got {introspection.kind(lookup)} "
                    f"({lookup!r}).",
                )
        return
    raise ConfigurationError(
        f"FilterSet {set_cls.__qualname__}.Meta.fields[{field_name!r}] must be '__all__' or "
        "a re-readable collection of lookup-name strings; got "
        f"{introspection.kind(lookups)} ({lookups!r}).",
    )


def reject_unknown_exclude_names(
    set_cls: type[object],
    excluded: Iterable[str],
    *,
    subject: str,
    model: object,
    listed: Iterable[str],
    declared: Iterable[str],
    declared_kind: str,
) -> None:
    """Refuse a ``Meta.exclude`` name the exclude cannot remove from the set.

    An exclude only ever removes a name from the ``Meta.fields`` expansion, so a
    misspelt one (``"emial"``) removes nothing and leaves the column it meant
    filterable or orderable. ``declared`` is every name the set declares, its
    own and inherited declarations alike, tombstones (``name = None``) already
    dropped: a declared filter or ``RelatedFilter`` / ``RelatedOrder`` branch is
    published whatever the exclude says, so excluding one is refused first, with
    the remedy (remove the declaration, or disable an inherited one with
    ``name = None``), as DRF's ``ModelSerializer`` refuses an excluded declared
    field. Every other name must be a field ``model._meta.get_fields()`` reports
    (reverse relations, many-to-many and the primary key's own name included) or
    one of ``listed``, the set's ``Meta.fields`` entries (a listed path may be
    excluded before it is validated); any other name raises
    ``ConfigurationError`` naming the set, the unknown names and the legal ones,
    as ``DjangoType`` and the write flavors refuse an unknown ``Meta.exclude``
    name. A ``model`` that is not a model class has no field names to check
    against, so a model-less set is checked only against its declarations.
    ``declared_kind`` names the family's declarations in the message.
    """
    excluded_names = set(excluded)
    excluded_declarations = sorted(excluded_names & set(declared))
    if excluded_declarations:
        raise ConfigurationError(
            f"{subject} {set_cls.__qualname__}.Meta.exclude names declared "
            f"{declared_kind}: {excluded_declarations}. An exclude never removes a "
            "declaration: remove it, or disable an inherited one with "
            f"`{excluded_declarations[0]} = None` in the class body.",
        )
    if not is_model_class(model):
        return
    legal = {field.name for field in model._meta.get_fields()} | set(listed)
    unknown = sorted(excluded_names - legal)
    if unknown:
        raise ConfigurationError(
            f"{subject} {set_cls.__qualname__}.Meta.exclude names unknown fields: "
            f"{unknown}. Available: {sorted(legal)}. Exclude only a field of "
            f"{model.__name__} or a Meta.fields entry.",
        )


def require_sweep_model(
    set_cls: type[object],
    model: _T | None,
    *,
    fields_declared: bool,
    noun: str,
) -> _T:
    """Return ``Meta.model`` for a whole-set sweep, or refuse the declaration naming the set.

    Both families resolve ``Meta.fields = "__all__"``, and ``Meta.exclude`` with
    no ``Meta.fields`` ("exclude with no fields implies all other fields"), to
    every field of ``Meta.model``; without a model there is nothing to sweep.
    The refusal runs where the sweep is expanded, never at class creation, so a
    model-less base set whose subclass supplies the model still builds.
    ``fields_declared`` says which spelling the set used and ``noun`` names the
    family's field kind in the message.
    """
    if model is not None:
        return model
    declaration = (
        "Meta.fields = '__all__'"
        if fields_declared
        else "Meta.exclude without Meta.fields (the '__all__' sweep minus exclude)"
    )
    raise ConfigurationError(
        f"{set_cls.__name__}.{declaration} requires Meta.model "
        f"so the {noun} field names can be derived from "
        "model._meta.get_fields().",
    )


@dataclass(frozen=True)
class SetLifecycleAttrs:
    """The class-level lifecycle attribute names a set family resets / caches under.

    Single source for the attr-name strings otherwise re-spelled across a
    family's class body, its ``get_filters`` / ``get_fields`` expansion, and the
    ``registry.clear()`` binding-state reset (the tuple
    ``utils/inputs.py::make_set_input_namespace``'s clear consumes). Each family
    declares ONE instance on its set class.
    """

    owner: str  # the finalizer-bound owner-definition slot (``_owner_definition``).
    cache: (
        str  # the completed-expansion cache slot (``_expanded_filters`` / ``_expanded_fields``).
    )
    guard: str  # the expansion reentry-guard slot (``_is_expanding_filters`` / ``_is_expanding_fields``).
    # Family-specific EXTRA class-level slots published atomically alongside the
    # expansion cache (empty for the order family). The filter family adds its
    # expansion-snapshot slot (the published table and its routed names) here so
    # ``registry.clear()`` resets both TOGETHER, by construction: a free-floating
    # fourth class attribute would survive the clear that deletes ``cache`` and
    # pair stale routed names with a rebuilt ``base_filters``.
    extra: tuple[str, ...] = ()

    @property
    def binding_attrs(self) -> tuple[str, ...]:
        """The ``(owner, cache, guard, *extra)`` tuple ``make_set_input_namespace``'s clear resets."""
        return (
            self.owner,
            self.cache,
            self.guard,
            *self.extra,
        )


def _fire_gate_on_class(
    gate_cls: type[object],
    field_path: str,
    request: object,
    *,
    fired: dict[type[object], set[str]],
) -> None:
    """Fire ``check_<field_path>_permission`` on a fresh bare instance of ``gate_cls``.

    Deduped via the per-class set inside the shared ``fired`` map -- matching the
    ``object.__new__(cls)`` bare-instance contract
    ``ActiveInputPermissionMixin._run_permission_checks`` uses (the gate is a
    ``check_X_permission(self, request)`` method that needs no constructed set).
    """
    class_fired = fired.setdefault(gate_cls, set())
    invoke_permission_method(object.__new__(gate_cls), field_path, request, fired=class_fired)


@dataclass(frozen=True)
class ActiveInputPermissionAttrs:
    """Per-family configuration for ``ActiveInputPermissionMixin``.

    The gate walk is ``ActiveInputPermissionMixin._run_permission_checks``; the
    gate primitives it calls are single-sited in ``utils/permissions.py``.
    What ``FilterSet`` and ``OrderSet`` would otherwise re-spell as twin
    thin wrappers is the family shape.

    Five of its axes are not permission axes at all - they are the neutral
    traversal shape ``utils/input_values.py::SetInputTraversal`` already
    declares. This class CONTAINS that shape rather than re-declaring its axes
    field-for-field and copying them across, so a sixth traversal axis is one edit rather
    than three plus a declaration per family, and the gate-time and apply-time
    classifications are the same object rather than two objects a copy keeps in
    step.

    What stays here are the two axes the traversal has no opinion on:
    ``target_attr`` (the attribute on a declared related object that resolves
    the child set - ``filterset`` / ``orderset``, used only by the permission
    recursion) and ``family_label`` (the GraphQL family name
    ``request_from_info`` puts in a ``ConfigurationError``).
    """

    family_label: str
    target_attr: str
    traversal: SetInputTraversal


class ActiveInputPermissionMixin:
    """spec-027 / spec-028 Decision 8 permission facade shared by ``FilterSet`` and ``OrderSet``.

    Subclasses declare one ``_permission: ActiveInputPermissionAttrs`` and
    inherit the request / branch / active-field / run surface that
    ``_run_permission_checks`` re-enters. Family-only work stays
    on overridable hooks:

    - ``_permission_fallback_path`` -- filter reads a head's gate path from
      its lookup table; order uses the python attr verbatim.
    - ``_check_permission_depth`` -- filter caps logical-branch nesting;
      order has no operator bag, so the default is a no-op (related
      recursion is already capped inside ``_run_permission_checks``).
    - ``_run_logic_permission_checks`` -- filter recurses ``and`` / ``or`` /
      ``not``; order has none.
    - ``_permission_walk_gates`` -- filter names the gates each active leaf's ORM
      path fires; order walks its source paths alone.
    - ``_gate_path_spells_relations`` -- whether a gate path is an ORM path
      whose declared hops fire their gates; filter answers no for a declared
      head's name, order walks every source path.

    Apply pipelines stay family-owned: filters still derive related
    visibility and validate a django-filter form; orders still flatten to
    ``OrderBy``. Those contracts do not share a driver.
    """

    # Read off ``cls`` on every walk, never cached, so a subclass override reaches both the
    # apply path and the gates: both classify through ``_permission.traversal``.
    _permission: ClassVar[ActiveInputPermissionAttrs]

    @classmethod
    def _request_from_info(cls, info: object) -> object:
        """Resolve the Django request from ``info.context``.

        Thin delegate to ``utils/permissions.py::request_from_info``.
        """
        return request_from_info(info, family_label=cls._permission.family_label)

    @classmethod
    def _iter_active_related_branches(cls, input_value: object) -> list[RelatedBranch]:
        """List ``(field_name, related_obj, child_input)`` for present related branches.

        Active-branch scoping: a related branch is "active" when its key is present
        in the input, regardless of the inner value's emptiness. Inactive branches
        are skipped end-to-end so an empty branch does not exercise the child's
        gates. The order side's top-level list is walked element by element, so the
        parent gate fires once per active branch occurrence (the caller's ``_fired``
        dedup collapses repeats per class).

        The ``RELATED`` records of ``iter_active_fields`` over the family traversal,
        in input-iteration order, which is immaterial here (the per-class ``_fired``
        dedup, the AND-commutative ``_apply_related_constraints`` narrowing, and the
        field-name-keyed visibility map are all order-independent). Field specs and
        logic keys never classify a related branch, so the walk reads neither.
        """
        traversal = replace(cls._permission.traversal, field_specs={}, logic_keys=frozenset())
        return [
            (field.python_attr, field.related_obj, field.raw_value)
            for field in iter_active_fields(cls, input_value, traversal)
            if field.kind == RELATED
        ]

    @classmethod
    def _permission_fallback_path(cls, python_attr: str) -> str:
        """Map a python attr to its permission source path when no field-spec exists.

        Default: the attr IS the path (order side). ``FilterSet`` reads the
        gate path its generated field would carry from its lookup table.
        """
        return python_attr

    @classmethod
    def _permission_walk_gates(cls, _input_value: object) -> tuple[tuple[type[object], str], ...]:
        """Return the ``(set class, gate path)`` pairs active leaves' ORM paths fire. Default: none.

        ``FilterSet`` answers with the gates the nested twin of each supplied
        leaf's ORM path fires (``utils/permissions.py::relation_path_gates``), so
        a declared filter whose ``field_name`` crosses a declared branch is gated
        like its nested twin.
        """
        return ()

    @classmethod
    def _gate_path_spells_relations(cls, _gate_path: str) -> bool:
        """Whether ``gate_path`` is an ORM path whose declared hops fire their gates. Default: yes.

        ``_run_permission_checks`` walks each
        gate path that answers yes (``relation_path_gates``). An order
        term's source path is its ORM path; ``FilterSet`` answers no for a
        declared head, whose gate path is its name.
        """
        return True

    @classmethod
    def _active_permission_targets(
        cls,
        input_value: object,
    ) -> tuple[list[str], list[RelatedBranch]]:
        """Partition active top-level fields into ``(leaf_paths, related_branches)`` in ONE walk.

        ``_run_permission_checks`` needs both the
        per-field gate paths (``LEAF``) and the related branches (``RELATED``) at the
        same nesting level. Running ``iter_active_fields`` once over
        ``cls._permission.traversal`` and partitioning by ``.kind`` removes a second
        full traversal per level. ``LOGIC`` records are dropped (the logical-branch
        recursion owns them). A leaf with no field spec gates on
        ``cls._permission_fallback_path``.
        """
        leaf_paths: list[str] = []
        branches: list[RelatedBranch] = []
        for field in iter_active_fields(cls, input_value, cls._permission.traversal):
            if field.kind == LEAF:
                leaf_paths.append(
                    field.spec.django_source_path
                    if field.spec is not None
                    else cls._permission_fallback_path(field.python_attr),
                )
            elif field.kind == RELATED:
                branches.append((field.python_attr, field.related_obj, field.raw_value))
        return leaf_paths, branches

    @classmethod
    def _check_permission_depth(cls, _depth: int) -> None:
        """Cap family-specific nesting. Default no-op; ``FilterSet`` overrides."""
        return

    @classmethod
    def _run_logic_permission_checks(
        cls,
        _input_value: object,
        _request: object,
        /,
        *,
        _fired: dict[type[object], set[str]],
        _bare: ActiveInputPermissionMixin,
        _depth: int,
    ) -> None:
        """Recurse into family-specific logical containers. Default no-op."""
        return

    @classmethod
    def _prepare_permission_input(cls, _input_value: object) -> None:
        """Populate family-specific provenance before traversal. Default no-op.

        A direct ``apply`` / permission call can reach the facade before the
        family's field-spec ledger has been built for this class, so the
        traversal would read empty provenance. Families that build their specs
        lazily populate them here; the facade itself stays single-sourced.
        """
        return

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
        """Fire ``check_<field>_permission(request)`` for fields in the input.

        Active-input-only: a declared ``check_*`` gate that is not exercised
        by this call leaves the queryset untouched. Recurses into each
        active related branch so the cookbook's nested-permission contract
        holds. Filter-only logical ``and`` / ``or`` / ``not`` recursion is
        the ``_run_logic_permission_checks`` hook. Family provenance that the
        traversal depends on is populated first via
        ``_prepare_permission_input``.

        ``_depth`` is the one traversal budget the logical and the related
        recursion share: a related branch re-enters the child set's
        ``_run_permission_checks`` at ``_depth + 1``, capped by
        ``assert_set_traversal_depth`` (``_MAX_LOGIC_DEPTH`` when the set defines
        one, ``DEFAULT_SET_INPUT_TRAVERSAL_DEPTH`` otherwise), so a self-referential
        branch raises a typed ``ConfigurationError`` instead of recursing input-deep.
        The child-set recursion and the parent's per-branch gate key different
        per-class dedup sets, so both fire once. A flat relation-traversal leaf
        fires the gates ``relation_path_gates`` reads off its gate path (when
        ``_gate_path_spells_relations`` answers yes) and the gates
        ``_permission_walk_gates`` names for its nested twin.
        """
        cls._prepare_permission_input(input_value)
        if is_inactive_value(input_value):
            return
        cls._check_permission_depth(_depth)
        if _fired is None:
            _fired = {}
        bare = _bare if _bare is not None else object.__new__(cls)
        class_fired = _fired.setdefault(cls, set())

        # ONE active-input traversal yields both the per-field gate paths and the
        # related branches for this level, rather than two separate
        # full walks of the same input. Gates key on the SOURCE FIELD (one fire per
        # field across all its lookups).
        field_paths, related_branches = cls._active_permission_targets(input_value)
        for field_path in field_paths:
            invoke_permission_method(bare, field_path, request, fired=class_fired)
            # A flat relation-traversal leaf (``category__name``) must ALSO fire the
            # target set's gate chain its nested twin (``category: {name}``) fires, or
            # the flat spelling silently bypasses the target gate. A gate path that
            # is a declared name, not an ORM path, walks nothing: whatever its leaf's
            # ORM path walks, ``_permission_walk_gates`` fires below.
            if cls._gate_path_spells_relations(field_path):
                for gate_cls, gate_path in relation_path_gates(cls, field_path):
                    _fire_gate_on_class(gate_cls, gate_path, request, fired=_fired)

        # A leaf whose ORM path walks a declared branch under a name of its own (a
        # declared filter, ``home_branch`` over ``branch``; a projected child filter
        # walking its own set's branch) fires the gates its nested twin fires; the
        # gate path above names only the leaf.
        for gate_cls, gate_path in cls._permission_walk_gates(input_value):
            _fire_gate_on_class(gate_cls, gate_path, request, fired=_fired)

        for field_name, related_obj, child_input in related_branches:
            # ``related_obj`` is a declaration ``sets_mixins.py::collect_related_declarations``
            # collected; its target property admits only ``None`` or the family's set class
            # (``RelatedSetTargetMixin._validate_target``). A target other than ``None`` that
            # is not a set class carrying the permission facade is a defect: refused before
            # any gate below fires, never skipped as a branch with no child set to check.
            child_target: object = getattr(related_obj, cls._permission.target_attr, None)
            if child_target is not None:
                child_set = require_class(child_target, ActiveInputPermissionMixin)
                # Child set is (usually) a different class; it keys its own per-class
                # set inside the shared ``fired`` map and allocates its own bare.
                # Thread the shared depth budget so a self-referential related branch
                # (``CardFilter.dependencies`` -> ``CardFilter``) is capped with a
                # typed error rather than recursing input-deep into a ``RecursionError``.
                next_depth = _depth + 1
                assert_set_traversal_depth(
                    child_set,
                    next_depth,
                    branch="related-branch",
                    input_noun="related",
                )
                child_set._run_permission_checks(
                    child_input,
                    request,
                    _fired=_fired,
                    _depth=next_depth,
                )
            # Per-branch gate on the parent (e.g. ``check_shelves_permission`` when
            # the ``shelves`` branch is active), deduped against the parent's set.
            invoke_permission_method(bare, field_name, request, fired=class_fired)
        cls._run_logic_permission_checks(
            input_value,
            request,
            _fired=_fired,
            _bare=bare,
            _depth=_depth,
        )


__all__ = (
    "ActiveInputPermissionAttrs",
    "ActiveInputPermissionMixin",
    "ClassBasedTypeNameMixin",
    "LazyRelatedClassMixin",
    "RelatedSetTargetMixin",
    "SetLifecycleAttrs",
    "collect_related_declarations",
    "declaration_map",
    "expanded_once",
    "reject_captured_branches",
    "reject_shared_relations",
    "reject_unknown_exclude_names",
    "require_field_names",
    "require_lookup_names",
    "require_sweep_model",
    "should_cache_expansion",
)
