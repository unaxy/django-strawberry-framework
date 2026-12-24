"""Live HTTP tests for what consumer hooks and overrides do to a model form's write.

Each row is posted to this module's own mount over a table the test makes, through a
``ModelForm`` and a ``DjangoModelFormMutation`` (``form_rows.py``): no fakeshop form declares
these hooks.

- A value the database cannot store is its field's ``invalid`` error whatever overrides the
  model or the form declares. A model's own ``clean_fields``, ``validate_unique`` and
  ``validate_constraints`` each run once, the refused column in the ``exclude`` they are
  handed; a ``validate_unique`` a ``get_form`` hook sets on the instance runs and stays set; a
  form ``clean()`` skipping ``super().clean()`` still refuses; a refused column the form
  declares no field for is answered under its own name; and one a ``clean_<field>`` sets is
  answered beside the form's own errors. An exception a form ``clean()`` raises propagates.
- A field an update omits is disabled for that request alone, so Django cleans the stored
  value: the form's and the model's ``clean()`` and the uniqueness check read it, and
  ``changed_data`` leaves it out. An ``initial`` a hook sets, or a value it binds under any
  key the field's widget reads, is the consumer's and is written, a file field's upload and
  clear key included; a key a sent field fills, or one the field's name merely prefixes, is
  not. A field object a ``get_form`` hook shares between requests is enabled again however
  the write ends, one the consumer disabled stays disabled, and one object under two names is
  a ``ConfigurationError``.
- Under a form prefix, a consumer's own ``add_prefix`` included, the data and the files a hook
  binds are each re-keyed on their own, only while they hold no prefixed key; a key no field
  names stays as bound, and a mapping the hook keeps is never changed.
"""

from __future__ import annotations

import datetime
import json
from collections.abc import Callable, Collection, Mapping
from pathlib import Path
from typing import TYPE_CHECKING
from urllib.parse import urlencode

import pytest
from django import forms
from django.core.exceptions import NON_FIELD_ERRORS, ValidationError
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import connection, models
from django.http import QueryDict
from django.test import override_settings
from django.utils.datastructures import MultiValueDict
from form_rows import WRITTEN, FormRowMount, row_form, row_model, row_schema, stored_rows
from graphql_client import JSONObject
from typing_extensions import Never, override

from django_strawberry_framework import DjangoModelFormMutation
from django_strawberry_framework.utils._narrowing import (
    dict_of,
    pk_of,
    read_attr,
    require_instance,
)
from django_strawberry_framework.utils.typing import call_forwarded, object_result
from tests._idioms import model_tables, with_null

if TYPE_CHECKING:
    import strawberry

pytestmark = [pytest.mark.usefixtures("private_registry"), pytest.mark.django_db(transaction=True)]

_MOUNT = FormRowMount(
    __name__,
    "graphql-form-hooks/",
    async_route="graphql-form-hooks-async/",
)
urlpatterns = _MOUNT.urlpatterns

_UPDATE = (
    "mutation($id: ID!, $data: RowFormPartialInput!) { write(id: $id, data: $data) "
    "{ result { title } errors { field messages codes path } } }"
)


def _updates(
    model_class: type[models.Model],
    form_class: type[forms.BaseForm],
    *sent: Mapping[str, object],
    stored: Mapping[str, object],
    hooks: Mapping[str, object] | None = None,
    transport: str = "sync",
) -> list[JSONObject]:
    """Update one row titled ``Old`` and holding ``stored`` by each of ``sent``, on one schema."""
    row = model_class._base_manager.create(title="Old", **stored)
    schema = row_schema(model_class, form_class, "update", hooks or {})
    return [
        _MOUNT.post_over(transport, schema, _UPDATE, {"id": str(pk_of(row)), "data": data})
        for data in sent
    ]


def _written(title: str) -> dict[str, object]:
    """The payload of a write whose row is titled ``title``."""
    return {"data": {"write": {"result": {"title": title}, "errors": []}}}


def _error(field: str, message: str, *codes: str) -> dict[str, object]:
    """One ``FieldError`` of ``field``."""
    path = [] if field == NON_FIELD_ERRORS else [field]
    return {
        "field": field,
        "messages": [message],
        "codes": list(codes),
        "path": path,
    }


def _refused(*errors: dict[str, object]) -> dict[str, object]:
    """The payload of a write refused with ``errors``."""
    return {"data": {"write": {"result": None, "errors": list(errors)}}}


def _raised(message: str) -> dict[str, object]:
    """The response of an update whose exception, reading ``message``, reached the top level."""
    location = {"line": 1, "column": _UPDATE.index("write(") + 1}
    error = {"message": message, "locations": [location], "path": ["write"]}
    return {"data": None, "errors": [error]}


def _binding_hook(
    edit: Callable[[dict[str, object], dict[str, object]], Mapping[str, object]],
) -> dict[str, object]:
    """A ``get_form_kwargs`` adding what ``edit`` answers for the decoded data and files."""

    def get_form_kwargs(
        self: DjangoModelFormMutation,
        info: strawberry.Info[object, object],
        *,
        data: dict[str, object],
        files: dict[str, object],
        instance: models.Model | None = None,
    ) -> dict[str, object]:
        kwargs = DjangoModelFormMutation.get_form_kwargs(
            self,
            info,
            data=data,
            files=files,
            instance=instance,
        )
        return {**kwargs, **edit(data, files)}

    return {"get_form_kwargs": get_form_kwargs}


def _kwargs_hook(
    edit: Callable[[dict[str, object]], Mapping[str, object]],
) -> dict[str, object]:
    """A ``get_form_kwargs`` adding what ``edit`` answers for the decoded data."""
    return _binding_hook(lambda data, _files: edit(data))


def _form_hook(edit: Callable[[forms.BaseForm], object]) -> dict[str, object]:
    """A ``get_form`` handing the form it built to ``edit``."""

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
        _ = edit(form)
        return form

    return {"get_form": get_form}


def _form_meta(model_class: type[models.Model], **options: object) -> type:
    """A ``ModelForm``'s ``Meta`` over ``model_class`` with ``options``."""
    return type("Meta", (), {"model": model_class, **options})


# ---------------------------------------------------------------------------
# Validation overrides over a value the database cannot store
# ---------------------------------------------------------------------------

_SQLITE = pytest.mark.skipif(
    connection.vendor != "sqlite",
    reason="SQLite cannot store an aware time",
)
_AWARE = datetime.time(9, 30, tzinfo=datetime.timezone.utc)
_UNSTORABLE = _refused(
    _error("opened", "Enter a value the database can represent.", "invalid"),
)

#: The model validation methods a ``ModelForm`` reaches on every supported Django.
_CHECKS: dict[str, Callable[..., object]] = {
    "clean_fields": models.Model.clean_fields,
    "validate_unique": models.Model.validate_unique,
    "validate_constraints": models.Model.validate_constraints,
}


def _counted_row(
    calls: dict[str, list[bool]],
    clean: Callable[[models.Model], None] = models.Model.clean,
) -> type[models.Model]:
    """A row with a unique ``opened`` whose own validation methods record each call.

    ``calls`` holds, per method, whether each call's ``exclude`` named ``opened``.
    """

    def recorded(name: str, check: Callable[..., object]) -> Callable[..., None]:
        def run(self: models.Model, exclude: Collection[str] | None = None) -> None:
            calls.setdefault(name, []).append("opened" in (exclude or ()))
            _ = check(self, exclude=exclude)

        return run

    checks = {name: recorded(name, check) for name, check in _CHECKS.items()}
    return row_model(
        opened=models.TimeField(unique=True),
        clean=clean,
        clean_fields=checks["clean_fields"],
        validate_unique=checks["validate_unique"],
        validate_constraints=checks["validate_constraints"],
    )


@_SQLITE
def test_model_validation_overrides_run_once_with_the_refused_column_excluded() -> None:
    """A model's own ``clean_fields``, ``validate_unique`` and ``validate_constraints`` run once.

    No consumer override is skipped when a value is refused: each is handed an ``exclude``
    naming ``opened``, so neither ``clean_fields()`` converts it nor ``validate_unique()``
    binds it, and its ``invalid`` error is the answer. A stored value runs each once with
    ``opened`` validated (``test_model_validation_overrides_run_once_over_a_stored_value``).
    """
    calls: dict[str, list[bool]] = {}
    model_class = _counted_row(calls)
    with model_tables(model_class):
        payload = _MOUNT.create_row(
            model_class,
            row_form(model_class),
            "sync",
            {"title": "New", "opened": "09:30:00+02:00"},
        )
        assert payload == _UNSTORABLE
        assert stored_rows(model_class, "title") == []
    assert calls == {name: [True] for name in _CHECKS}


def test_model_validation_overrides_run_once_over_a_stored_value() -> None:
    """Each model validation override runs once over a stored value, ``opened`` not excluded."""
    calls: dict[str, list[bool]] = {}
    model_class = _counted_row(calls)
    with model_tables(model_class):
        payload = _MOUNT.create_row(
            model_class,
            row_form(model_class),
            "sync",
            {"title": "New", "opened": "09:30:00"},
        )
        assert payload == WRITTEN
        assert stored_rows(model_class, "title", "opened") == [("New", datetime.time(9, 30))]
    assert calls == {name: [False] for name in _CHECKS}


class _OwnUniqueCheck:
    """A ``get_form`` hook setting its own ``validate_unique`` on the form's instance."""

    def __init__(self) -> None:
        #: Whether each call's ``exclude`` named ``opened``.
        self.calls: list[bool] = []
        self.instances: list[models.Model] = []
        self.hooks = _form_hook(self.install)

    def check(self, exclude: Collection[str] | None = None) -> None:
        """Record the call; no uniqueness query runs."""
        self.calls.append("opened" in (exclude or ()))

    def install(self, form: forms.BaseForm) -> None:
        """Set :meth:`check` as the instance's ``validate_unique``."""
        instance = require_instance(read_attr(form, "instance"), models.Model)
        vars(instance)["validate_unique"] = self.check
        self.instances.append(instance)

    def methods_set(self) -> dict[str, object]:
        """The validation methods the one form's instance holds as its own attributes."""
        [instance] = self.instances
        return {name: vars(instance)[name] for name in _CHECKS if name in vars(instance)}


def test_a_validate_unique_a_get_form_hook_sets_runs_and_is_kept_over_a_stored_value() -> None:
    """A ``validate_unique`` a ``get_form`` hook sets on the instance runs once and stays set.

    It replaces the model's own, is handed an ``exclude`` without ``opened``, and is the only
    validation method left on the instance; the row is written.
    """
    calls: dict[str, list[bool]] = {}
    own = _OwnUniqueCheck()
    model_class = _counted_row(calls)
    with model_tables(model_class):
        payload = _MOUNT.create_row(
            model_class,
            row_form(model_class),
            "sync",
            {"title": "New", "opened": "09:30:00"},
            own.hooks,
        )
        assert payload == WRITTEN
        assert stored_rows(model_class, "title", "opened") == [("New", datetime.time(9, 30))]
    assert own.calls == [False]
    assert "validate_unique" not in calls
    assert own.methods_set() == {"validate_unique": own.check}


@_SQLITE
def test_a_validate_unique_a_get_form_hook_sets_on_the_instance_runs_and_is_kept() -> None:
    """A hook's own ``validate_unique`` runs once with a refused ``opened`` excluded, and stays.

    ``opened`` reaches that ``exclude`` two ways in series
    (``_unstorable_values_kept_from_checks``): as the form error Django's validation
    exclusions leave out, and as a refused column the shadowed check adds. Over a stored
    value it runs with ``opened`` validated
    (``test_a_validate_unique_a_get_form_hook_sets_runs_and_is_kept_over_a_stored_value``).
    """
    calls: dict[str, list[bool]] = {}
    own = _OwnUniqueCheck()
    model_class = _counted_row(calls)
    with model_tables(model_class):
        payload = _MOUNT.create_row(
            model_class,
            row_form(model_class),
            "sync",
            {"title": "New", "opened": "09:30:00+02:00"},
            own.hooks,
        )
        assert payload == _UNSTORABLE
        assert stored_rows(model_class, "title") == []
    assert own.calls == [True]
    assert "validate_unique" not in calls
    assert own.methods_set() == {"validate_unique": own.check}


def _clean_without_super(form: forms.BaseForm) -> dict[str, object]:
    """A form ``clean()`` skipping ``super().clean()``: ``ModelForm`` checks no uniqueness."""
    return form.cleaned_data


def _set_aware_opened(row: models.Model) -> None:
    """A model ``clean()`` setting a time SQLite cannot store."""
    vars(row)["opened"] = _AWARE


@_SQLITE
@pytest.mark.parametrize(
    ("sent", "clean"),
    [
        pytest.param("09:30:00+02:00", models.Model.clean, id="sent"),
        pytest.param("09:30:00", _set_aware_opened, id="model-clean-sets-it"),
    ],
)
def test_a_form_clean_skipping_super_still_refuses_the_unstorable_value(
    sent: str,
    clean: Callable[[models.Model], None],
) -> None:
    """A form ``clean()`` skipping ``super().clean()`` runs no uniqueness check, yet refuses.

    ``ModelForm`` then calls no ``validate_unique()`` (nor, on Django 6,
    ``validate_constraints()``). An aware time sent is refused before ``clean_fields()``
    converts it; one a model ``clean()`` sets after ``clean_fields()`` ran is refused by the
    check after ``is_valid()``.
    """
    calls: dict[str, list[bool]] = {}
    model_class = _counted_row(calls, clean)
    with model_tables(model_class):
        payload = _MOUNT.create_row(
            model_class,
            row_form(model_class, clean=_clean_without_super),
            "sync",
            {"title": "New", "opened": sent},
        )
        assert payload == _UNSTORABLE
        assert stored_rows(model_class, "title") == []
    assert "validate_unique" not in calls


def _clean_setting_opened(form: forms.ModelForm[models.Model]) -> None:
    """A form ``clean()`` setting ``opened``, a column the form declares no field for."""
    _ = forms.ModelForm[models.Model].clean(form)
    form.cleaned_data["opened"] = _AWARE
    vars(form.instance)["opened"] = _AWARE


def _validate_unique_over_every_column(form: forms.ModelForm[models.Model]) -> None:
    """A form ``validate_unique()`` checking the instance with no ``exclude``."""
    try:
        form.instance.validate_unique()
    except ValidationError as error:
        form.add_error(None, error)


@_SQLITE
def test_a_refused_column_without_a_form_field_is_answered_after_is_valid() -> None:
    """A refused column the form declares no field for is excluded, then answered by its name.

    The form's ``validate_unique()`` checks the instance with no ``exclude``: ``opened`` joins
    the ``exclude`` the check runs with, never added as a form error (the form has no field to
    carry it), and the check after ``is_valid()`` answers its ``invalid`` error.
    """
    calls: dict[str, list[bool]] = {}
    model_class = _counted_row(calls)
    form_class = row_form(
        model_class,
        Meta=_form_meta(model_class, fields=("title",)),
        clean=_clean_setting_opened,
        validate_unique=_validate_unique_over_every_column,
    )
    with model_tables(model_class):
        payload = _MOUNT.create_row(model_class, form_class, "sync", {"title": "New"})
        assert payload == _UNSTORABLE
        assert stored_rows(model_class, "title") == []
    assert calls["validate_unique"] == [True]


#: Midnight UTC of ``0001-01-01``, whose date under ``America/New_York`` falls in year 0.
_YEAR_ONE = datetime.datetime(1, 1, 1, tzinfo=datetime.timezone.utc)


def _clean_to_year_one(_form: forms.BaseForm) -> datetime.datetime:
    """A ``clean_day`` answering an instant the date column cannot store."""
    return _YEAR_ONE


def _refuse_the_title(_form: forms.BaseForm) -> Never:
    """A ``clean_title`` refusing every title."""
    raise ValidationError("Refused by clean_title().", code="refused")


def test_an_unstorable_date_a_clean_method_sets_is_refused_beside_the_forms_errors() -> None:
    """A ``clean_day`` value the date column cannot store is refused before it is converted.

    ``DateField.to_python`` would raise ``OverflowError`` for it inside ``_post_clean``. The
    ``title`` error collected before it and ``day``'s ``invalid`` error are answered together,
    and nothing is written.
    """
    model_class = row_model(day=models.DateField())
    form_class = row_form(
        model_class,
        clean_title=_refuse_the_title,
        clean_day=_clean_to_year_one,
    )
    with model_tables(model_class), override_settings(TIME_ZONE="America/New_York"):
        payload = _MOUNT.create_row(
            model_class,
            form_class,
            "sync",
            {"title": "New", "day": "0001-01-01"},
        )
        assert payload == _refused(
            _error("title", "Refused by clean_title().", "refused"),
            _error("day", "Enter a value the database can represent.", "invalid"),
        )
        assert stored_rows(model_class, "title") == []


def _overflow(_form: forms.BaseForm) -> Never:
    """A form ``clean()`` raising an ``OverflowError`` that names no column."""
    raise OverflowError("The form's own arithmetic overflowed.")


def _fail_holding_year_one(form: forms.ModelForm[models.Model]) -> Never:
    """A form ``clean()`` raising while the instance holds a value the database refuses."""
    vars(form.instance)["day"] = _YEAR_ONE
    raise ValueError("The form's own check failed.")


@pytest.mark.parametrize(
    ("attrs", "message"),
    [
        pytest.param(
            {"clean": _overflow},
            "The form's own arithmetic overflowed.",
            id="own-overflow",
        ),
        pytest.param(
            {"clean": _fail_holding_year_one, "clean_day": _clean_to_year_one},
            "The form's own check failed.",
            id="beside-an-unstorable-day",
        ),
    ],
)
def test_an_exception_a_form_clean_raises_reaches_the_client_as_raised(
    attrs: dict[str, object],
    message: str,
) -> None:
    """An exception a form ``clean()`` raises is the application's, never a column's error.

    So it is while the instance holds a value its column cannot store. Nothing is written.
    """
    model_class = row_model(day=models.DateField())
    stored = datetime.date(2020, 1, 2)
    with model_tables(model_class), override_settings(TIME_ZONE="America/New_York"):
        [payload] = _updates(
            model_class,
            row_form(model_class, **attrs),
            {"title": "New", "day": "2021-06-15"},
            stored={"day": stored},
        )
        assert payload == _raised(message)
        assert stored_rows(model_class, "title", "day") == [("Old", stored)]


# ---------------------------------------------------------------------------
# A value a hook gives a field the update omits
# ---------------------------------------------------------------------------


def test_update_writes_a_consumer_initial_for_an_omitted_field() -> None:
    """A ``get_form_kwargs`` ``initial=`` for an omitted field is cleaned and written.

    The omitted field is disabled, so Django cleans its initial: the consumer's value, which
    replaces the stored one ``ModelForm`` reads off the row.
    """
    model_class = row_model(note=models.TextField(blank=True))
    with model_tables(model_class):
        [payload] = _updates(
            model_class,
            row_form(model_class),
            {"title": "New"},
            stored={"note": "stored"},
            hooks=_kwargs_hook(lambda _data: {"initial": {"note": "from-initial"}}),
        )
        assert payload == WRITTEN
        assert stored_rows(model_class, "title", "note") == [("New", "from-initial")]


@pytest.mark.parametrize("transport", ["sync", "async"])
@pytest.mark.parametrize(
    (
        "column",
        "form_field",
        "parts",
        "stored",
        "written",
    ),
    [
        pytest.param(
            models.DateTimeField(null=True, blank=True),
            forms.SplitDateTimeField(required=False),
            {"value_0": "2026-01-02", "value_1": "03:04:05"},
            datetime.datetime(2020, 1, 2, 3, 4, 5, tzinfo=datetime.timezone.utc),
            datetime.datetime(2026, 1, 2, 3, 4, 5, tzinfo=datetime.timezone.utc),
            id="split-datetime",
        ),
        pytest.param(
            models.DateField(null=True, blank=True),
            forms.DateField(required=False, widget=forms.SelectDateWidget),
            {"value_year": "2026", "value_month": "1", "value_day": "2"},
            datetime.date(2020, 5, 6),
            datetime.date(2026, 1, 2),
            id="select-date",
        ),
    ],
)
def test_update_writes_the_parts_a_hook_binds_for_an_omitted_field(
    column: models.Field[Never, object],
    form_field: forms.Field,
    parts: dict[str, object],
    stored: object,
    written: object,
    transport: str,
) -> None:
    """A value a hook binds under an omitted field's widget part keys is cleaned and written.

    The field is disabled only where the bound form holds nothing under any key it reads
    (``_binds_nothing``), so parts under a ``SplitDateTimeWidget``'s or ``SelectDateWidget``'s
    own keys are the consumer's value and replace the stored one.
    """
    model_class = row_model(value=column)
    with model_tables(model_class):
        [payload] = _updates(
            model_class,
            row_form(model_class, value=form_field),
            {"title": "New"},
            stored={"value": stored},
            hooks=_kwargs_hook(lambda data: {"data": {**data, **parts}}),
            transport=transport,
        )
        assert payload == WRITTEN
        assert stored_rows(model_class, "title", "value") == [("New", written)]


def test_update_writes_a_prefixed_key_a_hook_binds_for_an_omitted_field() -> None:
    """A hook binding ``p-value`` on a form prefixed ``p`` binds the omitted ``value``: written."""
    model_class = row_model(value=models.TextField())
    with model_tables(model_class):
        [payload] = _updates(
            model_class,
            row_form(model_class, prefix="p"),
            {"title": "New"},
            stored={"value": "stored"},
            hooks=_kwargs_hook(
                lambda data: {"data": {"p-title": data["title"], "p-value": "hooked"}},
            ),
        )
        assert payload == WRITTEN
        assert stored_rows(model_class, "title", "value") == [("New", "hooked")]


def test_update_omitting_a_field_beside_a_bound_one_its_name_prefixes_keeps_it() -> None:
    """A hook's ``value_extra`` is no value for the omitted ``value``: its key is not ``value``."""
    model_class = row_model(value=models.TextField())
    with model_tables(model_class):
        [payload] = _updates(
            model_class,
            row_form(model_class, value_extra=forms.CharField(required=False)),
            {"title": "New"},
            stored={"value": "kept"},
            hooks=_kwargs_hook(lambda data: {"data": {**data, "value_extra": "x"}}),
        )
        assert payload == WRITTEN
        assert stored_rows(model_class, "title", "value") == [("New", "kept")]


@pytest.mark.parametrize(
    ("hooks", "written"),
    [
        pytest.param(
            _binding_hook(lambda data, _files: {"data": {**data, "attachment-clear": "on"}}),
            "",
            id="clear-key",
        ),
        pytest.param(
            _binding_hook(
                lambda _data, files: {
                    "files": {**files, "attachment": SimpleUploadedFile("hooked.txt", b"x")},
                },
            ),
            "hooked.txt",
            id="upload",
        ),
    ],
)
def test_update_writes_what_a_hook_binds_for_an_omitted_file_field(
    tmp_path: Path,
    hooks: dict[str, object],
    written: str,
) -> None:
    """A clear key or an upload a hook binds for an omitted optional file field is written.

    ``ClearableFileInput`` reads ``<name>-clear`` from the data and the upload from the files.
    An omitted file field is never disabled, so it reads what the hook bound; with nothing
    bound the stored file is kept
    (``test_update_under_a_half_keyed_prefix_writes_the_title_and_keeps_the_file``).
    """
    model_class = row_model(attachment=models.FileField(blank=True))
    with model_tables(model_class), override_settings(MEDIA_ROOT=str(tmp_path)):
        [payload] = _updates(
            model_class,
            row_form(model_class),
            {"title": "New"},
            stored={"attachment": "stored.txt"},
            hooks=hooks,
        )
        assert payload == WRITTEN
        assert stored_rows(model_class, "title", "attachment") == [("New", written)]


@pytest.mark.parametrize("null", [True, False], ids=["nullable", "required"])
def test_update_omitting_a_field_whose_part_key_a_sent_field_fills_keeps_it(*, null: bool) -> None:
    """A key the input supplies for a sent field is never a hook's value for an omitted one.

    The omitted ``value`` reads ``value_year`` through its ``SelectDateWidget``, and the form
    declares a ``value_year`` field the input sends: ``value`` is still disabled and keeps
    its stored date, never refused as ``required`` nor cleared to ``NULL``.
    """
    stored = datetime.date(2020, 1, 2)
    model_class = row_model(value=with_null(models.DateField(blank=null), null))
    form_class = row_form(
        model_class,
        value=forms.DateField(
            required=not null,
            widget=forms.SelectDateWidget(years=range(2000, 2030)),
        ),
        value_year=forms.CharField(required=False),
    )
    with model_tables(model_class):
        [payload] = _updates(
            model_class,
            form_class,
            {"title": "New", "valueYear": "2001"},
            stored={"value": stored},
        )
        assert payload == WRITTEN
        assert stored_rows(model_class, "title", "value") == [("New", stored)]


def test_update_hook_binding_no_data_refuses_the_sent_field_and_keeps_the_omitted_one() -> None:
    """A ``get_form_kwargs`` binding ``data=None`` leaves the sent ``title`` unbound.

    Django binds the form through ``files``, so the sent ``title`` reads nothing and is its
    ``required`` error, while the omitted ``value`` is disabled, cleans its stored value and
    has no error of its own.
    """
    model_class = row_model(value=models.IntegerField())
    with model_tables(model_class):
        [payload] = _updates(
            model_class,
            row_form(model_class),
            {"title": "New"},
            stored={"value": 3},
            hooks=_kwargs_hook(lambda _data: {"data": None}),
        )
        assert payload == _refused(_error("title", "This field is required.", "required"))
        assert stored_rows(model_class, "title", "value") == [("Old", 3)]


# ---------------------------------------------------------------------------
# What cleans the stored value of a field the update omits
# ---------------------------------------------------------------------------


class _JsonTextField(forms.CharField):
    """A text field whose ``clean()`` reads JSON text."""

    @override
    def clean(self, value: object) -> object:
        """Parse the cleaned text."""
        return object_result(json.loads, object_result(super().clean, value))


def test_update_omitting_a_field_whose_clean_refuses_its_python_initial_raises() -> None:
    """A consumer field whose ``clean()`` cannot take its own Python initial raises.

    Django hands a disabled field's ``clean()`` the stored Python value, never its
    ``prepare_value`` text: the stored object's ``str()`` is no JSON, so ``json.loads``
    raises, the application's exception, at the top level.
    """
    model_class = row_model(value=models.JSONField(null=True, blank=True))
    with model_tables(model_class):
        [payload] = _updates(
            model_class,
            row_form(model_class, value=_JsonTextField(required=False)),
            {"title": "New"},
            stored={"value": {"k": "v"}},
        )
        assert payload == _raised(
            "Expecting property name enclosed in double quotes: line 1 column 2 (char 1)",
        )
        assert stored_rows(model_class, "title", "value") == [("Old", {"k": "v"})]


class _UnitWidget(forms.TextInput):
    """A widget reading its value under ``<name>_unit``, a key no other widget names."""

    @override
    def value_from_datadict(
        self,
        data: Mapping[str, object],
        files: Mapping[str, object],
        name: str,
    ) -> object:
        """Read ``<name>_unit``."""
        return data.get(f"{name}_unit")


def test_update_omitting_a_field_under_a_widget_reading_another_key_keeps_it() -> None:
    """An omitted required field under a widget reading another key keeps its stored value.

    The field is disabled, so Django cleans its initial and never asks the widget for data.
    """
    model_class = row_model(value=models.FloatField())
    with model_tables(model_class):
        [payload] = _updates(
            model_class,
            row_form(model_class, value=forms.FloatField(widget=_UnitWidget())),
            {"title": "New"},
            stored={"value": 2.5},
        )
        assert payload == WRITTEN
        assert stored_rows(model_class, "title", "value") == [("New", 2.5)]


def test_update_omitting_a_field_whose_bound_field_a_hook_read_keeps_it() -> None:
    """A ``get_form`` hook reading ``form["value"]`` caches its bound field; omitted, it is kept.

    The omitted field object itself is disabled, so the bound field Django cached for it
    cleans the stored value, never the empty data.
    """
    model_class = row_model(value=models.IntegerField(null=True))
    with model_tables(model_class):
        [payload] = _updates(
            model_class,
            row_form(model_class, value=forms.IntegerField(required=False)),
            {"title": "New"},
            stored={"value": 3},
            hooks=_form_hook(lambda form: form["value"]),
        )
        assert payload == WRITTEN
        assert stored_rows(model_class, "title", "value") == [("New", 3)]


def _audited_save(describe: Callable[[forms.BaseForm], object]) -> Callable[..., object]:
    """A form ``save()`` storing the text of what ``describe`` answers in the ``audit`` column."""

    def save(self: forms.ModelForm[models.Model], *args: object, **kwargs: object) -> object:
        vars(self.instance)["audit"] = str(describe(self))
        return call_forwarded(forms.ModelForm[models.Model].save, (self, *args), kwargs)

    return save


def test_update_reports_an_omitted_field_unchanged_in_changed_data() -> None:
    """An omitted field is unchanged in ``changed_data``, Django's answer for a disabled field.

    The stored ``value`` is padded text a ``CharField`` strips, which the form would report
    changed were it bound; disabled, ``save()`` reads the sent ``title`` alone.
    """
    model_class = row_model(
        value=models.TextField(),
        audit=models.TextField(default="", editable=False),
    )
    form_class = row_form(model_class, save=_audited_save(lambda form: sorted(form.changed_data)))
    with model_tables(model_class):
        [payload] = _updates(
            model_class,
            form_class,
            {"title": "New"},
            stored={"value": "  padded  "},
        )
        assert payload == WRITTEN
        assert stored_rows(model_class, "title", "value", "audit") == [
            ("New", "  padded  ", "['title']"),
        ]


@pytest.mark.parametrize(
    "options",
    [
        pytest.param({"fields": ("title",)}, id="fields"),
        pytest.param({"exclude": ("value",)}, id="exclude"),
    ],
)
@pytest.mark.parametrize("required", [True, False], ids=["required", "optional"])
def test_update_omitting_a_declared_field_meta_leaves_out_cleans_its_stored_value(
    options: dict[str, object],
    *,
    required: bool,
) -> None:
    """A declared field over a column ``Meta.fields`` / ``Meta.exclude`` leaves out cleans it.

    ``model_to_dict`` builds no initial for such a column, so the omitted field's initial is
    the column's stored value: a required field validates and ``save()`` reads the stored
    value in ``cleaned_data``. The column stays as stored, since ``construct_instance`` never
    writes a column the form's ``Meta`` leaves out.
    """
    model_class = row_model(
        value=models.FloatField(),
        audit=models.TextField(default="", editable=False),
    )
    form_class = row_form(
        model_class,
        Meta=_form_meta(model_class, **options),
        value=forms.FloatField(required=required),
        save=_audited_save(lambda form: dict_of(form.cleaned_data).get("value")),
    )
    with model_tables(model_class):
        [payload] = _updates(model_class, form_class, {"title": "New"}, stored={"value": 2.5})
        assert payload == WRITTEN
        assert stored_rows(model_class, "title", "value", "audit") == [("New", 2.5, "2.5")]


# ---------------------------------------------------------------------------
# Validation reading a field the update omits
# ---------------------------------------------------------------------------


def _window_row(
    clean: Callable[[models.Model], None] = models.Model.clean,
) -> type[models.Model]:
    """A row of a ``lo`` .. ``hi`` window whose model ``clean()`` is ``clean``."""
    return row_model(lo=models.IntegerField(), hi=models.IntegerField(), clean=clean)


def _refuse_reversed_window(row: models.Model) -> None:
    """A model ``clean()`` keying an error to each end of a reversed window."""
    ends = vars(row)
    if ends["lo"] > ends["hi"]:
        raise ValidationError({"hi": "hi must be at least lo", "lo": "lo must be at most hi"})


def _refuse_wide_window(form: forms.ModelForm[models.Model]) -> None:
    """A form ``clean()`` reading both ends from ``cleaned_data``, an omitted one included."""
    _ = forms.ModelForm[models.Model].clean(form)
    values = dict_of(form.cleaned_data)
    if require_instance(values["hi"], int) - require_instance(values["lo"], int) > 10:
        raise ValidationError("The window is wider than 10.")


def test_update_answers_a_model_clean_error_keyed_to_an_omitted_field() -> None:
    """A model ``clean()`` error keyed to an omitted field is that field's error.

    The omitted ``hi`` stays on the form, disabled, so ``Model.clean()``'s error keyed to it
    lands on its form field beside ``lo``'s, as a complete form answers it.
    """
    model_class = _window_row(_refuse_reversed_window)
    with model_tables(model_class):
        [payload] = _updates(
            model_class,
            row_form(model_class),
            {"lo": 9},
            stored={"lo": 1, "hi": 5},
        )
        assert payload == _refused(
            _error("hi", "hi must be at least lo"),
            _error("lo", "lo must be at most hi"),
        )
        assert stored_rows(model_class, "title", "lo", "hi") == [("Old", 1, 5)]


def test_update_form_clean_reads_an_omitted_fields_stored_value() -> None:
    """A form ``clean()`` reading ``cleaned_data`` of an omitted field gets its stored value.

    The form bounds ``hi - lo``; the update sends ``lo`` alone, so ``hi`` is the stored 5 and
    a window of 3 is written. A wider window is refused by the same stored value
    (``test_update_form_clean_refuses_by_an_omitted_fields_stored_value``).
    """
    model_class = _window_row()
    with model_tables(model_class):
        [payload] = _updates(
            model_class,
            row_form(model_class, clean=_refuse_wide_window),
            {"lo": 2},
            stored={"lo": 1, "hi": 5},
        )
        assert payload == _written("Old")
        assert stored_rows(model_class, "title", "lo", "hi") == [("Old", 2, 5)]


def test_update_form_clean_refuses_by_an_omitted_fields_stored_value() -> None:
    """A form ``clean()`` refusing by an omitted field's stored value answers its error.

    With ``hi`` the stored 5, a sent ``lo`` of -20 makes the window wider than 10.
    """
    model_class = _window_row()
    with model_tables(model_class):
        [payload] = _updates(
            model_class,
            row_form(model_class, clean=_refuse_wide_window),
            {"lo": -20},
            stored={"lo": 1, "hi": 5},
        )
        assert payload == _refused(_error("__all__", "The window is wider than 10."))
        assert stored_rows(model_class, "title", "lo", "hi") == [("Old", 1, 5)]


def _refuse_the_code(form: forms.BaseForm) -> None:
    """A form ``validate_unique()`` keying an error of its own to ``code``."""
    form.add_error("code", "Pick another code.")


@pytest.mark.parametrize(
    ("attrs", "error"),
    [
        pytest.param(
            {},
            _error("__all__", "That pair is taken.", "unique_together"),
            id="meta-error-messages",
        ),
        pytest.param(
            {"validate_unique": _refuse_the_code},
            _error("code", "Pick another code."),
            id="validate-unique-override",
        ),
    ],
)
def test_update_uniqueness_between_a_sent_and_an_omitted_field_runs_through_the_form(
    attrs: dict[str, object],
    error: dict[str, object],
) -> None:
    """A sent ``title`` colliding with another row through the omitted ``code`` is the form's.

    The omitted ``code`` stays on the form, disabled, so the collision is checked by the
    form's own ``validate_unique()``: ``Meta.error_messages`` words Django's error, and a
    consumer override replaces the check.
    """
    options = {"app_label": "products", "managed": False, "unique_together": [("title", "code")]}
    model_class = row_model(code=models.TextField(), Meta=type("Meta", (), options))
    form_meta = _form_meta(
        model_class,
        fields="__all__",
        error_messages={NON_FIELD_ERRORS: {"unique_together": "That pair is taken."}},
    )
    with model_tables(model_class):
        _ = model_class._base_manager.create(title="Taken", code="x")
        [payload] = _updates(
            model_class,
            row_form(model_class, Meta=form_meta, **attrs),
            {"title": "Taken"},
            stored={"code": "x"},
        )
        assert payload == _refused(error)
        assert stored_rows(model_class, "title", "code") == [("Taken", "x"), ("Old", "x")]


# ---------------------------------------------------------------------------
# Data and files a hook binds under a form prefix
# ---------------------------------------------------------------------------


def _under_m(bound: Mapping[str, object]) -> dict[str, object]:
    """``bound`` keyed as a form prefixed ``m`` reads it."""
    return {f"m-{name}": value for name, value in bound.items()}


#: A hook keying the data itself, the files left to the package.
_OWN_DATA = _binding_hook(lambda data, _files: {"data": _under_m(data)})
#: A hook keying the files itself, the data left to the package.
_OWN_FILES = _binding_hook(lambda _data, files: {"files": _under_m(files)})
#: A hook binding both bare, as the immutable ``QueryDict`` and the files of a form post.
_FORM_POST = _binding_hook(
    lambda data, files: {
        "data": QueryDict(urlencode(data)),
        "files": MultiValueDict({name: [value] for name, value in files.items()}),
    },
)
#: A hook keying the data itself beside a bare ``title`` the form never reads.
_PARTLY_KEYED = _binding_hook(
    lambda data, _files: {"data": {**_under_m(data), "title": "unprefixed"}},
)
#: A hook adding a key no form field names to the bare data.
_SOURCE_KEY = _binding_hook(lambda data, _files: {"data": {**data, "source": "api"}})


@pytest.mark.parametrize(
    "hooks",
    [
        pytest.param(_OWN_DATA, id="own-data"),
        pytest.param(_OWN_FILES, id="own-files"),
        pytest.param(_FORM_POST, id="form-post"),
        pytest.param(_PARTLY_KEYED, id="partly-keyed-data"),
        pytest.param(_SOURCE_KEY, id="non-field-key"),
    ],
)
def test_update_under_a_half_keyed_prefix_refuses_a_null_for_the_required_file(
    hooks: dict[str, object],
) -> None:
    """The form reads the files under its prefix whichever of data and files a hook keyed.

    The explicit ``attachment: null`` is read under ``m-attachment``, so the required file
    answers its ``required`` error, ``title`` read too and answering none. Nothing is written.
    """
    model_class = row_model(attachment=models.FileField())
    with model_tables(model_class):
        [payload] = _updates(
            model_class,
            row_form(model_class, prefix="m"),
            {"title": "New", "attachment": None},
            stored={"attachment": "kept.txt"},
            hooks=hooks,
        )
        assert payload == _refused(_error("attachment", "This field is required.", "required"))
        assert stored_rows(model_class, "title", "attachment") == [("Old", "kept.txt")]


@pytest.mark.parametrize(
    ("hooks", "source"),
    [
        pytest.param(_OWN_DATA, "None", id="own-data"),
        pytest.param(_OWN_FILES, "None", id="own-files"),
        pytest.param(_FORM_POST, "None", id="form-post"),
        pytest.param(_PARTLY_KEYED, "None", id="partly-keyed-data"),
        pytest.param(_SOURCE_KEY, "api", id="non-field-key"),
    ],
)
def test_update_under_a_half_keyed_prefix_writes_the_title_and_keeps_the_file(
    hooks: dict[str, object],
    source: str,
) -> None:
    """The form reads the data under its prefix whichever of data and files a hook keyed.

    Bare data is re-keyed, an immutable ``QueryDict`` into a copy; data holding a prefixed key
    is left as bound, its bare ``title`` never read; and a ``source`` no field names stays
    under its own key, where the form's ``save()`` reads it. The omitted file is kept.
    """
    model_class = row_model(
        attachment=models.FileField(),
        audit=models.TextField(default="", editable=False),
    )
    form_class = row_form(
        model_class,
        prefix="m",
        save=_audited_save(lambda form: form.data.get("source")),
    )
    with model_tables(model_class):
        [payload] = _updates(
            model_class,
            form_class,
            {"title": "New"},
            stored={"attachment": "kept.txt"},
            hooks=hooks,
        )
        assert payload == WRITTEN
        assert stored_rows(model_class, "title", "attachment", "audit") == [
            ("New", "kept.txt", source),
        ]


def test_update_under_a_prefix_never_changes_the_files_a_hook_keeps() -> None:
    """A files ``dict`` a hook binds and keeps still holds its bare key when the form saves.

    The package binds a re-keyed copy in its place, from which the form reads the explicit
    ``attachment: null`` as a clear. The form's ``save()`` stores the text of the hook's own
    ``dict``, where the clear is Django's ``False`` under ``attachment``.
    """
    kept: dict[str, object] = {}

    def bind_the_kept_files(
        _data: dict[str, object],
        files: dict[str, object],
    ) -> dict[str, object]:
        kept.update(files)
        return {"files": kept}

    model_class = row_model(
        attachment=models.FileField(blank=True),
        audit=models.TextField(default="", editable=False),
    )
    form_class = row_form(model_class, prefix="m", save=_audited_save(lambda _form: kept))
    with model_tables(model_class):
        [payload] = _updates(
            model_class,
            form_class,
            {"title": "New", "attachment": None},
            stored={"attachment": "stored.txt"},
            hooks=_binding_hook(bind_the_kept_files),
        )
        assert payload == WRITTEN
        assert stored_rows(model_class, "title", "attachment", "audit") == [
            ("New", "", "{'attachment': False}"),
        ]


def _dotted_key(form: forms.BaseForm, field_name: str) -> str:
    """An ``add_prefix`` joining the prefix and the field name with a dot."""
    return f"{form.prefix}.{field_name}"


def _create_under_a_dotted_prefix(model_class: type[models.Model], locked: object) -> JSONObject:
    """Create a row through a form reading ``item.<name>`` keys, sending ``locked``."""
    return _MOUNT.create_row(
        model_class,
        row_form(model_class, prefix="item", add_prefix=_dotted_key),
        "sync",
        {"title": "New", "locked": locked},
    )


def test_create_binds_each_field_under_the_forms_own_add_prefix() -> None:
    """A consumer ``add_prefix`` names the keys the data is bound under: every value is stored."""
    model_class = row_model(locked=models.BooleanField(default=False))
    with model_tables(model_class):
        payload = _create_under_a_dotted_prefix(model_class, locked=True)
        assert payload == WRITTEN
        assert stored_rows(model_class, "title", "locked") == [("New", True)]


def test_create_reads_an_explicit_null_under_the_forms_own_add_prefix() -> None:
    """A ``null`` bound under a consumer ``add_prefix`` key is the ``null`` error.

    The checkbox cleans it to ``False``, so only a check reading the bound ``None`` under
    ``item.locked`` refuses it. Nothing is written.
    """
    model_class = row_model(locked=models.BooleanField(default=False))
    with model_tables(model_class):
        payload = _create_under_a_dotted_prefix(model_class, locked=None)
        assert payload == _refused(_error("locked", "This field cannot be null.", "null"))
        assert stored_rows(model_class, "title") == []


# ---------------------------------------------------------------------------
# Field objects two forms or two names share
# ---------------------------------------------------------------------------


def test_update_disables_an_omitted_field_on_its_own_bound_form_alone() -> None:
    """Disabling an omitted field touches only that request's form: the next update sends it.

    Django deep-copies the class's ``base_fields`` into each form, so a second update through
    the same mutation that sends ``value`` writes it.
    """
    model_class = row_model(value=models.IntegerField())
    with model_tables(model_class):
        payloads = _updates(
            model_class,
            row_form(model_class),
            {"title": "One"},
            {"title": "Two", "value": 7},
            stored={"value": 1},
        )
        assert payloads == [_written("One"), _written("Two")]
        assert stored_rows(model_class, "title", "value") == [("Two", 7)]


def _refuse_boom(form: forms.ModelForm[models.Model], *args: object, **kwargs: object) -> object:
    """A form ``save()`` raising for the title ``Boom``."""
    if form.cleaned_data["title"] == "Boom":
        raise ValueError("The save refused the row.")
    return call_forwarded(forms.ModelForm[models.Model].save, (form, *args), kwargs)


def _install(field: forms.Field) -> dict[str, object]:
    """A ``get_form`` hook setting ``field`` itself as every form's ``value``."""
    return _form_hook(lambda form: form.fields.update({"value": field}))


@pytest.mark.parametrize(
    ("first", "answer"),
    [
        pytest.param({"title": "One"}, _written("One"), id="first-written"),
        pytest.param(
            {"title": ""},
            _refused(_error("title", "This field is required.", "required")),
            id="first-invalid",
        ),
        pytest.param(
            {"title": "Boom"},
            _raised("The save refused the row."),
            id="first-save-raises",
        ),
    ],
)
def test_update_enables_a_shared_field_object_again_after_its_write(
    first: dict[str, object],
    answer: dict[str, object],
) -> None:
    """A field object a ``get_form`` hook shares is enabled again however the write ends.

    The first update omits ``value``, so the shared field object is disabled for its form;
    whether that write succeeds, fails validation or its ``save()`` raises, a second update
    sending ``value`` writes the value sent.
    """
    model_class = row_model(value=models.IntegerField())
    with model_tables(model_class):
        payloads = _updates(
            model_class,
            row_form(model_class, save=_refuse_boom),
            first,
            {"title": "Two", "value": 7},
            stored={"value": 1},
            hooks=_install(forms.IntegerField()),
        )
        assert payloads == [answer, _written("Two")]
        assert stored_rows(model_class, "title", "value") == [("Two", 7)]


def test_update_leaves_a_field_the_consumer_disabled_disabled() -> None:
    """A field the consumer disabled, omitted by an update, is still disabled after it.

    The second update sends ``value``, which the disabled field never reads.
    """
    model_class = row_model(value=models.IntegerField(null=True))
    with model_tables(model_class):
        payloads = _updates(
            model_class,
            row_form(model_class, value=forms.IntegerField(required=False)),
            {"title": "One"},
            {"title": "Two", "value": 7},
            stored={"value": 3},
            hooks=_install(forms.IntegerField(disabled=True, required=False)),
        )
        assert payloads == [_written("One"), _written("Two")]
        assert stored_rows(model_class, "title", "value") == [("Two", 3)]


def _nullable_window_row() -> type[models.Model]:
    """A row whose ``lo`` and ``hi`` may each be ``NULL``."""
    return row_model(lo=models.IntegerField(null=True), hi=models.IntegerField(null=True))


def test_update_refuses_an_omitted_field_object_another_field_name_holds() -> None:
    """One field object under two names cannot be disabled for one of them alone.

    Disabling the omitted ``lo`` would disable the sent ``hi`` too and drop its value, so
    the request is a ``ConfigurationError`` naming both fields. Two field objects of one
    class are two fields
    (``test_update_omitting_one_of_two_field_objects_of_one_class_writes_the_other``).
    """
    model_class = _nullable_window_row()
    aliased = forms.IntegerField(required=False)
    with model_tables(model_class):
        [payload] = _updates(
            model_class,
            row_form(model_class, lo=aliased, hi=aliased),
            {"hi": 20},
            stored={"lo": 0, "hi": 10},
        )
        assert payload == _raised(
            "RowForm: form fields 'lo' and 'hi' hold one field object, and one field "
            "object cannot serve two form fields: disabling the omitted 'lo' would disable "
            "'hi' too. Declare a field object for each.",
        )
        assert stored_rows(model_class, "lo", "hi") == [(0, 10)]


def test_update_omitting_one_of_two_field_objects_of_one_class_writes_the_other() -> None:
    """Two field objects of one class are two fields: the omitted one alone is disabled."""
    model_class = _nullable_window_row()
    with model_tables(model_class):
        [payload] = _updates(
            model_class,
            row_form(
                model_class,
                lo=forms.IntegerField(required=False),
                hi=forms.IntegerField(required=False),
            ),
            {"hi": 20},
            stored={"lo": 0, "hi": 10},
        )
        assert payload == _written("Old")
        assert stored_rows(model_class, "lo", "hi") == [(0, 20)]
