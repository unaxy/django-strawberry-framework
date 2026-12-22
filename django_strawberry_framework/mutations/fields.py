"""``DjangoMutationField`` - the write-side field factory.

The write-side sibling of ``connection.py::DjangoConnectionField`` /
``relay.py::DjangoNodeField`` (every root field the package ships is a factory
assigned to a class attribute on an ``@strawberry.type``). Two properties make it
diverge from the read-side factories, both forced by timing, not style:

- **No class-attribute annotation** (spec-036 Decision 5 / Decision 7). The
  read-side factories read a consumer annotation naming a type that already
  exists at import (``DjangoConnection[CategoryType]``); the mutation payload is
  generated at ``finalize_django_types`` phase 2.5, AFTER ``@strawberry.type
  class Mutation`` evaluates its annotations, so there is no importable name to
  annotate with. The consumer writes ``create_item = DjangoMutationField(
  CreateItem)`` with no annotation, and this factory types the field itself via a
  ``strawberry.lazy`` forward-ref to the generated ``<Name>Payload`` on the
  synthesized resolver's return annotation - resolved at schema build, after the
  bind materializes the payload class.
- **Runtime ``async_execution()`` dispatch only** (spec-036 Decision 8). The
  ``DjangoListField`` async-detection asymmetry is "``is_async_callable``
  construction-time for a consumer ``resolver=`` / ``async_execution()`` runtime
  for the default generated resolver". A mutation pipeline is package-owned -
  there is NO consumer ``resolver=`` seam to inspect at construction - so only the
  runtime half applies: the single synthesized resolver dispatches per call via
  ``async_execution()`` (mirroring ``relay.py::DjangoNodesField._resolve``), so
  on a ``DjangoSchema`` one factory output works under both
  ``schema.execute_sync`` and ``await schema.execute``.

The per-operation argument signature is ``data: <Model>Input!`` (create), ``id``
+ ``data: <Model>PartialInput!`` (update), ``id`` only (delete) - spec-036
Decision 14. The ``id`` argument is the raw ``strawberry.ID`` string - the
``node(id: ID!)`` Relay-spec signature the shipped ``DjangoNodeField`` also uses
(relay.py::DjangoNodeField #"the Relay-spec signature"), so the package
interprets the id **server-side** rather than letting Strawberry's argument
conversion own it. The SDL renders
``id: ID!`` by design (the Relay-spec / node-field contract), and
``resolvers.py::coerce_lookup_id`` reads it by the target primary's Relay shape:
a Relay-Node primary takes a GlobalID, type-checked against the mutation's target
model (a malformed / unresolvable / wrong-model id is a ``FieldError`` on ``id``,
never coerced to a bare pk); a non-Relay primary, which no GlobalID names, takes
the raw pk (an uncoercible literal is the not-found ``FieldError``). The
relation ``<field>_id`` inputs follow the same rule by their target: the raw ``ID``
string for a Relay-Node target, decoded server-side (a malformed, wrong-model or hidden
*relation* id is the in-band relation ``FieldError``), and the raw pk type for a plain
target.

The field is assigned with no class-attribute annotation
(``create_item = DjangoMutationField(CreateItem)``); there is no ``.field()``
classmethod form on the mutation base.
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
from django_strawberry_framework.utils.directives import validated_field_directives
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

    The target must be a **concrete, validated** member of the mutation / form
    family: a class (not an instance / arbitrary value) with its own non-``None``
    ``_mutation_meta`` (the metaclass stamps it at class creation for a concrete
    subclass; an abstract base carries ``None``) that a declaration ledger records.

    The family is NOT recognized by ``issubclass(DjangoMutation)`` (spec-038
    Decision 5): the plain ``DjangoFormMutation`` is model-less and is NOT a
    ``DjangoMutation`` subclass. Only ``DjangoMutationMetaclass`` registers a class in
    the two declaration ledgers, so ledger membership is the family test.

    It does NOT require ``_input_class`` / ``_payload_type_name`` - those are BIND
    outputs populated at ``finalize_django_types``, and the field is constructed at
    import (when ``@strawberry.type class Mutation`` evaluates) BEFORE the bind
    runs. A failure raises ``ConfigurationError`` naming ``DjangoMutationField`` so
    the error fires at the assignment line, not at finalize.

    Concreteness is ownership- and lifecycle-sensitive: ``DjangoMutationMetaclass``
    stamps the validated snapshot and registers a class for phase-2.5 binding only
    when that class declares its own ``Meta``. An MRO lookup would let an
    unregistered child inherit its parent's snapshot, while a stale own snapshot
    can survive ``registry.clear()`` after its declaration has been drained. Both
    shapes would create lazy references to payloads that finalization cannot
    materialize, so this guard requires an own snapshot and current ledger entry.

    The class check reads the candidate's real type (``utils/_narrowing.py::is_class``),
    the own-namespace snapshot read runs no descriptor, and the ledger check compares by
    identity.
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
    # Either phase-2.5 declaration ledger binds it; membership is by identity.
    if not any(entry is mutation_cls for entry in (*iter_mutations(), *iter_form_mutations())):
        raise ConfigurationError(
            f"DjangoMutationField target {mutation_cls.__name__} is not registered for "
            "finalization in the current registry lifecycle. Declare the mutation after the "
            "most recent registry.clear().",
        )


def _lazy_ref(type_name: str, module_path: str) -> object:
    """Return ``Annotated[<type_name>, strawberry.lazy(module_path)]``.

    Strawberry resolves the name through the supplied module's namespace at
    schema build. The phase-2.5 bind publishes mutation input classes in
    ``mutations.inputs``, ``forms.inputs``, or ``rest_framework.inputs`` and all
    generated write payloads in ``mutations.inputs`` (spec-038 Decision 5).

    Shared field-factory machinery:
    the auth fixed-field factories (``login_mutation`` / ``logout_mutation`` /
    ``current_user``) build their ``strawberry.lazy`` payload / alias return refs
    through THIS helper rather than re-spelling ``Annotated[..., strawberry.lazy(...)]``
    in ``auth/``, so the one forward-ref shape stays single-sited.
    """
    return Annotated[type_name, strawberry.lazy(module_path)]


def build_lazy_field_signature(
    arguments: list[tuple[str, object]],
    return_ref: object,
) -> inspect.Signature:
    """Build the ``__signature__`` a fixed root-field dispatcher needs.

    Prepend Strawberry's reserved keyword-only ``info`` to the caller's
    ordered ``(name, annotation)`` pairs. The remaining parameters are
    keyword-only GraphQL arguments. The caller supplies the return annotation
    and assigns the result as its dispatcher's ``__signature__``.

    ``DjangoMutationField`` supplies ``strawberry.ID`` or a lazy ``data:`` reference
    as needed, and a lazy payload return annotation. The auth fixed-field
    factories supply their own arguments and return annotation. These
    dispatchers read nothing from a parent, so the signature omits ``root``.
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

    ``info`` is Strawberry-reserved (bound without becoming a GraphQL arg); the
    operation's GraphQL args follow:

    - ``create``: ``data: <Model>Input!`` (non-null, no default).
    - ``update``: ``id: ID!`` + ``data: <Model>PartialInput!``.
    - ``delete``: ``id: ID!`` only.

    These are the model input names. Model-form and serializer declarations
    follow the argument shape for their supported operations. A plain
    ``DjangoFormMutation`` takes only ``data:`` (spec-038 Decision 5).

    ``id`` uses ``strawberry.ID``. For ``data:``, ``mutation_cls.input_type_name(meta)``
    and ``mutation_cls.input_module_path`` select a lazy Python reference before
    finalization. Model, form and serializer declarations use
    ``mutations.inputs``, ``forms.inputs`` and ``rest_framework.inputs``, respectively.
    The serializer's Python slot name can differ from the emitted GraphQL name.

    All generated ``<Name>Payload`` return types resolve from ``mutations.inputs``
    and are non-null. Model-backed payloads have a nullable object slot.
    Plain-form payloads have ``ok`` and ``errors``.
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
    # The mutation-atomicity marker: ``DjangoMutationExecutionContext`` finds this
    # through the built field's ``strawberry-definition`` extension and wraps the field's
    # execution in the completion-spanning transaction.
    setattr(_resolve, MUTATION_CLASS_MARKER, mutation_cls)
    # Validate directives during field declaration, before Strawberry builds the schema.
    directives = validated_field_directives("DjangoMutationField", directives)
    return strawberry.field(
        resolver=_resolve,
        description=description,
        deprecation_reason=deprecation_reason,
        directives=directives,
    )
