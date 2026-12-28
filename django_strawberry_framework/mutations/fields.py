"""``DjangoMutationField`` - the write-side field factory.

The write-side sibling of ``connection.py::DjangoConnectionField`` and
``relay.py::DjangoNodeField``, assigned with no class-attribute annotation
(``create_item = DjangoMutationField(CreateItem)``): the payload class exists only after
finalization, so the field refers to it, and to its input, lazily (spec-036 Decision 7). The
sync or async pipeline is chosen on each call (Decision 8), and Decision 14 fixes the arguments.

``id`` is the raw ``strawberry.ID`` string, which the package decodes itself
(``mutations/resolvers.py::coerce_lookup_id``), so a malformed one is a ``FieldError`` in the
payload rather than an error Strawberry raises while it converts the argument.
"""

from __future__ import annotations

import inspect
from typing import TYPE_CHECKING, Annotated

import strawberry
from strawberry.types import Info

from django_strawberry_framework.exceptions import ConfigurationError
from django_strawberry_framework.forms.inputs import FORM
from django_strawberry_framework.forms.sets import iter_form_mutations
from django_strawberry_framework.utils._narrowing import class_namespace, is_class
from django_strawberry_framework.utils.directives import factory_field
from django_strawberry_framework.utils.execution_mode import async_execution
from django_strawberry_framework.utils.input_values import UNSET

from .inputs import INPUTS_MODULE_PATH, payload_type_name
from .operations import ID_OPERATIONS, NON_DELETE_WRITE_OPERATIONS
from .sets import iter_mutations

if TYPE_CHECKING:
    from collections.abc import Sequence

    from django_strawberry_framework.write_mixins import WriteMutationClass

# The attribute name ``DjangoMutationField`` stamps its synthesized resolver with,
# pointing at the bound mutation class. ``schema.py::DjangoMutationExecutionContext``
# reads it back (through Strawberry's field extension) to recognize a generated
# top-level mutation field and open its completion-spanning transaction
# (mutation atomicity).
MUTATION_CLASS_MARKER = "_django_mutation_cls"


def _validate_mutation_target(mutation_cls: object) -> None:
    """Reject a bad ``DjangoMutationField`` target at the construction line (spec-036 / spec-038 Decision 5).

    A valid target is a class with its own ``_mutation_meta`` snapshot that a declaration ledger
    holds now, by identity. Ledger membership is the family test because the plain
    ``DjangoFormMutation`` is not a ``DjangoMutation``. A class that only inherits its snapshot, or
    whose snapshot outlived ``registry.clear()``, is one no finalization will bind. The bind
    outputs (``_input_class``, ``_payload_type_name``) are not required: the field is built at
    import, before the bind sets them.

    Raises ``ConfigurationError``, here rather than at finalize.
    """
    if not is_class(mutation_cls):
        raise ConfigurationError(
            f"DjangoMutationField requires a concrete DjangoMutation / DjangoFormMutation / "
            f"DjangoModelFormMutation / SerializerMutation subclass; got {mutation_cls!r}.",
        )
    if class_namespace(mutation_cls).get("_mutation_meta") is None:
        raise ConfigurationError(
            "DjangoMutationField requires a concrete mutation subclass with its own nested "
            f"Meta; {mutation_cls.__name__} is not a mutation, is an abstract base, or only "
            "inherits Meta, and is not registered for finalization. Declare Meta on "
            f"{mutation_cls.__name__}.",
        )
    if not any(entry is mutation_cls for entry in (*iter_mutations(), *iter_form_mutations())):
        raise ConfigurationError(
            f"DjangoMutationField target {mutation_cls.__name__} is not registered for "
            "finalization in the current registry lifecycle. Declare the mutation after the "
            "most recent registry.clear().",
        )


def _lazy_ref(type_name: str, module_path: str) -> object:
    """Return ``Annotated[<type_name>, strawberry.lazy(module_path)]``.

    Strawberry resolves the name in ``module_path``'s namespace at schema build, after the
    phase-2.5 bind has published the class there. The auth field factories build their payload
    and alias references with it too.
    """
    return Annotated[type_name, strawberry.lazy(module_path)]


def build_lazy_field_signature(
    arguments: list[tuple[str, object]],
    return_ref: object,
) -> inspect.Signature:
    """Build the ``__signature__`` a fixed root-field dispatcher needs.

    Strawberry's reserved ``info`` comes first, then each ``(name, annotation)`` pair as a
    keyword-only GraphQL argument, in the order given. The caller assigns the result as its
    dispatcher's ``__signature__``. The dispatchers of ``DjangoMutationField`` and the auth fields
    read nothing from a parent, so there is no ``root``.
    """
    params: list[inspect.Parameter] = [
        inspect.Parameter("info", inspect.Parameter.KEYWORD_ONLY, annotation=Info),
    ]
    params.extend(
        inspect.Parameter(name, inspect.Parameter.KEYWORD_ONLY, annotation=annotation)
        for name, annotation in arguments
    )
    return inspect.Signature(params, return_annotation=return_ref)


def _synthesized_mutation_signature(mutation_cls: WriteMutationClass) -> inspect.Signature:
    """Build the per-operation resolver ``__signature__`` (spec-036 Decision 14 / 7).

    ``data:`` refers to the input by the name and module the mutation class answers, and the
    payload always to ``mutations.inputs`` (spec-038 Decision 5). A serializer mutation answers a
    Python slot name, which can differ from the emitted GraphQL name.
    """
    meta = mutation_cls._mutation_meta
    operation = meta.operation

    arguments: list[tuple[str, object]] = []
    if operation in ID_OPERATIONS:
        arguments.append(("id", strawberry.ID))
    if operation in NON_DELETE_WRITE_OPERATIONS or operation == FORM:
        data_ann = _lazy_ref(mutation_cls.input_type_name(meta), mutation_cls.input_module_path)
        arguments.append(("data", data_ann))

    return_annotation = _lazy_ref(payload_type_name(mutation_cls.__name__), INPUTS_MODULE_PATH)
    return build_lazy_field_signature(arguments, return_annotation)


def DjangoMutationField(  # noqa: N802 - PascalCase like the other field factories
    mutation_cls: WriteMutationClass,
    *,
    description: str | None = None,
    deprecation_reason: str | None = None,
    directives: Sequence[object] = (),
) -> object:
    """Mount a generated field on the schema's ``Mutation`` type (spec-036 Decision 5).

    Pass a concrete, registered ``DjangoMutation``, ``DjangoModelFormMutation``,
    ``DjangoFormMutation``, or ``SerializerMutation`` declaration with its own
    validated snapshot. Assign the field without a class-attribute annotation
    (``create_item = DjangoMutationField(CreateItem)``). The factory supplies
    the operation's arguments and the lazy payload return annotation.

    The synthesized resolver uses ``async_execution()`` on each call to select
    the declaration's synchronous or asynchronous entry point.
    """
    _validate_mutation_target(mutation_cls)
    # The model-backed resolver takes an ID keyword even for create, which
    # supplies UNSET. The plain-form resolver's only input keyword is data.
    takes_id = mutation_cls._mutation_meta.operation != FORM

    def _resolve(info: Info[object, object], **kwargs: object) -> object:
        data = kwargs.get("data", UNSET)
        call_kwargs: dict[str, object] = {"data": data}
        if takes_id:
            call_kwargs["id"] = kwargs.get("id", UNSET)
        if async_execution():
            return mutation_cls.resolve_async(info, **call_kwargs)
        return mutation_cls.resolve_sync(info, **call_kwargs)

    _resolve.__signature__ = _synthesized_mutation_signature(mutation_cls)
    setattr(_resolve, MUTATION_CLASS_MARKER, mutation_cls)
    return factory_field(
        "DjangoMutationField",
        _resolve,
        description,
        deprecation_reason,
        directives,
    )
