"""Live HTTP form tests: a bound form's choices and instance must agree with its mutation.

A ``get_form`` override or the form's ``__init__`` may rebuild what the mutation read off the
form class. A model-choice field must still look its choice up in the rows, and by the column,
the input was decoded against, and a ``ModelForm``'s instance must be a row of the mutation's
model. Each disagreement refuses the request with no table changed; each agreeing spelling
writes the row.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from functools import partial
from typing import TYPE_CHECKING, TypeAlias

import pytest
import strawberry
from apps.glossary import models as glossary_models
from apps.library import models as library_models
from django import forms
from django.apps import apps
from django.db import models
from django.utils.functional import SimpleLazyObject
from form_rows import mutation_schema, stored_rows
from graphql_client import JSONObject, SchemaMount
from typing_extensions import override

from django_strawberry_framework import (
    DjangoFormMutation,
    DjangoModelFormMutation,
    DjangoMutationField,
    DjangoType,
    finalize_django_types,
)
from django_strawberry_framework.utils._narrowing import dict_of, pk_of, require_instance
from django_strawberry_framework.utils.typing import call_forwarded

if TYPE_CHECKING:
    from collections.abc import Iterable

    from django.forms.utils import _FilesT

pytestmark = pytest.mark.usefixtures("private_registry")

_MOUNT = SchemaMount(__name__, "graphql-form-agreement/")
urlpatterns = _MOUNT.urlpatterns

#: The pk of the row each request names, and the pk of another row of its model.
_PK = 901
_OTHER_PK = 902

#: ``ModelChoiceField`` with its model parameter solved, for a typed ``require_instance``.
_MODEL_CHOICE_FIELD: type[forms.ModelChoiceField[models.Model]] = forms.ModelChoiceField

#: Applied to the bound form at the end of its ``__init__`` or by a ``get_form`` override.
_Retune: TypeAlias = "Callable[[forms.BaseForm], None]"

#: Builds the form a ``get_form`` override returns from the bound data and located row.
_BuildForm: TypeAlias = "Callable[[dict[str, object], models.Model | None], forms.BaseForm]"

_Mutation: TypeAlias = "type[DjangoModelFormMutation | DjangoFormMutation]"


def _publish(model_class: type[models.Model], *fields: str, hidden: str | None = None) -> None:
    """Register ``model_class``'s primary type over ``fields``, hiding the row named ``hidden``."""

    def get_queryset(
        _cls: type[DjangoType],
        queryset: models.QuerySet[models.Model],
        _info: object,
    ) -> models.QuerySet[models.Model]:
        return queryset.exclude(name=hidden)

    meta = type("Meta", (), {"model": model_class, "fields": fields, "primary": True})
    hook = {} if hidden is None else {"get_queryset": classmethod(get_queryset)}
    _ = type(f"{model_class.__name__}Type", (DjangoType,), {"Meta": meta, **hook})


def _post_write(
    mutation: _Mutation,
    selection: str,
    data: Mapping[str, object],
    row: models.Model | None = None,
) -> JSONObject:
    """Send ``data`` through ``mutation``: a create or plain form, or an update of ``row``.

    ``write`` is indented: graphql-core 3.3.1 locates a field that opens a line on the line above.
    """

    @strawberry.type
    class Mutation:
        write = DjangoMutationField(mutation)

    finalize_django_types()
    input_class = mutation._input_class
    assert input_class is not None
    declared, located = ("", "") if row is None else ("$id: ID!, ", "id: $id, ")
    variables: dict[str, object] = {"data": data}
    if row is not None:
        variables["id"] = str(pk_of(row))
    return _MOUNT.payload(
        mutation_schema(Mutation),
        f"mutation({declared}$data: {input_class.__name__}!) {{\n"
        f" write({located}data: $data) "
        f"{{ {selection} errors {{ field messages codes path }} }} }}",
        variables,
    )


def _refused(message: str) -> JSONObject:
    """The whole response of a ``_post_write`` whose request raised ``message``."""
    location = {"line": 2, "column": 2}
    return {
        "data": None,
        "errors": [{"message": message, "locations": [location], "path": ["write"]}],
    }


def _stored_tables() -> dict[str, list[dict[str, object]]]:
    """Every row of every library and glossary table, through tables included.

    Only the models the two apps declare are read: another test module may register a model
    with no table under the same app label.
    """
    declaring = {library_models.__name__, glossary_models.__name__}
    return {
        model_class._meta.db_table: list(model_class._base_manager.order_by("pk").values())
        for model_class in apps.get_models(include_auto_created=True)
        if model_class.__module__ in declaring
    }


def _write_mutation(
    form_class: type[forms.BaseForm],
    operation: str = "create",
    fields: tuple[str, ...] | None = None,
    hooks: Mapping[str, object] | None = None,
) -> type[DjangoModelFormMutation]:
    """A ``ModelForm`` mutation ``Write`` over ``form_class``, declaring ``hooks``."""
    meta: dict[str, object] = {
        "form_class": form_class,
        "operation": operation,
        "permission_classes": [],
    }
    if fields is not None:
        meta["fields"] = fields
    return type(
        "Write",
        (DjangoModelFormMutation,),
        {"Meta": type("Meta", (), meta), **(hooks or {})},
    )


def _relation_form(
    model_class: type[models.Model],
    name: str,
    field: forms.Field,
    *others: str,
) -> type[forms.ModelForm[models.Model]]:
    """A ``ModelForm`` declaring the ``name`` column's field as ``field``, plus ``others``."""
    meta = type("Meta", (), {"model": model_class, "fields": (*others, name)})
    return type("RowForm", (forms.ModelForm,), {name: field, "Meta": meta})


def _retuned_in_init(
    form_class: type[forms.ModelForm[models.Model]],
    retune: _Retune,
) -> type[forms.ModelForm[models.Model]]:
    """A subclass of ``form_class`` whose ``__init__`` ends with ``retune``."""

    class RetunedForm(form_class):
        def __init__(
            self,
            data: Mapping[str, object] | None = None,
            files: _FilesT | None = None,
            instance: models.Model | None = None,
        ) -> None:
            super().__init__(data=data, files=files, instance=instance)
            retune(self)

    return RetunedForm


def _retuned_in_get_form(retune: _Retune) -> Callable[..., forms.BaseForm]:
    """A ``get_form`` override ending with ``retune`` on the form the default one builds."""

    def get_form(
        self: DjangoModelFormMutation,
        info: strawberry.Info[object, object],
        *,
        data: dict[str, object],
        files: dict[str, object],
        instance: models.Model | None = None,
    ) -> forms.BaseForm:
        form = DjangoModelFormMutation.get_form(
            self,
            info,
            data=data,
            files=files,
            instance=instance,
        )
        retune(form)
        return form

    return get_form


def _set_key(name: str, key: str | None) -> _Retune:
    """A retune setting the bound field ``name``'s ``to_field_name`` to ``key``."""

    def retune(form: forms.BaseForm) -> None:
        require_instance(form.fields[name], _MODEL_CHOICE_FIELD).to_field_name = key

    return retune


def _set_queryset(name: str, queryset: models.QuerySet[models.Model] | None) -> _Retune:
    """A retune assigning the bound field ``name`` the queryset ``queryset``."""

    def retune(form: forms.BaseForm) -> None:
        require_instance(form.fields[name], _MODEL_CHOICE_FIELD).queryset = queryset

    return retune


def _pick_mutation(field: forms.Field, retune: _Retune) -> type[DjangoFormMutation]:
    """A plain form declaring ``field`` as ``pick``, retuned in ``__init__``.

    Its ``perform_mutate`` stores a ``Series`` titled by the picked row's class and pk.
    """

    class PickForm(forms.Form):
        pick = field

        def __init__(
            self,
            data: Mapping[str, object] | None = None,
            files: _FilesT | None = None,
        ) -> None:
            super().__init__(data=data, files=files)
            retune(self)

    class Pick(DjangoFormMutation):
        class Meta:
            form_class = PickForm
            permission_classes = []

        @override
        def perform_mutate(
            self,
            form: forms.BaseForm,
            info: strawberry.Info[object, object],
        ) -> None:
            del info
            picked = require_instance(dict_of(form.cleaned_data)["pick"], models.Model)
            _ = library_models.Series.objects.create(
                title=f"{type(picked).__name__} {pk_of(picked)}",
            )

    return Pick


def _choice(
    model_class: type[models.Model],
    key: str | None = None,
) -> forms.ModelChoiceField[models.Model]:
    """A single-choice field over every ``model_class`` row, keyed by ``key``."""
    return forms.ModelChoiceField(queryset=model_class._base_manager.all(), to_field_name=key)


# ---------------------------------------------------------------------------
# A bound model-choice field and the rows and column the input was decoded against
# ---------------------------------------------------------------------------

#: A refused write: its mutation, the ``data`` sent and the row it updates.
_Probe: TypeAlias = "tuple[_Mutation, dict[str, object], models.Model | None]"


def _book() -> library_models.Book:
    branch = library_models.Branch.objects.create(name="Agreement branch")
    shelf = library_models.Shelf.objects.create(code="Agreement shelf", branch=branch)
    return library_models.Book.objects.create(title="Original", shelf=shelf)


def _loan_update(
    *,
    class_key: str | None = None,
    in_init: _Retune | None = None,
    in_get_form: _Retune | None = None,
    send_patron: bool = True,
) -> _Probe:
    """An update of a visible patron's loan, over a ``patron`` field keyed by ``class_key``.

    The visible patron and the one its type hides are each named after the other's pk, so the
    key of one read as the other column names the hidden patron.
    """
    _publish(library_models.Patron, "id", hidden=str(_PK))
    _publish(library_models.Loan, "note")
    visible = library_models.Patron.objects.create(pk=_PK, name=str(_OTHER_PK))
    _ = library_models.Patron.objects.create(pk=_OTHER_PK, name=str(_PK))
    loan = library_models.Loan.objects.create(book=_book(), patron=visible, note="Original")
    loan_form = _relation_form(
        library_models.Loan,
        "patron",
        _choice(library_models.Patron, class_key),
        "note",
    )
    if in_init is not None:
        loan_form = _retuned_in_init(loan_form, in_init)
    hooks = {} if in_get_form is None else {"get_form": _retuned_in_get_form(in_get_form)}
    data: dict[str, object] = {"note": "Changed"}
    if send_patron:
        data["patronId"] = _PK
    return _write_mutation(loan_form, "update", hooks=hooks), data, loan


def _genres_update() -> _Probe:
    """A ``Book`` update whose bound ``genres``, rekeyed by name, would link a hidden genre."""
    _publish(library_models.Genre, "id", hidden=str(_PK))
    _publish(library_models.Book, "title")
    _ = library_models.Genre.objects.create(pk=_PK, name="Visible genre")
    _ = library_models.Genre.objects.create(pk=_OTHER_PK, name=str(_PK))
    genres = forms.ModelMultipleChoiceField(queryset=library_models.Genre.objects.all())
    book_form = _retuned_in_init(
        _relation_form(library_models.Book, "genres", genres, "title"),
        _set_key("genres", "name"),
    )
    return _write_mutation(book_form, "update"), {"title": "Changed", "genres": [_PK]}, _book()


def _pick_from_another_model() -> _Probe:
    """A plain form whose bound ``pick`` would hand ``perform_mutate`` a ``Branch``."""
    _publish(library_models.Patron, "id")
    _ = library_models.Patron.objects.create(pk=_PK, name="Picked patron")
    _ = library_models.Branch.objects.create(pk=_PK, name="Coincident branch")
    mutation = _pick_mutation(
        _choice(library_models.Patron),
        _set_queryset("pick", library_models.Branch.objects.all()),
    )
    return mutation, {"pickId": _PK}, None


def _key_refusal(
    field: str,
    bound: str,
    model_name: str,
    decoded: str,
) -> str:
    """The refusal of a ``Write`` whose bound ``field`` reads the ``bound`` column."""
    return (
        f"Write: the bound form's field '{field}' resolves its choice by {bound}, but the input "
        f"binds {model_name} rows by {decoded}. The to_field_name get_form or the form's "
        "__init__ sets must name the column get_form_fields() declares."
    )


def _model_refusal(
    mutation: str,
    field: str,
    bound: str,
    target: str,
) -> str:
    """The refusal of a ``mutation`` whose bound ``field`` is over ``bound`` rows."""
    return (
        f"{mutation}: the bound form's field '{field}' looks its choice up among {bound} rows, "
        f"but the input decodes '{field}' ids against {target}. The queryset get_form or the "
        "form's __init__ assigns must be over the model get_form_fields() declares."
    )


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("probe", "message"),
    [
        pytest.param(
            partial(_loan_update, in_init=_set_key("patron", "name")),
            _key_refusal("patron", "'name'", "Patron", "its primary key"),
            id="init-sets-key",
        ),
        pytest.param(
            partial(_loan_update, class_key="name", in_init=_set_key("patron", None)),
            _key_refusal("patron", "its primary key", "Patron", "'name'"),
            id="init-clears-key",
        ),
        pytest.param(
            partial(_loan_update, in_get_form=_set_key("patron", "name")),
            _key_refusal("patron", "'name'", "Patron", "its primary key"),
            id="get-form-sets-key",
        ),
        pytest.param(
            partial(_loan_update, in_init=_set_key("patron", "name"), send_patron=False),
            _key_refusal("patron", "'name'", "Patron", "its primary key"),
            id="omitted-relation",
        ),
        pytest.param(
            partial(_loan_update, in_init=_set_key("patron", "nickname")),
            _key_refusal(
                "patron",
                "a name that is no field of its model",
                "Patron",
                "its primary key",
            ),
            id="unknown-key",
        ),
        pytest.param(
            _genres_update,
            _key_refusal("genres", "'name'", "Genre", "its primary key"),
            id="many-to-many",
        ),
        pytest.param(
            _pick_from_another_model,
            _model_refusal("Pick", "pick", "Branch", "Patron"),
            id="plain-form-other-model",
        ),
    ],
)
def test_a_bound_choice_disagreeing_with_the_decoded_input_is_refused(
    probe: Callable[[], _Probe],
    message: str,
) -> None:
    """A bound choice field over another model or key column refuses the request, nothing written.

    The decode resolves the visible row and binds the key the class-level field reads off it.
    A bound field ``__init__`` or ``get_form`` rebuilt would look that key up under another
    column, where the hidden patron or genre carries it, or among another model's rows. The
    relation sent, omitted from an update (cleaned from the stored key), single or
    many-to-many is the same top-level error.
    """
    mutation, data, row = probe()
    before = _stored_tables()
    payload = _post_write(mutation, "__typename", data, row)
    assert payload == _refused(message)
    assert _stored_tables() == before


@pytest.mark.django_db
@pytest.mark.parametrize(
    (
        "target",
        "class_key",
        "retune",
        "picked",
    ),
    [
        pytest.param(
            library_models.Patron,
            None,
            _set_queryset("pick", library_models.Patron.objects.exclude(name="Other")),
            "Patron 901",
            id="same-model-queryset",
        ),
        pytest.param(
            library_models.Patron,
            None,
            _set_key("pick", "pk"),
            "Patron 901",
            id="pk-as-pk",
        ),
        pytest.param(
            library_models.Patron,
            None,
            _set_key("pick", "id"),
            "Patron 901",
            id="pk-as-id",
        ),
        pytest.param(
            library_models.MembershipCard,
            "patron",
            _set_key("pick", "patron_id"),
            "MembershipCard 901",
            id="attname",
        ),
        pytest.param(
            library_models.Branch,
            "name",
            _set_queryset("pick", library_models.ProxyBranch.objects.all()),
            "ProxyBranch 901",
            id="proxy-queryset",
        ),
        pytest.param(
            library_models.Venue,
            None,
            _set_queryset("pick", library_models.LendingDesk.objects.all()),
            "LendingDesk 901",
            id="multi-table-child-queryset",
        ),
    ],
)
def test_a_bound_choice_agreeing_with_the_decoded_input_hands_on_the_row_sent(
    target: type[models.Model],
    class_key: str | None,
    retune: _Retune,
    picked: str,
) -> None:
    """A bound field over the target or a subclass, by the same key column, picks the row sent.

    A reassigned queryset over the same model, any spelling of the primary key, a column's
    name or attname, and a subclass of the target (a proxy, or a multi-table child whose
    primary key is its parent link) all resolve the row the decode admitted.
    """
    _publish(target, "id")
    for pk, name in ((_PK, "Sent"), (_OTHER_PK, "Other")):
        _ = library_models.Patron.objects.create(pk=pk, name=name)
        _ = library_models.Branch.objects.create(pk=pk, name=name)
        _ = library_models.LendingDesk.objects.create(pk=pk, name=name)
    # Each card is held by the patron the other card's pk names.
    for pk, patron_pk in ((_PK, _OTHER_PK), (_OTHER_PK, _PK)):
        _ = library_models.MembershipCard.objects.create(
            pk=pk,
            patron_id=patron_pk,
            barcode=f"Card {pk}",
        )
    mutation = _pick_mutation(_choice(target, class_key), retune)
    payload = _post_write(mutation, "ok", {"pickId": _PK})
    assert payload == {"data": {"write": {"ok": True, "errors": []}}}
    assert stored_rows(library_models.Series, "title") == [(picked,)]


@pytest.mark.django_db
def test_a_bound_choice_with_no_queryset_is_left_to_the_forms_validation() -> None:
    """A bound choice field with no queryset looks nothing up, so the form decides.

    ``get_form`` clears the bound ``patron`` field's queryset: there is no model to compare,
    and the form refuses the cleared relation as required, with nothing written.
    """
    mutation, _, loan = _loan_update(in_get_form=_set_queryset("patron", None))
    before = _stored_tables()
    payload = _post_write(mutation, "result { note }", {"patronId": None}, loan)
    error = {
        "field": "patronId",
        "messages": ["This field is required."],
        "codes": ["required"],
        "path": ["patronId"],
    }
    assert payload == {"data": {"write": {"result": None, "errors": [error]}}}
    assert _stored_tables() == before


# ---------------------------------------------------------------------------
# A class-level model-choice field and the model its relation column names
# ---------------------------------------------------------------------------


def _ticket_write(target: type[models.Model]) -> type[DjangoModelFormMutation]:
    """A ``RepairTicket`` create whose class-level ``venue`` is over ``target`` rows."""
    return _write_mutation(
        _relation_form(library_models.RepairTicket, "venue", _choice(target), "code"),
    )


#: Puts the ``Venue`` queryset on a bound ``venue`` field whose class-level one is over ``Patron``.
_ASSIGN_VENUES = _set_queryset("venue", library_models.Venue.objects.all())


def _init_assigned_write() -> type[DjangoModelFormMutation]:
    patrons = _choice(library_models.Patron)
    ticket_form = _relation_form(library_models.RepairTicket, "venue", patrons, "code")
    return _write_mutation(_retuned_in_init(ticket_form, _ASSIGN_VENUES))


def _order_fields_assigned_write() -> type[DjangoModelFormMutation]:
    """``order_fields``, which Django's ``__init__`` calls, assigns the ``Venue`` queryset."""

    class RepairTicketForm(forms.ModelForm[models.Model]):
        venue = _choice(library_models.Patron)

        class Meta:
            model = library_models.RepairTicket
            fields = ("code", "venue")

        @override
        def order_fields(self, field_order: Iterable[str] | None) -> None:
            super().order_fields(field_order)
            _ASSIGN_VENUES(self)

    return _write_mutation(RepairTicketForm)


def _get_form_assigned_write() -> type[DjangoModelFormMutation]:
    patrons = _choice(library_models.Patron)
    return _write_mutation(
        _relation_form(library_models.RepairTicket, "venue", patrons, "code"),
        hooks={"get_form": _retuned_in_get_form(_ASSIGN_VENUES)},
    )


def _hook_basis_write() -> type[DjangoModelFormMutation]:
    """``get_form_fields`` returns a ``Patron`` field; the form binds its own ``Venue`` field."""

    def get_form_fields(_cls: type[DjangoModelFormMutation]) -> dict[str, forms.Field]:
        return {"code": forms.CharField(), "venue": _choice(library_models.Patron)}

    venues = _choice(library_models.Venue)
    return _write_mutation(
        _relation_form(library_models.RepairTicket, "venue", venues, "code"),
        hooks={"get_form_fields": classmethod(get_form_fields)},
    )


def _proxy_choice_write() -> type[DjangoModelFormMutation]:
    branches = _choice(library_models.ProxyBranch)
    return _write_mutation(_relation_form(library_models.Shelf, "branch", branches, "code"))


@pytest.mark.django_db
@pytest.mark.parametrize(
    (
        "declare",
        "row_model",
        "relation",
        "target",
    ),
    [
        pytest.param(
            partial(_ticket_write, library_models.Venue),
            library_models.RepairTicket,
            "venue",
            library_models.Venue,
            id="same-model",
        ),
        pytest.param(
            partial(_ticket_write, library_models.LendingDesk),
            library_models.RepairTicket,
            "venue",
            library_models.LendingDesk,
            id="multi-table-child",
        ),
        pytest.param(
            _proxy_choice_write,
            library_models.Shelf,
            "branch",
            library_models.Branch,
            id="proxy",
        ),
        pytest.param(
            _init_assigned_write,
            library_models.RepairTicket,
            "venue",
            library_models.Venue,
            id="init-assigns-the-target-queryset",
        ),
        pytest.param(
            _order_fields_assigned_write,
            library_models.RepairTicket,
            "venue",
            library_models.Venue,
            id="order-fields-assigns-the-target-queryset",
        ),
        pytest.param(
            _get_form_assigned_write,
            library_models.RepairTicket,
            "venue",
            library_models.Venue,
            id="get-form-assigns-the-target-queryset",
        ),
        pytest.param(
            _hook_basis_write,
            library_models.RepairTicket,
            "venue",
            library_models.Venue,
            id="get-form-fields-basis-over-another-model",
        ),
    ],
)
def test_a_choice_field_the_bound_form_looks_up_among_the_targets_rows_writes_the_link(
    declare: Callable[[], type[DjangoModelFormMutation]],
    row_model: type[models.Model],
    relation: str,
    target: type[models.Model],
) -> None:
    """A create through a field the bound form looks up among the target's rows links the row.

    The class-level queryset is over the target, a multi-table child or a proxy of it; or over
    another model that the form's ``__init__``, its ``order_fields`` or the mutation's
    ``get_form`` replaces before the request reads it; or the ``get_form_fields`` basis is over
    another model while the form binds its own class-level field.
    """
    _publish(row_model, "code")
    _publish(library_models.Branch if relation == "branch" else library_models.Venue, "id")
    _ = target._base_manager.create(pk=_PK, name="Linked")
    _ = target._base_manager.create(pk=_OTHER_PK, name="Other")
    payload = _post_write(
        declare(),
        "result { code }",
        {"code": "New", f"{relation}Id": _PK},
    )
    assert payload == {"data": {"write": {"result": {"code": "New"}, "errors": []}}}
    assert stored_rows(row_model, "code", relation) == [("New", _PK)]


def _lead_ticket_write(fields: tuple[str, ...] | None = None) -> type[DjangoModelFormMutation]:
    """A ``Venue`` create whose optional ``lead_ticket`` looks its choice up among patrons."""
    field = forms.ModelChoiceField(queryset=library_models.Patron.objects.all(), required=False)
    return _write_mutation(
        _relation_form(library_models.Venue, "lead_ticket", field, "name"),
        fields=fields,
    )


def _sponsored_venues_write() -> type[DjangoModelFormMutation]:
    """A ``VenueSponsor`` create whose optional ``venues`` looks its choices up among patrons."""
    field = forms.ModelMultipleChoiceField(
        queryset=library_models.Patron.objects.all(),
        required=False,
    )
    return _write_mutation(_relation_form(library_models.VenueSponsor, "venues", field, "name"))


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("declare", "row_model", "relation"),
    [
        pytest.param(
            partial(_lead_ticket_write, ("name",)),
            library_models.Venue,
            "lead_ticket",
            id="create-narrows-the-field-out",
        ),
        pytest.param(
            _lead_ticket_write,
            library_models.Venue,
            "lead_ticket",
            id="create-omits-an-optional-field",
        ),
        pytest.param(
            _sponsored_venues_write,
            library_models.VenueSponsor,
            "venues",
            id="create-omits-an-optional-many-to-many",
        ),
    ],
)
def test_a_create_that_never_binds_a_choice_over_another_model_writes_the_row(
    declare: Callable[[], type[DjangoModelFormMutation]],
    row_model: type[models.Model],
    relation: str,
) -> None:
    """A create leaving out a choice field over another model writes its row with no link.

    The field is out of the input (``Meta.fields``), or optional and omitted, so the write
    never binds it. A create sending it is refused
    (``test_an_optional_choice_over_another_model_sent_by_a_create_is_refused``).
    """
    _publish(library_models.RepairTicket, "id")
    _publish(library_models.Venue, "name")
    _publish(library_models.VenueSponsor, "name")
    payload = _post_write(declare(), "result { name }", {"name": "New"})
    assert payload == {"data": {"write": {"result": {"name": "New"}, "errors": []}}}
    assert stored_rows(row_model, "name", relation) == [("New", None)]


@pytest.mark.django_db
def test_an_optional_choice_over_another_model_sent_by_a_create_is_refused() -> None:
    """An optional create field over another model builds, and a create sending it is refused.

    The build cannot know a create will send the optional field, so the request refuses the
    create that does, with nothing written.
    """
    _publish(library_models.RepairTicket, "id")
    _publish(library_models.Venue, "name")
    venue = library_models.Venue.objects.create(name="Kept venue")
    _ = library_models.RepairTicket.objects.create(pk=_PK, code="Kept ticket", venue=venue)
    _ = library_models.Patron.objects.create(pk=_PK, name="Coincident")
    before = _stored_tables()
    payload = _post_write(
        _lead_ticket_write(),
        "result { name }",
        {"name": "New", "leadTicketId": _PK},
    )
    assert payload == _refused(_model_refusal("Write", "lead_ticket", "Patron", "RepairTicket"))
    assert _stored_tables() == before


# ---------------------------------------------------------------------------
# The form's instance and the mutation's model
# ---------------------------------------------------------------------------


class _PlainNameForm(forms.Form):
    name = forms.CharField()


class _SwappingGenreForm(forms.ModelForm[models.Model]):
    """A ``Genre`` form whose ``save()`` writes a ``Patron`` and leaves it on ``instance``."""

    class Meta:
        model = library_models.Genre
        fields = ("name",)

    @override
    def save(self, commit: bool = True) -> models.Model:
        self.instance = library_models.Patron.objects.create(name=self.cleaned_data["name"])
        return self.instance


def _form_over(model_class: type[models.Model], field: str = "name") -> _BuildForm:
    """Build an unsaved ``model_class`` row's form over ``field``."""

    def build(data: dict[str, object], _instance: models.Model | None) -> forms.BaseForm:
        return forms.modelform_factory(model_class, fields=(field,))(data=data)

    return build


def _form_over_the_coincident(model_class: type[models.Model]) -> _BuildForm:
    """Build the form of the ``model_class`` row holding the located row's pk."""

    def build(data: dict[str, object], instance: models.Model | None) -> forms.BaseForm:
        located = require_instance(instance, models.Model)
        coincident = model_class._base_manager.get(pk=pk_of(located))
        return forms.modelform_factory(model_class, fields=("name",))(
            data=data,
            instance=coincident,
        )

    return build


def _patron_form_on_the_located_row(
    data: dict[str, object],
    instance: models.Model | None,
) -> forms.BaseForm:
    # A ``Patron`` form handed the located genre: its instance, the table it writes, is a genre.
    patron_form = forms.modelform_factory(library_models.Patron, fields=("name",))
    return call_forwarded(patron_form, (), {"data": data, "instance": instance})


def _plain_name_form(data: dict[str, object], _instance: models.Model | None) -> forms.BaseForm:
    return _PlainNameForm(data=data)


def _swapping_genre_form(
    data: dict[str, object],
    _instance: models.Model | None,
) -> forms.BaseForm:
    return _SwappingGenreForm(data=data)


def _lazy_genre_form(data: dict[str, object], _instance: models.Model | None) -> forms.BaseForm:
    # Evaluated, the proxy would be a ``Genre`` row the backing check admits.
    form = forms.modelform_factory(library_models.Genre, fields=("name",))(data=data)
    vars(form)["instance"] = SimpleLazyObject(library_models.Genre)
    return form


def _name_write(
    backing: type[models.Model],
    operation: str,
    build_form: _BuildForm,
) -> type[DjangoModelFormMutation]:
    """A ``Write`` of ``backing``'s ``name`` whose ``get_form`` returns ``build_form``'s form."""
    _publish(backing, "name")

    def get_form(
        _self: object,
        _info: object,
        *,
        data: dict[str, object],
        files: dict[str, object],
        instance: models.Model | None = None,
    ) -> forms.BaseForm:
        del files
        return build_form(data, instance)

    form_class = forms.modelform_factory(backing, fields=("name",))
    return _write_mutation(form_class, operation, hooks={"get_form": get_form})


def _located_row(backing: type[models.Model], operation: str) -> models.Model | None:
    """The ``Original`` row an update locates, a create locating none."""
    if operation == "create":
        return None
    return backing._base_manager.create(pk=_PK, name="Original")


def _instance_refusal(held: str, model_name: str) -> str:
    """The refusal of a ``Write`` over ``model_name`` whose ``get_form`` returned ``held``."""
    return (
        f"Write: get_form() returned {held}, not a {model_name} instance; the form's "
        f"instance must be a {model_name} row (or a subclass's): a ModelForm over "
        f"{model_name}, given the located row on update, or its save would write another table."
    )


@pytest.mark.django_db
def test_a_create_through_a_form_over_another_model_with_a_coincident_pk_is_refused() -> None:
    """A ``Genre`` create whose ``get_form`` builds a ``Patron`` form writes no ``Patron``.

    The new patron would take the pk the genre already holds, so the re-fetch would answer
    success with that genre's data while the patron row commits.
    """
    anchor = library_models.Patron.objects.create(name="Anchor")
    assert anchor.pk is not None
    _ = library_models.Genre.objects.create(pk=anchor.pk + 1, name="Coincident")
    write = _name_write(library_models.Genre, "create", _form_over(library_models.Patron))
    before = _stored_tables()
    payload = _post_write(write, "result { name }", {"name": "New"})
    assert payload == _refused(_instance_refusal("a form whose instance is a Patron", "Genre"))
    assert _stored_tables() == before


@pytest.mark.django_db
@pytest.mark.parametrize(
    (
        "backing",
        "operation",
        "build_form",
        "held",
    ),
    [
        pytest.param(
            library_models.Genre,
            "update",
            _form_over_the_coincident(library_models.Patron),
            "a form whose instance is a Patron",
            id="update-coincident-pk",
        ),
        pytest.param(
            library_models.Genre,
            "create",
            _plain_name_form,
            "a form with no instance",
            id="plain-form",
        ),
        pytest.param(
            library_models.LendingDesk,
            "update",
            _form_over_the_coincident(library_models.Venue),
            "a form whose instance is a Venue",
            id="mti-parent-form",
        ),
        pytest.param(
            library_models.ProxyBranch,
            "create",
            _form_over(library_models.Branch),
            "a form whose instance is a Branch",
            id="concrete-base-form",
        ),
        pytest.param(
            library_models.ProxyBranch,
            "create",
            _form_over(library_models.VisibleBranch),
            "a form whose instance is a VisibleBranch",
            id="sibling-proxy-form",
        ),
        pytest.param(
            library_models.Genre,
            "create",
            _form_over(glossary_models.GlossaryAlias, "label"),
            "a form whose instance is a GlossaryAlias",
            id="unsaved-instance-str-reads-a-relation",
        ),
        pytest.param(
            library_models.Genre,
            "create",
            _lazy_genre_form,
            "a form whose instance is a SimpleLazyObject",
            id="lazy-instance",
        ),
    ],
)
def test_a_form_whose_instance_is_no_row_of_the_model_is_refused(
    backing: type[models.Model],
    operation: str,
    build_form: _BuildForm,
    held: str,
) -> None:
    """A form whose instance is no row of the mutation's model refuses the request.

    The save writes the instance's table: a ``Patron`` form over the located genre's pk
    would rename that patron and answer success, a plain ``Form`` has no row at all, an
    MTI parent's form writes only the parent table, and a concrete base's or a sibling
    proxy's form under a proxy-backed mutation writes a row the mutation's model is not. The
    message names the instance's class, never the row: an unsaved ``GlossaryAlias``'s
    ``__str__`` reads a ``term`` it does not hold yet. No table changes.
    """
    row = _located_row(backing, operation)
    _ = library_models.Patron.objects.create(pk=_PK, name="Coincident")
    write = _name_write(backing, operation, build_form)
    before = _stored_tables()
    payload = _post_write(write, "result { name }", {"name": "New"}, row)
    assert payload == _refused(_instance_refusal(held, backing.__name__))
    assert _stored_tables() == before


@pytest.mark.django_db
def test_a_save_that_swaps_the_form_instance_rolls_its_write_back() -> None:
    """A ``save()`` leaving another model's row on ``form.instance`` is refused after it.

    The form is over ``Genre``, so it is admitted before validation; its ``save()`` writes a
    ``Patron`` and leaves it as the instance, and that patron rolls back with the request.
    """
    write = _name_write(library_models.Genre, "create", _swapping_genre_form)
    before = _stored_tables()
    payload = _post_write(write, "result { name }", {"name": "New"})
    assert payload == _refused(
        "Write: the form's save() left its instance a Patron, not a Genre instance; the save "
        "must write the mutation's model (or a subclass) and leave the written row on "
        "form.instance.",
    )
    assert _stored_tables() == before


@pytest.mark.django_db
@pytest.mark.parametrize(
    (
        "backing",
        "operation",
        "build_form",
        "written",
    ),
    [
        pytest.param(
            library_models.Venue,
            "create",
            _form_over(library_models.LendingDesk),
            library_models.LendingDesk,
            id="mti-child-form",
        ),
        pytest.param(
            library_models.Branch,
            "create",
            _form_over(library_models.ProxyBranch),
            library_models.ProxyBranch,
            id="proxy-subclass-form",
        ),
        pytest.param(
            library_models.Genre,
            "update",
            _patron_form_on_the_located_row,
            library_models.Genre,
            id="other-model-form-on-the-located-row",
        ),
    ],
)
def test_a_form_whose_instance_is_a_row_of_the_model_writes_it(
    backing: type[models.Model],
    operation: str,
    build_form: _BuildForm,
    written: type[models.Model],
) -> None:
    """A form whose instance is a row of the mutation's model, or a subclass's, writes.

    An MTI child's form under a parent-backed mutation and a proxy subclass's form under
    its concrete model write rows of the mutation's model; a ``Patron`` form handed the
    located genre writes the genre, so the rule reads the instance, never the form's
    ``Meta.model``, and the patron holding that genre's pk is kept.
    """
    row = _located_row(backing, operation)
    _ = library_models.Patron.objects.create(pk=_PK, name="Coincident")
    write = _name_write(backing, operation, build_form)
    payload = _post_write(write, "result { name }", {"name": "New"}, row)
    assert payload == {"data": {"write": {"result": {"name": "New"}, "errors": []}}}
    assert stored_rows(written, "name") == [("New",)]
    assert stored_rows(library_models.Patron, "name") == [("Coincident",)]
