"""Operation vocabulary for generated model-backed mutations.

The create, update, and delete tables identify root ID arguments, input kinds,
consumer input override attributes, and permission action codenames. The
plain-form sentinel belongs to the form input module.
"""

from __future__ import annotations

from .inputs import CREATE, PARTIAL

#: The operations taking a root ``id: ID!`` argument.
ID_OPERATIONS: frozenset[str] = frozenset({"update", "delete"})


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
_VALID_OPERATIONS: frozenset[str] = NON_DELETE_WRITE_OPERATIONS | {"delete"}

#: Mapping of operation name to Django model permission action codename (``add``, ``change``, ``delete``).
_OPERATION_PERMISSION_ACTION: dict[str, str] = {
    "create": "add",
    "update": "change",
    "delete": "delete",
}
