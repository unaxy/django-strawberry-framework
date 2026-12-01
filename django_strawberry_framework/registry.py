"""Registry for ``DjangoType`` metadata, choice enums, and subsystem lifecycles.

Maps Django models to their generated ``DjangoType`` and ``(model,
field_name)`` to generated ``Enum`` classes. Used by:

- ``types/finalizer.py::finalize_django_types`` for relation resolution
  once target types are registered (``get`` for each relation still
  annotated with the pending sentinel, read through ``iter_definitions``).
- ``types/converters.py::convert_choices_to_enum`` for enum reuse across
  multiple ``DjangoType`` subclasses reading the same choice column.

The registry is a process-global singleton (``registry``). Test isolation
is via the ``clear()`` helper, typically wired into a ``pytest`` autouse
fixture.
"""

from __future__ import annotations

from enum import Enum
from typing import TYPE_CHECKING, Final, Literal

from .exceptions import ConfigurationError
from .utils import introspection
from .utils._narrowing import is_class, is_dict, require
from .utils.imports import import_attr_if_importable

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator

    from django.db import models

    from .types.base import DjangoType
    from .types.definition import DjangoTypeDefinition, GlobalIDStrategy


_subsystem_clears: dict[str, tuple[Callable[[], None], bool]] = {}


class _GlobalIDSettingUnset(Enum):
    """The one-member type of ``GLOBALID_SETTING_UNSET``, so an ``is`` check narrows it away."""

    UNSET = "unset"


# Sentinel for ``TypeRegistry._globalid_setting_snapshot`` meaning "not yet
# computed this build" - distinct from ``None``, which is a valid snapshot value
# (no ``RELAY_GLOBALID_STRATEGY`` override configured). The finalizer computes
# the validated setting once per finalization and stores it here; the cache
# boundary is the registry lifecycle, reset by ``clear()`` (spec-031 GlobalID
# setting snapshot).
GLOBALID_SETTING_UNSET: Final = _GlobalIDSettingUnset.UNSET


def register_subsystem_clear(
    clear: Callable[[], None],
    *,
    owner: str,
    before_bind: bool = False,
) -> None:
    """Register state teardown from the module that owns it.

    A callable registration cannot silently drift when an attribute is renamed or
    moved: importing the owner must resolve the function before registration can
    succeed. ``before_bind`` marks generated-state resets that the finalizer also
    runs before rebuilding generated types; every callback runs for the test-only
    full ``TypeRegistry.clear()`` lifecycle.

    ``owner`` is a stable logical identity, not an import path. It lets factory-
    generated callbacks register without colliding and lets ``importlib.reload``
    replace the old function object instead of accumulating duplicates. Optional
    subsystems remain lazy because only an imported owner can register.
    """
    _subsystem_clears[owner] = (clear, before_bind)


def iter_subsystem_clears(*, before_bind: bool = False) -> tuple[Callable[[], None], ...]:
    """Return an immutable snapshot of registered teardown callbacks.

    ``before_bind=True`` selects only per-pass generated-state resets. The default
    returns every registered callback for ``TypeRegistry.clear()``.
    """
    return tuple(
        clear
        for clear, runs_before_bind in _subsystem_clears.values()
        if not before_bind or runs_before_bind
    )


class TypeRegistry:
    """Process-global registry of generated GraphQL types and enums.

    Mutating methods are not guarded by a lock. This is safe because
    every production-path mutation runs at import time from
    ``DjangoType.__init_subclass__`` (single-threaded module loading);
    ``clear`` is test-only. Do not mutate the registry from a request
    handler or async resolver.

    Every map is keyed by a consumer class (a model, a ``DjangoType`` subclass), and
    every read that iterates one walks a snapshot, so a teardown or registration made
    during the walk cannot change it.
    """

    def __init__(self) -> None:
        """Start with no registered types, primaries, models or enums."""
        # The registration map: each type's definition, in registration order, keyed by any
        # object (``model_for_type`` / ``get_definition`` take any probe). ``_types`` and
        # ``_primaries`` index it by model for the per-request ``get``.
        self._definitions: dict[object, DjangoTypeDefinition] = {}
        self._types: dict[type[models.Model], list[type[DjangoType]]] = {}
        self._primaries: dict[type[models.Model], type[DjangoType]] = {}
        # ``model -> {field_name: enum}``: the model half of the key is an
        # identity key; the field name is a Django field's own ``str``.
        self._enums: dict[type[models.Model], dict[str, type[Enum]]] = {}
        self._type_teardowns: dict[type[DjangoType], list[Callable[[], None]]] = {}
        self._finalized: bool = False
        # The validated ``RELAY_GLOBALID_STRATEGY`` snapshot for the current
        # build, computed once by ``finalize_django_types`` and read by the Relay
        # loop. ``GLOBALID_SETTING_UNSET`` distinguishes "not yet computed" from a
        # ``None`` (no-override) snapshot; reset in ``clear()``.
        self._globalid_setting_snapshot: (
            GlobalIDStrategy | Literal[_GlobalIDSettingUnset.UNSET] | None
        ) = GLOBALID_SETTING_UNSET

    def _check_mutable(self) -> None:
        """Defense-in-depth guard: refuse mutation after ``mark_finalized``.

        ``DjangoType.__init_subclass__`` already rejects new subclasses
        once the registry is finalized; this check pins the same contract
        at the registry boundary so any out-of-band mutator (e.g., a late
        import triggered from a request handler) fails loud instead of
        silently corrupting the post-finalization snapshot.
        """
        if self._finalized:
            raise ConfigurationError(
                "TypeRegistry is finalized; mutators are import-time only "
                "(call registry.clear() before registering new types)",
            )

    def register(self, definition: DjangoTypeDefinition, *, primary: bool = False) -> None:
        """Register ``definition.origin`` and its definition for ``definition.model``.

        Multiple types may register against the same model; the optional
        ``primary`` keyword flags exactly one of them as the relation-
        resolution target. ``DjangoType.__init_subclass__`` is the only
        intended caller; see ``types/base.py``.

        Behavior:

        - First registration stores ``definition``, appends its type to
          ``_types[model]`` and sets ``_primaries[model]`` when ``primary=True``.
        - Re-registering the same definition object is a no-op when the
          ``primary`` flag matches the stored state; a mismatched flag in
          either direction raises (primary status is a declaration, not a
          mutable property).
        - A different definition for an already-registered type is refused.
        - A second ``primary=True`` type for one model is refused.

        Every refusal runs before anything is stored, so a refused call leaves
        the registry as it found it.

        Raises:
            ConfigurationError: a different definition for a registered type;
                primary flag flipped on re-register; duplicate-primary
                collision; the registry is finalized.

        """
        self._check_mutable()
        type_cls, model = definition.origin, definition.model
        stored = self._definitions.get(type_cls)
        if stored is not None:
            if stored is not definition:
                raise ConfigurationError(
                    f"{introspection.name(type_cls)} already has a registered DjangoTypeDefinition",
                )
            if primary != (self._primaries.get(model) is type_cls):
                raise ConfigurationError(
                    f"{introspection.name(type_cls)} is already registered for {introspection.name(model)}; "
                    "primary flag cannot be flipped on re-register",
                )
            return
        if primary:
            existing_primary = self._primaries.get(model)
            if existing_primary is not None:
                raise ConfigurationError(
                    f"Cannot register {introspection.name(type_cls)} as primary for "
                    f"{introspection.name(model)}; {introspection.name(existing_primary)} is already the "
                    "primary type",
                )
            self._primaries[model] = type_cls
        self._definitions[type_cls] = definition
        self._types.setdefault(model, []).append(type_cls)

    def register_type_teardown(
        self,
        type_cls: type[DjangoType],
        teardown: Callable[[], None],
    ) -> None:
        """Register one inverse for a framework-owned mutation of ``type_cls``.

        Finalization mutates consumer classes in place. Most of those mutations
        are intentionally one-way because one interpreter owns one schema-build
        lifecycle, but a generated artifact that can leak into a later test
        lifecycle must register its exact inverse here. ``clear`` and
        ``unregister`` run the callbacks before dropping the type registration,
        in reverse attachment order.

        The callback owns identity checks for the artifact it created: teardown
        must never delete or overwrite a same-named consumer replacement.
        """
        self._check_mutable()
        if type_cls not in self._definitions:
            raise ConfigurationError(
                f"Cannot register class teardown for unregistered type {introspection.name(type_cls)}",
            )
        self._type_teardowns.setdefault(type_cls, []).append(teardown)

    def _run_type_teardowns(self, type_cls: type[DjangoType]) -> None:
        """Run ``type_cls`` teardowns LIFO, retaining a failed callback for retry."""
        teardowns = self._type_teardowns.get(type_cls)
        if teardowns is None:
            return
        while teardowns:
            teardown = teardowns.pop()
            try:
                teardown()
            except Exception:
                teardowns.append(teardown)
                raise
        _ = self._type_teardowns.pop(type_cls)

    def unregister(self, type_cls: type[DjangoType]) -> None:
        """Remove all traces of ``type_cls`` from the registry.

        Public mutator that drops ``type_cls`` from ``_definitions``,
        ``_types[model]`` and ``_primaries`` (when ``type_cls`` was the
        primary), so its relations no longer take part in
        finalization. No-op when ``type_cls`` is not registered AND the
        registry has not been finalized - the ``_check_mutable()`` guard
        fires before the registration check, so post-finalize calls raise
        ``ConfigurationError`` even for unknown types. Test teardown that
        wants "clean up if present" semantics must run before
        ``finalize_django_types()``; consumers that need strictness can
        layer a check on top.

        Honours ``_check_mutable()``: after ``finalize_django_types()`` the
        finalized registry is the runtime lookup source for optimizer
        planning, the schema audit, relation-target resolution, and the
        reverse type/model lookup, so removing entries post-finalize
        would silently disable planning or produce false missing-target
        warnings for types that still exist in the built Strawberry
        schema. Tests that need to simulate a removed registration after
        finalize must use a test-local helper that bypasses the
        registry's public mutators.

        When ``type_cls`` is the primary for its model, the model loses
        its primary even if siblings remain - the caller is responsible
        for re-declaring a primary via a fresh registration cycle.
        """
        self._check_mutable()
        if type_cls not in self._definitions:
            return
        model = self._definitions[type_cls].model
        self._run_type_teardowns(type_cls)
        # ``register`` keeps ``_types[model]`` and ``_definitions`` in lock-step;
        # finding ``type_cls`` above guarantees ``type_cls`` is in ``_types[model]``,
        # and a model left with no registered type loses its key.
        types = self._types[model]
        types.remove(type_cls)
        if not types:
            _ = self._types.pop(model, None)
        _ = self._definitions.pop(type_cls, None)
        if self._primaries.get(model) is type_cls:
            _ = self._primaries.pop(model, None)
        # Connection-class cache eviction, skipped when ``connection.py`` is not
        # importable. The cache is keyed by the target type, so a leftover
        # entry is hygiene rather than correctness - but this method promises "all
        # traces", and ``clear()`` already purges the whole cache; eviction keeps
        # the two public mutators consistent. The attribute is ``connection.py``'s
        # own ``_connection_type_cache``, a dict keyed by ``DjangoType``
        # class, read by name to dodge the import cycle.
        cache = import_attr_if_importable(
            "django_strawberry_framework.connection",
            "_connection_type_cache",
        )
        if cache is not None:
            _ = require(cache, is_dict).pop(type_cls, None)

    def get(self, model: type[models.Model]) -> type[DjangoType] | None:
        """Return the relation-resolution target for ``model``, or ``None``.

        Three return states:

        - **Primary declared.** ``_primaries[model]`` is set; return it.
        - **Single registered type, no primary flag.** The
          single-type-per-model case; return that type.
        - **Multiple registered types and no declared primary.** Ambiguous
          state pending the ``finalize_django_types()`` audit; return
          ``None``. Callers cannot distinguish this from
          "no type registered" without checking ``types_for(model)``.
        """
        primary = self._primaries.get(model)
        if primary is not None:
            return primary
        candidates = self._types.get(model)
        if candidates is not None and len(candidates) == 1:
            return candidates[0]
        return None

    def model_for_type(self, type_cls: object) -> type[models.Model] | None:
        """Reverse-lookup: return the Django model for a registered ``DjangoType``.

        Used by ``DjangoOptimizerExtension`` to trace a resolver's
        GraphQL return type back to a Django model so it can walk
        ``model._meta.get_fields()`` against the resolver's selection set.
        Returns ``None`` for any unregistered probe (and for ``None`` itself,
        so the optimizer can pipeline through unwrapped wrapper types
        without an extra guard).
        """
        definition = self.get_definition(type_cls)
        return None if definition is None else definition.model

    def iter_types(self) -> Iterator[tuple[type[models.Model], type[DjangoType]]]:
        """Yield ``(model, type_cls)`` pairs once per registered type.

        A model with multiple registered types appears multiple times in
        the iterator; consumers that need a per-model action must dedupe
        by model. Public iterator so the schema audit does not reach into
        ``_types`` directly.
        """
        for model, type_list in list(self._types.items()):
            for type_cls in type_list:
                yield (model, type_cls)

    def primary_for(self, model: type[models.Model]) -> type[DjangoType] | None:
        """Return the explicitly declared primary type for ``model``, or ``None``.

        Strict ``_primaries`` lookup. Distinct from ``get()``: returns
        ``None`` for the single-type-no-primary case where ``get()``
        would return that lone type.
        """
        return self._primaries.get(model)

    def types_for(self, model: type[models.Model]) -> tuple[type[DjangoType], ...]:
        """Return every registered type for ``model`` in registration order.

        Immutable snapshot. Returns ``()`` for an unregistered model.
        """
        return tuple(self._types.get(model, ()))

    def models_with_multiple_types(self) -> Iterator[type[models.Model]]:
        """Yield each model that has at least two registered types.

        Drives ``_audit_primary_ambiguity`` without exposing the
        internal ``_types`` dict to the finalizer.
        """
        return (model for model, types in list(self._types.items()) if len(types) > 1)

    def get_definition(self, type_cls: object) -> DjangoTypeDefinition | None:
        """Return the collected definition for ``type_cls``, or ``None``."""
        # The stored keys are ``DjangoType`` classes but the probe is any object (a
        # Strawberry definition's ``origin``, which is a ``GraphQLScalarType`` instance
        # for a scalar), so the map is keyed by ``object``; only a class can be a key, and
        # a non-class probe (which may not hash) answers ``None`` without a lookup.
        return self._definitions.get(type_cls) if is_class(type_cls) else None

    def definition_for_graphql_name(self, name: str) -> DjangoTypeDefinition:
        """Return the unique Relay-Node ``DjangoTypeDefinition`` for a GraphQL type ``name``.

        The SCHEMA-LESS GlobalID type-name decode (spec-031 Decision 8's candidate
        resolution from a type-name slot, for a ``types/relay.py::decode_global_id`` call made
        outside a request). The ``type`` strategy's live slot is the name the
        executing schema published for the type; with no schema at hand this
        resolves the spelling the default ``NameConverter`` publishes,
        ``definition.graphql_type_name``, by scanning ``iter_definitions()`` for a
        unique match over **Relay-Node definitions only** - a non-Node type can
        never be the target of a ``GlobalID``. Request-time decode goes through
        ``types/relay.py::node_definition_for_published_name`` instead, which
        reads the schema's own published-name map.

        Keyed on ``definition.graphql_type_name`` (which honors ``Meta.name``),
        NOT the class's own name, so a class ``ItemType`` with ``Meta.name =
        "Item"`` emits ``Item:<pk>`` under the default converter and decodes by
        inverting the same function.

        A second production name-to-definition path, a decode key other than
        ``graphql_type_name``, or a wider population than Relay-Node types
        re-opens whether this scan stays the single inverse.

        Raises:
            ConfigurationError: no Relay-Node definition matches ``name`` (the
                miss), or two or more share the same ``graphql_type_name`` (the
                ambiguity).

        """
        # In-function import: ``registry.py`` is imported very early and must not
        # couple its module top to ``types.relay``; the ``clear()`` helpers and the
        # ``TYPE_CHECKING`` definition import follow the same in-function /
        # type-only convention. ``definition_for_graphql_name`` is a decode-time
        # call, well after module load, so the local import resolves cheaply.
        from .types.relay import implements_relay_node  # noqa: PLC0415 - import cycle

        matches = [
            definition
            for type_cls, definition in self.iter_definitions()
            if implements_relay_node(type_cls) and definition.graphql_type_name == name
        ]
        if len(matches) == 1:
            return matches[0]
        if not matches:
            raise ConfigurationError(
                f"No registered Relay-Node DjangoType has GraphQL type name {name!r}",
            )
        colliding = ", ".join(sorted(introspection.name(match.origin) for match in matches))
        raise ConfigurationError(
            f"GraphQL type name {name!r} is ambiguous across multiple Relay-Node "
            f"DjangoTypes ({colliding})",
        )

    def iter_definitions(self) -> Iterator[tuple[type[DjangoType], DjangoTypeDefinition]]:
        """Yield ``(type_cls, definition)`` pairs in registration order."""
        yield from [(definition.origin, definition) for definition in self._definitions.values()]

    def is_finalized(self) -> bool:
        """Return whether the registry has completed ``finalize_django_types()``."""
        return self._finalized

    def mark_finalized(self) -> None:
        """Mark the registry as finalized."""
        self._finalized = True

    def register_enum(
        self,
        model: type[models.Model],
        field_name: str,
        enum_cls: type[Enum],
    ) -> None:
        """Cache ``enum_cls`` for the ``(model, field_name)`` choice field.

        Two ``DjangoType``s pointing at the same choice column reuse the
        same enum, even if their published type names differ.

        Raises:
            ConfigurationError: an enum is already cached for
                ``(model, field_name)`` and it is a different class.
                Re-registering the *same* enum class is a no-op so the
                normal ``get_enum``-then-``register_enum`` cache pattern
                in ``convert_choices_to_enum`` still works under retry.

        """
        self._check_mutable()
        by_field = self._enums.setdefault(model, {})
        existing = by_field.get(field_name)
        if existing is not None and existing is not enum_cls:
            raise ConfigurationError(
                f"{introspection.name(model)}.{field_name} is already registered as "
                f"{introspection.name(existing)}",
            )
        by_field[field_name] = enum_cls

    def get_enum(self, model: type[models.Model], field_name: str) -> type[Enum] | None:
        """Return the cached enum for ``(model, field_name)``, or ``None``."""
        by_field = self._enums.get(model)
        return None if by_field is None else by_field.get(field_name)

    def clear(self) -> None:
        """Drop all registered types and enums and undo registered class artifacts.

        Test-only - production code should never need to call this.
        Wire into ``pytest`` autouse fixtures so each registry-using test
        starts with a clean registry. ``_check_mutable`` is intentionally
        not called so test teardown can reset a finalized registry; this
        is the only public mutator that bypasses the guard. Finalized
        consumer classes remain otherwise mutated; callbacks cover only
        explicitly registered, identity-safe framework artifacts.
        """
        for type_cls in reversed(list(self._type_teardowns)):
            self._run_type_teardowns(type_cls)
        self._types.clear()
        self._primaries.clear()
        self._enums.clear()
        self._definitions.clear()
        self._type_teardowns.clear()
        self._finalized = False
        self._globalid_setting_snapshot = GLOBALID_SETTING_UNSET

        # Every loaded subsystem announces its own teardown callback. This
        # preserves soft-dependency laziness and makes renames fail at the owner
        # import instead of silently leaving stale state behind here.
        for clear in iter_subsystem_clears():
            clear()


registry: TypeRegistry = TypeRegistry()
