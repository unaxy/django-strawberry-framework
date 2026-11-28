"""Canonical mutation operation vocabulary: ``create``, ``update``, ``delete``, and ``form``.

Single authoritative home for the write-side operation keys (``create``,
``update``, ``delete``, plus the plain form ``form`` sentinel) and what each maps to:
- input generator kinds (``CREATE``, ``PARTIAL``);
- consumer input override attributes (``input_class``, ``partial_input_class``);
- GraphQL argument structure (``id``, ``data``);
- Django model permission action codenames (``add``, ``change``, ``delete``).
"""

from __future__ import annotations

from django_strawberry_framework.exceptions import ConfigurationError

from .inputs import CREATE, PARTIAL

#: The operations taking a root ``id: ID!`` argument.
ID_OPERATIONS: frozenset[str] = frozenset({"update", "delete"})


def operation_takes_id(name: str) -> bool:
    """Return whether an operation takes a root ``id: ID!`` argument."""
    return name in ID_OPERATIONS


def operation_takes_data(name: str) -> bool:
    """Return whether an operation takes a root ``data: ...`` argument."""
    return name in {"create", "update", "form"}


#: Mapping of operation name to input generator kind (``CREATE`` / ``PARTIAL``)
#: for operations that materialize an input class.
NON_DELETE_OPERATION_INPUT_KIND: dict[str, str] = {"create": CREATE, "update": PARTIAL}

#: Consumer override attribute each non-delete model operation honors.
_OPERATION_INPUT_OVERRIDE_ATTR: dict[str, str] = {
    "create": "input_class",
    "update": "partial_input_class",
}

#: The create/update-only write operations shared across model, form, and serializer flavors.
NON_DELETE_WRITE_OPERATIONS: frozenset[str] = frozenset(NON_DELETE_OPERATION_INPUT_KIND)

#: The three valid model-flavor ``Meta.operation`` values (``create``, ``update``, ``delete``).
_VALID_OPERATIONS: frozenset[str] = frozenset({"create", "update", "delete"})

#: Mapping of operation name to Django model permission action codename (``add``, ``change``, ``delete``).
_OPERATION_PERMISSION_ACTION: dict[str, str] = {
    "create": "add",
    "update": "change",
    "delete": "delete",
}


def non_delete_operation_error(base_label: str, name: str, got: object) -> ConfigurationError:
    """Build the shared "operation must be create/update" reject.

    Single-sites the create/update-only operation reject message both the form and
    serializer ``_validate_meta`` raise for a bad / ``"delete"`` ``Meta.operation``:
    the SET (``NON_DELETE_WRITE_OPERATIONS``) is single-sourced AND the message
    string is too, so the two flavors cannot drift on the wording. ``base_label``
    names the offending base (``"DjangoModelFormMutation"`` /
    ``"SerializerMutation"``); ``got`` is the rejected value. Names the no-delete
    reason so a consumer who copied a ``036`` ``Meta.operation = "delete"`` gets a
    clear redirect rather than a bare allowed-values list.
    """
    return ConfigurationError(
        f"{base_label} {name}.Meta.operation must be one of "
        f"{sorted(NON_DELETE_WRITE_OPERATIONS)}; got {got!r}. "
        "(This flavor has no delete pipeline - declare a 036 DjangoMutation with "
        "operation='delete' instead.)",
    )
