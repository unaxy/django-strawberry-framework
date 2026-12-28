"""Registry for ``DjangoType`` metadata, choice enums, and subsystem lifecycles.

Maps each Django model to the ``DjangoType`` classes declared for it, each type to
its definition, and ``(model, field_name)`` to a generated ``Enum``.
``types/finalizer.py::finalize_django_types`` resolves relations through it,
``types/converters.py::convert_choices_to_enum`` reuses one enum for every type
reading the same choice column, and the optimizer and the Relay, filter and write
decodes look types up in it per request.

The registry is a process-global singleton (``registry``). Test isolation
is via the ``clear()`` helper, typically wired into a ``pytest`` fixture.
"""

from __future__ import annotations

from enum import Enum
from typing import TYPE_CHECKING, Final, Literal

from strawberry import relay

from .exceptions import ConfigurationError
from .utils import introspection
from .utils._narrowing import is_class

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator

    from django.db import models

    from .types.base import DjangoType
    from .types.definition import DjangoTypeDefinition, GlobalIDStrategy


_subsystem_clears: dict[str, tuple[Callable[[], None], bool]] = {}


class _GlobalIDSettingUnset(Enum):
    """The one-member type of ``GLOBALID_SETTING_UNSET``, so an ``is`` check narrows it away."""

    UNSET = "unset"


# Sentinel for ``TypeRegistry._globalid_setting_snapshot`` before the first
# successful validation. ``None`` is a valid snapshot with no override configured.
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
    """Process-global registry of ``DjangoType`` definitions and generated enums.

    Type declaration and schema finalization mutate the registry during single-threaded
    startup; it takes no lock. Request handlers and resolvers may read it. ``clear``
    resets it for test isolation.

    ``models_with_multiple_types`` and ``iter_definitions`` walk copies of their maps, so
    a caller may register while iterating.
    """

    def __init__(self) -> None:
        """Start with no registered types, primaries or enums."""
        # The registration map: each type's definition, in registration order. Keys are
        # typed ``object`` because ``get_definition`` looks up any class. ``_types`` and
        # ``_primaries`` index it by model for the per-request ``get``.
        self._definitions: dict[object, DjangoTypeDefinition] = {}
        self._types: dict[type[models.Model], list[type[DjangoType]]] = {}
        self._primaries: dict[type[models.Model], type[DjangoType]] = {}
        # ``model -> {field_name: enum}``: the model class and the Django field's name.
        self._enums: dict[type[models.Model], dict[str, type[Enum]]] = {}
        self._type_teardowns: list[Callable[[], None]] = []
        self._finalized: bool = False
        # The finalizer retains the first validated ``RELAY_GLOBALID_STRATEGY``
        # value until ``clear()``. Each retry validates the current setting, and
        # the Relay loop uses the retained value.
        self._globalid_setting_snapshot: (
            GlobalIDStrategy | Literal[_GlobalIDSettingUnset.UNSET] | None
        ) = GLOBALID_SETTING_UNSET

    def _check_mutable(self) -> None:
        """Refuse mutation after ``mark_finalized``.

        ``DjangoType.__init_subclass__`` already refuses a new concrete type by then;
        this holds a direct registry call to the same rule, so it fails loud instead
        of silently corrupting the finalized snapshot.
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

    def register_type_teardown(self, teardown: Callable[[], None]) -> None:
        """Register one inverse for a framework-owned artifact on a consumer's class.

        A generated artifact that can leak into a later lifecycle, such as an
        owned class annotation, registers its exact inverse here. ``clear`` runs
        the callbacks before dropping the registrations, in reverse order.

        The callback owns identity checks for the artifact it created: teardown
        must never delete or overwrite a same-named consumer replacement.
        """
        self._check_mutable()
        self._type_teardowns.append(teardown)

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
        """Return the Django model of a registered ``DjangoType``, ``None`` for any other probe."""
        definition = self.get_definition(type_cls)
        return None if definition is None else definition.model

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

        Each finalize call that is not a no-op reads it once, for its
        primary-ambiguity audit and its two model-label GlobalID checks.
        """
        return (model for model, types in list(self._types.items()) if len(types) > 1)

    def get_definition(self, type_cls: object) -> DjangoTypeDefinition | None:
        """Return the collected definition for ``type_cls``, or ``None``."""
        # The probe is any object (a Strawberry definition's ``origin``, which is a
        # ``GraphQLScalarType`` instance for a scalar). Only a class can be a key, so a
        # non-class probe (which may not hash) answers ``None`` without a lookup.
        return self._definitions.get(type_cls) if is_class(type_cls) else None

    def definition_for_graphql_name(self, name: str) -> DjangoTypeDefinition:
        """Return the unique Relay-Node ``DjangoTypeDefinition`` for a GraphQL type ``name``.

        The SCHEMA-LESS GlobalID type-name decode (spec-031 Decision 8's candidate
        resolution from a type-name slot, for a ``types/relay.py::decode_global_id`` call made
        outside a request). It scans **Relay-Node definitions only** (a non-Node type
        can never be the target of a ``GlobalID``) for the spelling the default
        ``NameConverter`` publishes, ``definition.graphql_type_name``. That name honors
        ``Meta.name``, so an ``ItemType`` with ``Meta.name = "Item"`` decodes under ``Item``.
        The subclass test is the one ``types/relay.py::implements_relay_node`` applies, read
        off ``strawberry.relay.Node`` directly: ``types`` imports this module at load.

        Request-time decode reads the executing schema's published names first
        (``types/relay.py::node_definition_for_published_name``) and falls back to this
        scan only for a name that schema publishes nothing under.

        Raises:
            ConfigurationError: no Relay-Node definition matches ``name`` (the
                miss), or two or more share the same ``graphql_type_name`` (the
                ambiguity).

        """
        matches = [
            definition
            for type_cls, definition in self.iter_definitions()
            if issubclass(type_cls, relay.Node) and definition.graphql_type_name == name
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
        same enum, even if their published type names differ. Re-registering the
        same enum class before finalization is idempotent.

        Raises:
            ConfigurationError: the registry has been finalized or a
                different enum class is already cached for this field.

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

        Test-only - production code should never need to call this. A ``pytest``
        fixture gives each registry-using test a clean registry, so
        ``_check_mutable`` is intentionally not called: teardown must reset a
        finalized one. Type teardowns run first and undo the class artifacts they
        were registered for; subsystem callbacks run last and reset their own state, a
        set class's binding included. Finalized consumer classes remain otherwise mutated.
        """
        # A callback that raises stays registered, so a second ``clear`` runs it again.
        while self._type_teardowns:
            self._type_teardowns[-1]()
            _ = self._type_teardowns.pop()
        self._types.clear()
        self._primaries.clear()
        self._enums.clear()
        self._definitions.clear()
        self._finalized = False
        self._globalid_setting_snapshot = GLOBALID_SETTING_UNSET

        # A loaded subsystem with state to reset registered its own callback. This
        # preserves soft-dependency laziness and makes renames fail at the owner
        # import instead of silently leaving stale state behind here. A converter a
        # project registered is not reset.
        for clear in iter_subsystem_clears():
            clear()


registry: TypeRegistry = TypeRegistry()
