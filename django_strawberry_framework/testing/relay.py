"""Public Relay test helpers - ``global_id_for`` / ``decode_global_id``.

The two helpers consumer test suites use to mint and assert the durable
``GlobalID``s the strategy system emits (``docs/SPECS/spec-032-full_relay-0_0_9.md``
Decision 10). Lives under ``testing/`` (not the package root) because the
audience is consumer *test suites*.

``global_id_for`` uses a finalized Relay-Node type from the active registry.
The node ID slot contains ``str(id)``. The ``model`` and ``type+model``
strategies use the Django model label (``app_label.modelname``) in the type
slot. The ``type`` strategy uses the supplied schema's published name or
the default converter's spelling if no schema is supplied. For an ID from
a converter that renames the type, pass the emitting schema to both helpers.

``callable`` / ``custom`` raise ``ConfigurationError`` - those encoders run
on a live ``root`` the helper does not have, so it cannot promise the emitted
payload (a consumer with a custom encoder owns its own test helper).

``decode_global_id`` returns ``(target_type, node_id)`` and raises
``ConfigurationError`` when it cannot decode the ID. Given the same
``schema``, a type-name payload decodes to the emitting type; given none,
only while no other registered Relay-Node type shares its GraphQL name. A
model-label payload decodes to the model's lone or primary type, even when a
secondary type emitted it, as a live ``node(id:)`` does.

Import both helpers from ``django_strawberry_framework.testing.relay``.
"""

from typing import TYPE_CHECKING

from strawberry import relay

from django_strawberry_framework.exceptions import ConfigurationError
from django_strawberry_framework.registry import registry
from django_strawberry_framework.types.base import (
    _RELAY_NODE_GATE_INHERIT_TAIL,
    _RELAY_NODE_GATE_LEAD,
    STRING_GLOBALID_STRATEGIES,
)
from django_strawberry_framework.types.relay import (
    decode_global_id,
    encode_typename,
    published_node_type_name,
)

if TYPE_CHECKING:
    from strawberry.schema import Schema


__all__ = ["decode_global_id", "global_id_for"]


def _describe_probe(type_cls: object) -> str:
    """Name a refused ``type_cls`` probe for the refusal message without repr-ing it.

    A class reads by its ``repr`` (the historical message). Anything else is named
    by kind instead of value: an *instance* of a ``DjangoType`` passed where its
    class belongs can carry a ``repr`` that reads unset fields and raises, which
    would detonate this refusal with a raw ``AttributeError`` instead of the
    promised ``ConfigurationError``.
    """
    if isinstance(type_cls, type):
        return repr(type_cls)
    return f"a {type(type_cls).__name__} instance"


def global_id_for(
    type_cls: type[object],
    id: object,  # noqa: A002 - the GraphQL argument name
    *,
    schema: "Schema | None" = None,
) -> str:
    """Return the encoded ``GlobalID`` string ``type_cls`` emits for ``id``.

    Raises ``ConfigurationError`` for a type missing from the active registry,
    an unfinalized or non-Relay-Node type, a ``callable`` or ``custom``
    strategy, or a ``schema`` that does not publish a ``type``-strategy type
    as a Relay node.
    """
    definition = registry.get_definition(type_cls)
    if definition is None:
        raise ConfigurationError(
            f"global_id_for: {_describe_probe(type_cls)} is not a registered "
            "DjangoType subclass; "
            "pass the DjangoType class whose emitted id you want to mint.",
        )
    if not definition.finalized:
        # Gate on ``finalized`` FIRST. The strategy stamp is written in Phase
        # 2.5 - BEFORE Phase 3 flips ``finalized`` - so a partial-finalize
        # failure can leave a non-``None`` strategy on an unfinalized type;
        # reading the stamp before this gate would mint an id in violation of
        # the helper's "finalized Relay-Node-shaped type" contract.
        raise ConfigurationError(
            f"global_id_for: {definition.graphql_type_name} is not finalized; "
            "call finalize_django_types() first (directly, or by importing a "
            "schema module that calls it) - the GlobalID strategy is stamped "
            "at finalization.",
        )
    strategy = definition.effective_globalid_strategy
    if strategy is None:
        raise ConfigurationError(
            f"global_id_for: {definition.graphql_type_name} {_RELAY_NODE_GATE_LEAD} "
            f"{_RELAY_NODE_GATE_INHERIT_TAIL}",
        )
    if strategy not in STRING_GLOBALID_STRATEGIES:
        raise ConfigurationError(
            f"global_id_for: {definition.graphql_type_name} records the {strategy!r} "
            "GlobalID strategy, whose encoder runs on a live root this "
            "helper does not have, so it cannot promise the emitted payload. A "
            "consumer with a custom encoder owns its own test helper.",
        )
    if strategy == "type" and schema is not None:
        # The live ``type`` slot is Strawberry's ``info.path.typename``: the name
        # the executing schema published for the type. Read it off that schema's
        # published map, the same authority the decoder resolves it through.
        published = published_node_type_name(schema, type_cls)
        if published is None:
            raise ConfigurationError(
                f"global_id_for: {definition.graphql_type_name} is not published as a "
                "Relay-Node object type by the given schema; pass the schema whose "
                "emitted id you want to mint.",
            )
        return str(relay.GlobalID(type_name=published, node_id=str(id)))
    # The string-strategy branches of ``encode_typename`` never touch
    # ``root`` (only the ``callable`` branch does, and it is unreachable here per
    # the gate above), so the model-label payload comes from the exact code path
    # the live ``resolve_typename`` closure runs; the schema-less ``type`` payload
    # is the default converter's spelling of the type name.
    payload = encode_typename(definition, strategy, definition.origin, None)
    return str(relay.GlobalID(type_name=payload, node_id=str(id)))
