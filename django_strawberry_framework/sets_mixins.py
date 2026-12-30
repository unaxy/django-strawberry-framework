"""Mixins and lifecycle machinery shared by the ``FilterSet`` and ``OrderSet`` families.

``ClassBasedTypeNameMixin`` and ``LazyRelatedClassMixin`` are ported from
``django_graphene_filters/mixins.py``. The filter and order families also share
related declaration collection and its refusals, the ``Meta.fields`` and
``Meta.exclude`` gates and the expansion lifecycle here. Each family owns its
apply pipeline. The permission mixin delegates gate calls to
``utils/permissions.py``. The expansion helpers share class-local caching,
reentry guards and the reset slots consumed by
``utils/inputs.py::make_set_input_namespace``.
"""

from __future__ import annotations

from collections import OrderedDict
from dataclasses import dataclass
from itertools import permutations, product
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
    ActiveField,
    SetInputTraversal,
    assert_set_traversal_depth,
    is_inactive_value,
    iter_active_fields,
)
from .utils.inputs import is_re_readable_field_declaration
from .utils.permissions import (
    _named_segments,
    _set_model,
    declared_relation_segments,
    flat_path_gates,
    invoke_permission_method,
    relation_spellings,
    request_from_info,
)
from .utils.relations import is_model_class, relation_path_target
from .utils.strings import pascal_case

#: Django's ``import_string``: django-stubs types its result ``Any``; a lazy reference names
#: an arbitrary object, which the family gate then checks.
_import_object: Callable[[str], object] = import_string

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable, Mapping

    from django.db import models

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
    and a ``LOOKUP_SEP``-separated nested path, so every set family shares one
    naming rule. ``OrderSet`` keeps both default suffixes.

    Port of ``django_graphene_filters/mixins.py::ClassBasedTypeNameMixin``,
    using this package's ``utils/strings.py::pascal_case`` in place of
    the cookbook's ``stringcase.pascalcase``.
    """

    _root_type_suffix: str = "InputType"
    _field_type_suffix: str = "InputType"

    @classmethod
    def type_name_for(cls, field_path: str | None = None) -> str:
        """Return the GraphQL type name for this class or a sub-field path.

        An empty or all-underscore path supplies no stem and raises
        ``ConfigurationError``. The stem preserves edge underscores and a separator
        before a digit-leading segment. See ``utils/strings.py::pascal_case`` for
        the complete conversion.

        The class name and stem concatenate. For example, ``BookFilter`` with
        ``set_code`` and ``BookFilterSet`` with ``code`` both produce
        ``BookFilterSetCodeFilterInputType``.
        ``utils/inputs.py::claim_generated_type_name`` merges matching input shapes
        that claim the same generated name.
        Different shapes reached from one set fail at finalization. Different
        shapes from separate sets fail when a schema serves both.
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
    ``RelatedFilter`` and ``RelatedOrder`` use it for references between sets
    declared in the same module or imported later.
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
    the first owning set (a later bind, by a subclass or a second set, is a no-op),
    and a lazy ``.<target>`` property that resolves a string / callable target through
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
    - ``_family_class`` -- the family's set base, stored by the family's ``sets``
      module, which imports the declaration class.

    ``_validate_target`` is the resolved-target TYPE gate (a
    ``ConfigurationError`` for anything outside the family, else the set class
    it proved). Firing it inside ``_resolved_target`` -- not inline in each
    family's property getter -- means each new target is family-checked
    at the one seam all of them share (the BFS enqueue in
    ``utils/inputs.py::GeneratedInputArgumentsFactory._ensure_built``, the
    families' expansions, the finalizer's target audit, the permission
    traversal). Without the gate a wrong target, the twin family's set included,
    raises a raw ``AttributeError`` that names no declaration: in the filter
    family's expansion, or, since the order family's expansion passes over it, in
    that family's input build.

    Subclasses keep their family-named target property (``.filterset`` /
    ``.orderset``) as a thin wrapper over ``_resolved_target`` / ``_set_target``.
    """

    _target_attr: str
    _owner_attr: str
    _gate_words: tuple[str, str, str, str]
    _family_class: type[_SetT_co]
    _validated_target_memo: type[_SetT_co] | None = None

    def _bind_owner(self, owner: FilterSetMetaclass | OrderSetMetaclass) -> None:
        """Bind the owning set once; a second (possibly divergent) bind is a no-op."""
        if not hasattr(self, self._owner_attr):
            setattr(self, self._owner_attr, owner)

    def _owner_label(self) -> str:
        """Return the refusal subject naming this declaration's owner.

        ``_bind_owner`` is the one writer of the owner slot, and it stores a set
        class: a bound declaration reads its owner's qualname, an unbound one
        (slot absent, or not a class) reads ``<unbound>``. Both refusals that
        name the owner -- this mixin's target gate and the filter family's
        placeholder-queryset refusal -- compose this one derivation.
        """
        owner: type[object] | None = getattr(self, self._owner_attr, None)
        return owner.__qualname__ if is_class(owner) else "<unbound>"

    def _resolved_target(self) -> type[_SetT_co] | None:
        """Resolve and validate the target, reusing the previous successful class by identity.

        A substituted target goes through the family gate after resolution. Only
        an accepted class or ``None`` is stored back: a failed read stores nothing,
        so each retry resolves the declaration again.
        """
        current = read_attr(self, self._target_attr)
        memo = self._validated_target_memo
        if memo is not None and current is memo:
            return memo
        # ``_bind_owner`` is the one writer of the owner slot, and it stores a set class.
        owner: type[object] | None = getattr(self, self._owner_attr, None)
        resolved = self.resolve_lazy_class(current, owner)
        if resolved is None:
            # ``None`` is the shared skip-silently placeholder (the branch is
            # skipped at input emission and BFS enqueue) -- it never reaches
            # the family gate.
            setattr(self, self._target_attr, None)
            return None
        validated = self._validate_target(resolved)
        setattr(self, self._target_attr, validated)
        self._validated_target_memo = validated
        return validated

    def _validate_target(self, resolved: object) -> type[_SetT_co]:
        """Return a resolved target as the family's set class, or raise ``ConfigurationError``.

        Called with every non-``None`` RESOLVED target -- strings / callables
        have already been through ``resolve_lazy_class``.
        """
        if not (is_class(resolved) and issubclass(resolved, self._family_class)):
            owner_label = self._owner_label()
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

    ``collect_related_declarations`` stores the map under a class attribute its caller
    names, so a reader gets it back untyped; a value that is not a mapping of names to
    ``declaration_type`` instances raises ``TypeError``.
    """
    return {
        require_instance(name, str): require_instance(declaration, declaration_type)
        for name, declaration in require(stored, is_mapping).items()
    }


def collect_related_declarations(
    new_class: FilterSetMetaclass | OrderSetMetaclass,
    candidates: Iterable[str],
    own_items: Iterable[tuple[str, object]],
    *,
    declaration_type: type[_D],
    collection_attr: str,
    declarations_attr: str,
) -> OrderedDict[str, _D]:
    """Collect a metaclass's related-set declarations onto ``new_class`` and bind each.

    The shared ``FilterSetMetaclass`` / ``OrderSetMetaclass`` step: the
    ``declaration_type`` instances among ``candidates``, in that order, are stored on
    ``new_class`` under ``collection_attr`` and bound to it (``_bind_owner``, which keeps
    the first owner).

    ``own_items`` is the raw class body. A name it does not hold is read off the nearest
    class in the MRO that declares it in ``declarations_attr`` (that family's complete
    declaration map, so a non-related declaration shadows a related one) or holds it as
    any other class attribute, which removes the declaration.

    A set declares each relation once (``reject_shared_relations``); declarations
    whose relations overlap are compared again once targets resolve, in every
    spelling they answer for (``reject_captured_branches``).
    """
    own = dict(own_items)

    # Adapted from django/forms/forms.py::DeclarativeFieldsMetaclass (BSD; LICENSE.django):
    # its MRO walk, read from the nearest class.
    inherited = [
        (
            require(introspection.mro_attr(base, declarations_attr, {}), is_mapping),
            class_namespace(base),
        )
        for base in new_class.__mro__[1:]
    ]

    def nearest(name: str) -> object:
        if name in own:
            return own[name]
        return next(
            declared.get(name) for declared, body in inherited if name in declared or name in body
        )

    collected = OrderedDict(
        (name, declaration)
        for name in dict.fromkeys(candidates)
        if is_real_instance(declaration := nearest(name), declaration_type)
    )
    reject_shared_relations(
        new_class.__qualname__,
        (
            (name, declaration, declared_relation_segments(name, declaration))
            for name, declaration in collected.items()
        ),
    )
    setattr(new_class, collection_attr, collected)
    for declaration in collected.values():
        declaration._bind_owner(new_class)
    return collected


def reject_shared_relations(
    owner_name: str,
    relations: Iterable[tuple[str, object, tuple[str, ...]]],
) -> None:
    """Raise when two declarations claim the same relation segments.

    The collector supplies the declared paths, ``reject_captured_branches`` every
    path two overlapping declarations answer for. A flat filter leaf, an order term
    and a flat-path permission gate carry only that ORM path, and
    ``utils/permissions.py::walk_declared_relation_path`` reads it as the one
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


def undeclared_branch_refusal(
    set_cls: type[object],
    name: str,
    published: object,
    *,
    declared: bool,
    words: tuple[str, str, str, str],
) -> ConfigurationError:
    """Return the refusal of a branch a set's override publishes other than as it is declared.

    ``words`` names the set family, the method overridden, the declaration class and what a
    member that is no branch is called.
    """
    family, method, declaration, member = words
    return ConfigurationError(
        f"{family} {set_cls.__qualname__}: its {method}() publishes a "
        f"{introspection.kind(published)} under {name!r}, "
        + (
            f"in place of the {declaration} the class declares there. "
            if declared
            else f"where the class declares no {declaration}. "
        )
        + f"A related branch is read from its declaration: declare the {declaration} in the "
        f"class body, and publish any other {member} under a name no {declaration} holds.",
    )


def reject_captured_branches(
    set_cls: type[object],
    related: Mapping[str, object],
    *,
    family: type[_FamilyT],
    related_attr: str,
    target_attr: str,
    reached_paths: Callable[[type[_FamilyT]], Iterable[str]],
    copies_continue: bool,
) -> None:
    """Raise when the relation-path walk would read one declaration's paths as another's.

    ``utils/permissions.py::walk_declared_relation_path`` matches a path on every
    spelling a declaration answers for (``utils/permissions.py::relation_spellings``)
    and reads the longest. Two declarations answering for one spelling are one relation
    declared twice (``reject_shared_relations``).

    Beside ``shelf`` a declaration on ``shelf__branch`` takes each path the walk reads
    through ``shelf`` into ``branch``. A flat filter leaf expanded from ``shelf`` would
    be scoped by the longer declaration's target visibility and ``queryset=``, not by
    ``shelf``'s ``queryset=``, and would fire that declaration's gates beside its own; an
    order term nested under ``shelf`` would be scoped by that target visibility. A nested
    filter branch, the gates of a nested order term and a flat leaf the child set runs
    (``filters/base.py::ProjectedChildFilter``) read their own declarations.

    The pair is refused when ``shelf``'s target set reaches that continuation, through a
    path of its own (``reached_paths``) or through its related declarations, recursively.
    That holds for a ``flat=False`` ``shelf`` too, though no flat leaf is expanded from it,
    so this refusal never depends on ``shelf``'s flag. An overlap the target set never
    reaches (kanban's ``target_version`` beside ``target_version__milestone``) stays allowed:
    no flat leaf or order term meets it, and the ``RelatedFilter`` heads a raw form can name
    have a check of their own (``filters/sets.py::_refuse_captured_head``).

    ``copies_continue`` says which spellings of a branch are compared as the shorter
    one: the filter family's flat copies walk the continued spelling and are published
    under the declared one, so both; an order term keeps the declared one alone.

    Runs when the set expands, since it reads resolved targets, only those of
    declarations whose relations overlap; ``related`` is the set's own declarations,
    the targets' are read under ``related_attr``. A target that is not a ``family``
    class generates no input, so no path runs through it.
    """
    model = _set_model(set_cls)
    declared = {
        name: next(relation_spellings(model, name, declaration, target_attr))
        for name, declaration in related.items()
    }
    # The second spelling resolves the target, so it is read only where relations overlap.
    spellings = {
        name: tuple(relation_spellings(model, name, related[name], target_attr))
        if any(
            other != name and path[: len(relation)] == relation[: len(path)]
            for other, path in declared.items()
        )
        else (relation,)
        for name, relation in declared.items()
    }
    reject_shared_relations(
        set_cls.__qualname__,
        ((name, related[name], path) for name, paths in spellings.items() for path in paths),
    )
    for (name, own), (other_name, others) in permutations(spellings.items(), 2):
        for relation, longer in product(own if copies_continue else own[:1], others):
            if longer[: len(relation)] != relation:
                continue
            target = read_attr(related[name], target_attr)
            remainder = longer[len(relation) :]
            if not (is_class(target) and issubclass(target, family)) or not _target_reaches(
                target,
                _reached_model(model, relation),
                remainder,
                family=family,
                related_attr=related_attr,
                target_attr=target_attr,
                reached_paths=reached_paths,
            ):
                continue
            raise ConfigurationError(
                f"{set_cls.__qualname__}: {introspection.kind(related[other_name])} "
                f"{other_name!r} declares the relation {LOOKUP_SEP.join(longer)!r}, "
                f"which continues the relation {LOOKUP_SEP.join(relation)!r} of "
                f"{name!r} into {LOOKUP_SEP.join(remainder)!r}, a path the target "
                f"{target.__qualname__} of {name!r} reaches. A flat filter or an order term "
                "read by its relation path takes the longest declared relation the path starts "
                f"with, so {name!r} and {other_name!r} cannot share a set; drop one of them.",
            )


def _reached_model(
    model: type[models.Model] | None,
    relation: tuple[str, ...],
) -> type[models.Model] | None:
    """Return the model ``relation`` reaches from ``model``, ``None`` when it reaches none."""
    if not is_model_class(model):
        return None
    return relation_path_target(model, LOOKUP_SEP.join(relation))


def _target_reaches(
    target: type[_FamilyT],
    reached: type[models.Model] | None,
    remainder: tuple[str, ...],
    *,
    family: type[_FamilyT],
    related_attr: str,
    target_attr: str,
    reached_paths: Callable[[type[_FamilyT]], Iterable[str]],
) -> bool:
    """Return whether a path ``target`` exposes starts with the ``remainder`` segments.

    A path of ``target``'s own (``reached_paths``) counts, and so does one through a
    related declaration whose target is a ``family`` class: a relation starting with
    ``remainder`` reaches it, and a shorter relation ``remainder`` starts with reaches
    it when the declaration's target reaches the segments left. Each recursion
    consumes at least one segment.

    Every path is spelled by its fields' own names from ``reached``, the model the
    branch's relation reaches, as the walk reads it. ``target`` may be over another
    model of that one's inheritance chain, whose ``pk`` is another field: a path
    ``pk`` of a ``SelfServeDesk`` set reads ``venue_ptr`` below a relation reaching
    ``LendingDesk``, never ``lendingdesk_ptr``.
    """
    if any(
        _named_segments(reached, path)[: len(remainder)] == remainder
        for path in reached_paths(target)
    ):
        return True
    related: Mapping[str, object] = getattr(target, related_attr, {})
    for name, declaration in related.items():
        relation = next(relation_spellings(reached, name, declaration, target_attr))
        if relation[: len(remainder)] != remainder[: len(relation)]:
            continue
        child = read_attr(declaration, target_attr)
        # A ``None`` placeholder target generates no input, so no path runs through it.
        if not (is_class(child) and issubclass(child, family)):
            continue
        if len(relation) >= len(remainder) or _target_reaches(
            child,
            _reached_model(reached, relation),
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

    ``build`` re-runs on every call while it declines the cache write (a string
    related target keeps ``should_cache_expansion`` false).

    The control-flow skeleton shared by ``FilterSet.get_filters`` / ``OrderSet.get_fields``:

    - Return ``cls.__dict__[cache_attr]`` when populated. Read from the class's
      OWN ``__dict__`` (NOT ``getattr``) so a subclass never serves its parent's
      completed expansion.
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

    ``guard_attr`` is a class-level flag, not a thread-local one. An expansion
    runs in ``finalize_django_types()`` for a set it reaches, on first use for any
    other set (a ``FilterSet`` constructed in a view, say, on a request's thread),
    and while django-filter creates a ``FilterSet`` class. A second thread arriving
    mid-build gets ``on_reentry()``'s unpublished result on the filter side; on the
    order side it runs ``build()`` too. Either way it reads the same surface, built
    from the same declarations.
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

    Cache eligibility has two conditions:

    1. The class owns its related declaration map. The set metaclass
       installs this map after the base class construction returns, so the
       expansion django-filter runs while it creates the class is never cached.
    2. No raw target slot holds a real string. Target validation belongs to the related declaration.

    The cached expansion is rooted at this class, so the result is
    independent of which class expanded first.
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
    whenever a string related target keeps ``should_cache_expansion`` from writing
    the cache. A one-shot declaration therefore expands correctly on the first
    walk and silently to an EMPTY or partial field set on every later one, which
    is why the shape is rejected before the first iteration rather than after
    the divergence. The filter family's ``Meta.exclude`` is consumed the same
    way: upstream ``get_fields`` answers ``f not in exclude`` once per field, so
    a one-shot exclude is exhausted by the first membership test and every later
    field passes (the excluded column becomes a filter), and a bare string
    answers that test by substring. The same gate refuses both shapes there,
    and in the order family's ``Meta.exclude`` (``OrderSet._expand_meta_fields``).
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
    per-field ``"__all__"`` shorthand, which ``FilterSet.get_fields`` expands (a
    lazy translation string spelling it included), or a re-readable
    collection (``utils/inputs.py::is_re_readable_field_declaration``) of exact
    ``str`` lookup names; ``utils/inputs.py::plain_set_meta_fields`` has already
    read every ``str`` subclass member (a ``StrEnum`` lookup) as its text.
    """
    if type(lookups) is str or is_real_instance(lookups, Promise):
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
    """Return ``Meta.model`` for a whole-set sweep or raise an error naming the set.

    ``Meta.fields = "__all__"`` and ``Meta.exclude`` without ``Meta.fields`` both
    require a model when the sweep expands.
    Each family selects its own eligible fields after the model check.
    A model-less base may declare the sweep for a subclass that supplies a model.
    ``fields_declared`` selects the declaration spelling and ``noun`` names the
    family's field kind in the error.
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

    ``expanded_once`` and the ``registry.clear()`` binding-state reset
    (``utils/inputs.py::make_set_input_namespace``) read a family's slot names
    here instead of spelling them. Each family declares ONE instance on its set
    class, beside the slots themselves; its build writes the cache slot by name.
    """

    owner: str  # the finalizer-bound owner-definition slot (``_owner_definition``).
    cache: (
        str  # the completed-expansion cache slot (``_expanded_filters`` / ``_expanded_fields``).
    )
    guard: str  # the expansion reentry-guard slot (``_is_expanding_filters`` / ``_is_expanding_fields``).
    # Keep the filter expansion snapshot in the same reset list as its cache.
    extra: tuple[str, ...] = ()

    @property
    def binding_attrs(self) -> tuple[str, ...]:
        """The class slots cleared by the input namespace."""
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

    The traversal carries the shared field grammar.
    ``target_attr`` names the attribute that resolves a related declaration's
    child set. ``family_label`` supplies the family name to the missing-request
    diagnostic in ``utils/permissions.py::request_from_info``.
    """

    family_label: str
    target_attr: str
    traversal: SetInputTraversal


class ActiveInputPermissionMixin:
    """Permission facade shared by ``FilterSet`` and ``OrderSet`` (spec-027 and spec-028 Decision 8).

    Subclasses declare one ``_permission: ActiveInputPermissionAttrs`` and
    inherit the request / branch / active-field / run surface that
    ``_run_permission_checks`` re-enters. Family-only work stays
    on overridable hooks:

    - ``_permission_fields`` -- the active fields of one input level; order
      builds its field specs there when it has none.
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
    - ``_branch_gate_inputs`` -- the gate and the child inputs of an active
      related branch; filter reads its quantifiers and null flag, order takes
      the branch's value as the one child input.

    Apply pipelines stay family-owned: filters derive related visibility and
    validate a django-filter form; orders flatten to ``OrderBy``. Those contracts
    do not share a driver.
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
    def _branch_gate_inputs(cls, field: ActiveField) -> RelatedBranch:
        """Return the gate an active branch fires, its declaration and its child inputs.

        Default: the attr is the gate and the branch's value its one child input (the
        order side). ``FilterSet`` reads a branch's tests: a quantifier wrapper holds one
        child input per operator, a null flag none.
        """
        return field.python_attr, field.related_obj, (field.raw_value,)

    @classmethod
    def _permission_fallback_path(cls, python_attr: str) -> str:
        """Map a python attr to its permission source path when no field-spec exists.

        Default: the attr IS the path (order side). ``FilterSet`` reads the
        gate path its generated field would carry from its lookup table.
        """
        return python_attr

    @classmethod
    def _permission_walk_gates(
        cls,
        _fields: Iterable[ActiveField],
    ) -> tuple[tuple[type[object], str], ...]:
        """Return the ``(set class, gate path)`` pairs active leaves' ORM paths fire. Default: none.

        ``FilterSet`` answers with the gates the nested twin of each supplied
        leaf's ORM path fires (``utils/permissions.py::relation_path_gates``), so
        a declared filter whose ``field_name`` crosses a declared branch is gated
        like its nested twin.
        """
        return ()

    @classmethod
    def _gate_path_spells_relations(cls, _gate_path: str) -> bool:
        """Return whether a gate path is an ORM path whose hops fire their gates. Default: yes.

        ``_run_permission_checks`` walks each gate path that answers yes
        (``flat_path_gates``). An order term's source path is its ORM path;
        ``FilterSet`` answers no for a declared head, whose gate path is its name.
        """
        return True

    @classmethod
    def _active_permission_targets(
        cls,
        fields: Iterable[ActiveField],
    ) -> tuple[list[str], list[RelatedBranch]]:
        """Partition a level's active fields into ``(leaf_paths, related_branches)``.

        ``_run_permission_checks`` needs both the
        per-field gate paths (``LEAF``) and the related branches (``RELATED``) at the
        same nesting level, read off the one ``iter_active_fields`` walk of
        ``cls._permission.traversal`` it also hands ``_permission_walk_gates``.
        ``LOGIC`` records are dropped (the logical-branch
        recursion owns them). A leaf with no field spec gates on
        ``cls._permission_fallback_path``.
        """
        leaf_paths: list[str] = []
        branches: list[RelatedBranch] = []
        for field in fields:
            if field.kind == LEAF:
                leaf_paths.append(
                    field.spec.django_source_path
                    if field.spec is not None
                    else cls._permission_fallback_path(field.python_attr),
                )
            elif field.kind == RELATED:
                branches.append(cls._branch_gate_inputs(field))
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
    def _permission_fields(cls, input_value: object) -> list[ActiveField]:
        """Return the active fields of one input level, the gates' one read of it.

        Default: the family traversal's walk. A direct ``apply`` / permission call can
        reach the facade before the family's field-spec ledger has been built for this
        class; ``OrderSet``, which builds its specs lazily, answers with the walk that
        builds them.
        """
        return iter_active_fields(cls, input_value, cls._permission.traversal) or []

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

        Active-input-only: a declared ``check_*`` gate whose field the input
        leaves out does not fire. Recurses into each child
        input of each active related branch (``_branch_gate_inputs``) so the
        cookbook's nested-permission contract holds. Filter-only logical ``and``
        / ``or`` / ``not`` recursion is the ``_run_logic_permission_checks`` hook.
        ``_permission_fields`` reads each input level.

        ``_depth`` is the one traversal budget the logical and the related
        recursion share: a related branch re-enters the child set's
        ``_run_permission_checks`` at ``_depth + 1``, capped by
        ``assert_set_traversal_depth`` (``_MAX_LOGIC_DEPTH`` when the set defines
        one, ``DEFAULT_SET_INPUT_TRAVERSAL_DEPTH`` otherwise), so a self-referential
        branch raises a typed ``ConfigurationError`` instead of recursing input-deep.
        The child set's gates and the parent's per-branch gate are deduplicated
        per class, so both fire once; on a self-referential branch the two classes
        are one, and so is a gate both levels name. A flat relation-traversal leaf
        fires the gates ``flat_path_gates`` reads off its gate path (when
        ``_gate_path_spells_relations`` answers yes) and the gates
        ``_permission_walk_gates`` names for its nested twin.
        """
        if is_inactive_value(input_value):
            return
        cls._check_permission_depth(_depth)
        if _fired is None:
            _fired = {}
        bare = _bare if _bare is not None else object.__new__(cls)
        class_fired = _fired.setdefault(cls, set())

        # ONE active-input traversal yields the per-field gate paths, the related
        # branches and the leaves whose ORM paths fire their twins' gates for this
        # level, rather than separate full walks of the same input. Gates key on the
        # SOURCE FIELD (one fire per field across all its lookups).
        fields = cls._permission_fields(input_value)
        field_paths, related_branches = cls._active_permission_targets(fields)
        for field_path in field_paths:
            invoke_permission_method(bare, field_path, request, fired=class_fired)
            # A flat relation-traversal leaf (``category__name``) ALSO fires the gate chain
            # of its nested twin (``category: {name}``), or it bypasses the target gate. A
            # declared name is no ORM path: ``_permission_walk_gates`` fires its leaf's below.
            if cls._gate_path_spells_relations(field_path):
                for gate_cls, gate_path in flat_path_gates(cls, field_path):
                    _fire_gate_on_class(gate_cls, gate_path, request, fired=_fired)

        # A leaf whose ORM path walks a declared branch under a name of its own (a
        # declared filter, ``home_branch`` over ``branch``; a projected child filter
        # walking its own set's branch) fires the gates its nested twin fires; the
        # gate path above names only the leaf.
        for gate_cls, gate_path in cls._permission_walk_gates(fields):
            _fire_gate_on_class(gate_cls, gate_path, request, fired=_fired)

        for field_name, related_obj, child_inputs in related_branches:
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
                for child_input in child_inputs:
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
    "undeclared_branch_refusal",
)
