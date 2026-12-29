"""Live HTTP form writes over fields whose widget reads several form-data keys."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from urllib.parse import urlencode

import pytest
import strawberry
from django import forms
from django.contrib.postgres.validators import ArrayMaxLengthValidator
from django.core.exceptions import ValidationError
from django.db import models
from django.http import QueryDict
from django.utils.datastructures import MultiValueDict
from form_rows import (
    WRITTEN,
    FormRowMount,
    multivalue_form_kwargs,
    row_form,
    row_model,
    stored_rows,
)
from typing_extensions import Never, override

from django_strawberry_framework import DjangoModelFormMutation
from django_strawberry_framework.utils import widgets as widgets_module
from django_strawberry_framework.utils._narrowing import dict_of, list_of
from django_strawberry_framework.utils.typing import object_result
from tests._idioms import PairWidget, model_tables
from tests._postgres_fields import (
    FakeSplitArrayWidget,
    real_array_of,
    real_split_array_field,
)

pytestmark = pytest.mark.usefixtures("private_registry")

_MOUNT = FormRowMount(
    __name__,
    "graphql-form-widget-parts/",
    async_route="graphql-form-widget-parts-async/",
)
urlpatterns = _MOUNT.urlpatterns


def _binding(bind: Callable[[dict[str, object]], Mapping[str, object]]) -> dict[str, object]:
    """A ``get_form_kwargs`` hook giving the form ``bind`` of the package's data."""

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
        return {**kwargs, "data": bind(data)}

    return {"get_form_kwargs": get_form_kwargs}


def _repeated_keys(data: dict[str, object]) -> QueryDict:
    """The ``QueryDict`` a query string spelling each list as repeated keys parses to."""
    return QueryDict(urlencode(data, doseq=True))


def _prefixed_copy(data: dict[str, object]) -> dict[str, object]:
    """``data`` as the form prefix ``pfx`` reads a one-key field: ``pfx-<name>``."""
    return {f"pfx-{name}": value for name, value in data.items()}


def _prefixed_multivalue(data: dict[str, object]) -> MultiValueDict[str, object]:
    """``_prefixed_copy`` as a ``MultiValueDict`` holding each value as its key's one entry."""
    return MultiValueDict({name: [value] for name, value in _prefixed_copy(data).items()})


_PACKAGE_MAPPING = pytest.param(None, {}, id="package-mapping")
_UNDER_A_PREFIX = pytest.param("pfx", {}, id="prefixed")
_MULTIVALUE = pytest.param(None, {"get_form_kwargs": multivalue_form_kwargs}, id="multivalue-hook")
_REPEATED_KEYS = pytest.param(None, _binding(_repeated_keys), id="repeated-keys-hook")
_PREFIXED_COPY = pytest.param("pfx", _binding(_prefixed_copy), id="prefixed-copy-hook")
_PREFIXED_MULTIVALUE = pytest.param(
    "pfx",
    _binding(_prefixed_multivalue),
    id="prefixed-multivalue-hook",
)
_PREFIXED_REPEATED_KEYS = pytest.param(
    "pfx",
    _binding(lambda data: _repeated_keys(_prefixed_copy(data))),
    id="prefixed-repeated-keys-hook",
)


#: What refuses a list the request did not send: Django's generic message, which counts nothing.
_TOO_LONG_UNSENT = "Enter a valid value."


def _too_long(items: int, limit: int) -> str:
    """Django's own ``max_length`` message for ``items`` elements over ``limit``."""
    with pytest.raises(ValidationError) as refused:
        ArrayMaxLengthValidator(limit)(list(range(items)))
    [message] = refused.value.messages
    return message


def _too_long_refusal(message: str) -> dict[str, object]:
    """The payload refusing ``tags`` for its length with ``message``."""
    error = {
        "field": "tags",
        "messages": [message],
        "codes": ["max_length"],
        "path": ["tags"],
    }
    return {"data": {"write": {"result": None, "errors": [error]}}}


# ---------------------------------------------------------------------------
# PostgreSQL's ``SplitArrayField`` over an ``ArrayField``
# ---------------------------------------------------------------------------


def _default_tags() -> list[str]:
    """The ``text-column-default`` column's default list."""
    return ["d"]


def _array(
    base: models.Field[Never, object],
    *,
    blank: bool = False,
    default: Callable[[], object] | None = None,
) -> models.Field[Never, object]:
    """An ``ArrayField`` of ``base``."""
    column = real_array_of(base)
    column.blank = blank
    if default is not None:
        column.default = default
    return column


def _optional_text_parts() -> forms.Field:
    """An optional ``SplitArrayField`` of text dropping its trailing nulls."""
    return real_split_array_field(
        forms.CharField(),
        size=3,
        required=False,
        remove_trailing_nulls=True,
    )


#: Each shape's ``ArrayField`` column and ``SplitArrayField`` (``size`` 3).
_SHAPES: dict[str, Callable[[], tuple[models.Field[Never, object], forms.Field]]] = {
    "text-required-keep-nulls": lambda: (
        _array(models.TextField()),
        real_split_array_field(forms.CharField(), size=3),
    ),
    "text-optional-drop-nulls": lambda: (
        _array(models.TextField(), blank=True),
        _optional_text_parts(),
    ),
    "integer-required-drop-nulls": lambda: (
        _array(models.IntegerField()),
        real_split_array_field(forms.IntegerField(), size=3, remove_trailing_nulls=True),
    ),
    "integer-nullable-elements": lambda: (
        _array(models.IntegerField(null=True, blank=True)),
        real_split_array_field(forms.IntegerField(required=False), size=3),
    ),
    "text-column-default": lambda: (
        _array(models.TextField(), blank=True, default=_default_tags),
        _optional_text_parts(),
    ),
}


@pytest.mark.pg
@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("transport", ["sync", "async"])
@pytest.mark.parametrize("prefix", [None, "pfx"], ids=["unprefixed", "prefixed"])
@pytest.mark.parametrize(
    (
        "shape",
        "operation",
        "sent",
        "stored",
    ),
    [
        pytest.param(
            "text-required-keep-nulls",
            "create",
            ["a", "b", "c"],
            None,
            id="text-req-create",
        ),
        pytest.param(
            "text-required-keep-nulls",
            "update",
            ["d", "e", "f"],
            ["x", "y", "z"],
            id="text-req-update",
        ),
        pytest.param("text-optional-drop-nulls", "create", ["a", "b"], None, id="text-opt-create"),
        pytest.param("text-optional-drop-nulls", "create", [], None, id="text-opt-create-empty"),
        pytest.param(
            "text-optional-drop-nulls",
            "update",
            ["a"],
            ["x", "y"],
            id="text-opt-update",
        ),
        pytest.param(
            "text-optional-drop-nulls",
            "update",
            [],
            ["x", "y"],
            id="text-opt-update-empty",
        ),
        pytest.param("integer-required-drop-nulls", "create", [1, 2], None, id="int-req-create"),
        pytest.param("integer-required-drop-nulls", "update", [3], [1, 2], id="int-req-update"),
        pytest.param(
            "integer-nullable-elements",
            "create",
            [1, None, 3],
            None,
            id="int-null-create",
        ),
        pytest.param(
            "integer-nullable-elements",
            "update",
            [1, 2, 3],
            [4, 5, 6],
            id="int-null-update",
        ),
        pytest.param("text-column-default", "create", ["a"], None, id="default-create"),
        pytest.param("text-column-default", "create", [], None, id="default-create-empty"),
        pytest.param("text-column-default", "update", ["a"], ["x"], id="default-update"),
    ],
)
def test_a_split_array_field_writes_the_list_sent(
    shape: str,
    operation: str,
    sent: list[object],
    stored: list[object] | None,
    prefix: str | None,
    transport: str,
) -> None:
    """A ``SplitArrayField`` reads the list from ``<name>_0`` .. ``<name>_2``, the keys it is bound under.

    Each element is bound under its own key, padded to ``size`` with ``None``, so the
    field cleans exactly the list sent (Django's ``remove_trailing_nulls`` drops the
    padding; a required field still answers Django's own ``required`` for a list with no
    truthy element, which no row here sends) and an empty list is a value, never an
    omission the column default would fill: the row stores the list sent, created or
    updated, required or optional, text or integer elements, nullable elements kept, under
    a form prefix too.
    """
    column, form_field = _SHAPES[shape]()
    model_class = row_model(tags=column)
    with model_tables(model_class):
        payload = _MOUNT.write_row(
            operation,
            model_class,
            row_form(model_class, tags=form_field, prefix=prefix),
            transport,
            {"title": "New", "tags": sent},
            {"tags": stored},
        )
        assert payload == WRITTEN
        assert stored_rows(model_class, "title", "tags") == [("New", sent)]


@pytest.mark.pg
@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("transport", ["sync", "async"])
@pytest.mark.parametrize("prefix", [None, "pfx"], ids=["unprefixed", "prefixed"])
@pytest.mark.parametrize(
    ("shape", "stored"),
    [
        pytest.param("text-required-keep-nulls", ["x", "y", "z"], id="text-req"),
        pytest.param("text-optional-drop-nulls", ["x"], id="text-opt"),
        pytest.param("integer-required-drop-nulls", [1, 2, 3], id="int-req"),
        pytest.param("integer-nullable-elements", [1, None, 3], id="int-null"),
        pytest.param("integer-nullable-elements", [1], id="int-null-short"),
        pytest.param("text-column-default", ["x", "y"], id="default"),
    ],
)
def test_an_update_omitting_a_split_array_field_keeps_the_stored_list(
    shape: str,
    stored: list[object],
    prefix: str | None,
    transport: str,
) -> None:
    """An update omitting a ``SplitArrayField`` keeps the stored list, one shorter than ``size`` too."""
    column, form_field = _SHAPES[shape]()
    model_class = row_model(tags=column)
    with model_tables(model_class):
        payload = _MOUNT.update_row(
            model_class,
            row_form(model_class, tags=form_field, prefix=prefix),
            transport,
            {"title": "New"},
            {"tags": stored},
        )
        assert payload == WRITTEN
        assert stored_rows(model_class, "title", "tags") == [("New", stored)]


@pytest.mark.pg
@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("transport", ["sync", "async"])
@pytest.mark.parametrize("prefix", [None, "pfx"], ids=["unprefixed", "prefixed"])
def test_a_create_omitting_a_split_array_field_writes_the_column_default(
    prefix: str | None,
    transport: str,
) -> None:
    """A create omitting a ``SplitArrayField`` writes the column default.

    A create binds no key for the omitted field, so the widget reports it omitted and the
    column's ``default`` (``["d"]``) fills it.
    """
    column, form_field = _SHAPES["text-column-default"]()
    model_class = row_model(tags=column)
    with model_tables(model_class):
        payload = _MOUNT.create_row(
            model_class,
            row_form(model_class, tags=form_field, prefix=prefix),
            transport,
            {"title": "New"},
        )
        assert payload == WRITTEN
        assert stored_rows(model_class, "title", "tags") == [("New", ["d"])]


@pytest.mark.pg
@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("transport", ["sync", "async"])
@pytest.mark.parametrize(
    (
        "operation",
        "sent",
        "stored",
        "kept",
        "message",
    ),
    [
        pytest.param("create", {"tags": list("abcd")}, None, [], _too_long(4, 3), id="create"),
        pytest.param(
            "update",
            {"tags": list("abcd")},
            ["x"],
            [("Old", ["x"])],
            _too_long(4, 3),
            id="update-sent",
        ),
        pytest.param(
            "update",
            {},
            list("wxyz"),
            [("Old", list("wxyz"))],
            _TOO_LONG_UNSENT,
            id="update-omitted",
        ),
    ],
)
def test_a_split_array_field_list_longer_than_size_is_refused(
    operation: str,
    sent: dict[str, object],
    stored: list[str] | None,
    kept: list[tuple[object, ...]],
    message: str,
    transport: str,
) -> None:
    """A list longer than ``size`` is the field's ``max_length`` error; nothing is written.

    The widget reads no key past ``size``, so binding the list would drop its tail and
    write a shorter one. It is refused with the code of Django's own
    ``ArrayMaxLengthValidator``, whether the client sent it or an update cleaned it from the
    row, and with its message, which counts the list, only where the client sent it.
    """
    column, form_field = _SHAPES["text-optional-drop-nulls"]()
    model_class = row_model(tags=column)
    with model_tables(model_class):
        payload = _MOUNT.write_row(
            operation,
            model_class,
            row_form(model_class, tags=form_field),
            transport,
            {"title": "New", **sent},
            {"tags": stored},
        )
        assert payload == _too_long_refusal(message)
        assert stored_rows(model_class, "title", "tags") == kept


@pytest.mark.pg
@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("transport", ["sync", "async"])
@pytest.mark.parametrize(("operation", "kept"), [("create", []), ("update", [("Old", ["x"])])])
def test_an_explicit_null_for_a_split_array_field_is_the_column_null_error(
    operation: str,
    kept: list[tuple[object, ...]],
    transport: str,
) -> None:
    """An explicit ``null`` on a ``null=False`` array column is its ``null`` error, nothing written.

    The optional field cleans its padded ``None`` elements to ``[]``, a value the column
    stores: the ``null`` the client sent is refused, never stored as an empty list.
    """
    column, form_field = _SHAPES["text-optional-drop-nulls"]()
    model_class = row_model(tags=column)
    with model_tables(model_class):
        payload = _MOUNT.write_row(
            operation,
            model_class,
            row_form(model_class, tags=form_field),
            transport,
            {"title": "New", "tags": None},
            {"tags": ["x"]},
        )
        error = {
            "field": "tags",
            "messages": ["This field cannot be null."],
            "codes": ["null"],
            "path": ["tags"],
        }
        assert payload == {"data": {"write": {"result": None, "errors": [error]}}}
        assert stored_rows(model_class, "title", "tags") == kept


@pytest.mark.pg
@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("transport", ["sync", "async"])
@pytest.mark.parametrize(
    ("prefix", "hooks"),
    [_REPEATED_KEYS, _PREFIXED_COPY, _PREFIXED_MULTIVALUE],
)
@pytest.mark.parametrize(
    (
        "operation",
        "sent",
        "stored",
        "written",
    ),
    [
        pytest.param("create", {"tags": ["a", "b", "c"]}, None, ["a", "b", "c"], id="create"),
        pytest.param("update", {}, ["x", "y"], ["x", "y"], id="update-omitted"),
    ],
)
def test_a_split_array_field_reads_the_whole_list_a_hook_binds(
    operation: str,
    sent: dict[str, object],
    stored: list[str] | None,
    written: list[str],
    prefix: str | None,
    hooks: Mapping[str, object],
    transport: str,
) -> None:
    """A ``SplitArrayField`` reads the whole list a ``get_form_kwargs`` hook binds.

    A ``QueryDict`` spelling the list as repeated keys holds it as its value list, read
    whole, never as its last element; a hook's own ``pfx-<name>`` copy under a form
    prefixed ``pfx`` is kept as bound, and the list it holds under ``pfx-tags`` gets its
    elements beside it under the widget's keys. Each writes the list sent and keeps the
    stored list on an omitted update.
    """
    column, form_field = _SHAPES["text-optional-drop-nulls"]()
    model_class = row_model(tags=column)
    with model_tables(model_class):
        payload = _MOUNT.write_row(
            operation,
            model_class,
            row_form(model_class, tags=form_field, prefix=prefix),
            transport,
            {"title": "New", **sent},
            {"tags": stored},
            hooks,
        )
        assert payload == WRITTEN
        assert stored_rows(model_class, "title", "tags") == [("New", written)]


@pytest.mark.pg
@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("transport", ["sync", "async"])
@pytest.mark.parametrize(
    ("prefix", "hooks"),
    [_REPEATED_KEYS, _PREFIXED_COPY, _PREFIXED_MULTIVALUE],
)
def test_a_split_array_field_refuses_a_hook_bound_list_longer_than_size(
    prefix: str | None,
    hooks: Mapping[str, object],
    transport: str,
) -> None:
    """A list a ``get_form_kwargs`` hook binds past the widget's ``size`` is refused whole.

    Four elements, as repeated ``QueryDict`` keys or under a hook's own ``pfx-tags``, meet the
    three-element ``max_length`` error and nothing is written.
    """
    column, form_field = _SHAPES["text-optional-drop-nulls"]()
    model_class = row_model(tags=column)
    with model_tables(model_class):
        payload = _MOUNT.create_row(
            model_class,
            row_form(model_class, tags=form_field, prefix=prefix),
            transport,
            {"title": "New", "tags": list("abcd")},
            hooks,
        )
        assert payload == _too_long_refusal(_too_long(4, 3))
        assert stored_rows(model_class, "title", "tags") == []


@pytest.mark.pg
@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("transport", ["sync", "async"])
@pytest.mark.parametrize("prefix", [None, "pfx"], ids=["unprefixed", "prefixed"])
def test_a_disabled_split_array_field_keeps_a_stored_list_longer_than_size(
    prefix: str | None,
    transport: str,
) -> None:
    """A ``disabled`` ``SplitArrayField`` keeps a stored list longer than its ``size``.

    Django cleans a disabled field's initial and never its data, so the stored list is
    neither split nor refused, and the update writes it back unchanged.
    """
    column, form_field = _SHAPES["text-optional-drop-nulls"]()
    form_field.disabled = True
    model_class = row_model(tags=column)
    with model_tables(model_class):
        payload = _MOUNT.update_row(
            model_class,
            row_form(model_class, tags=form_field, prefix=prefix),
            transport,
            {"title": "New"},
            {"tags": list("wxyz")},
        )
        assert payload == WRITTEN
        assert stored_rows(model_class, "title", "tags") == [("New", list("wxyz"))]


def _full_size_initial(form: forms.BaseForm, field: forms.Field, field_name: str) -> object:
    """A form's own ``get_initial_for_field``, answering ``["a", "b", "c"]`` for ``tags``."""
    if field_name == "tags":
        return ["a", "b", "c"]
    return object_result(forms.BaseForm.get_initial_for_field, form, field, field_name)


@pytest.mark.pg
@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("transport", ["sync", "async"])
def test_a_forms_own_initial_is_written_over_a_stored_list_longer_than_size(
    transport: str,
) -> None:
    """A ``get_initial_for_field`` initial is written over a stored list longer than ``size``.

    The omitted field cleans the override's full-size list; the stored list, which the
    widget cannot present, is never taken for that list's presentation, so the override's
    cleaning is written.
    """
    column, form_field = _SHAPES["text-optional-drop-nulls"]()
    model_class = row_model(tags=column)
    with model_tables(model_class):
        payload = _MOUNT.update_row(
            model_class,
            row_form(model_class, tags=form_field, get_initial_for_field=_full_size_initial),
            transport,
            {"title": "New"},
            {"tags": list("wxyz")},
        )
        assert payload == WRITTEN
        assert stored_rows(model_class, "title", "tags") == [("New", ["a", "b", "c"])]


# ---------------------------------------------------------------------------
# A consumer ``MultiValueField``
# ---------------------------------------------------------------------------


class _PairField(forms.MultiValueField):
    """A ``MultiValueField`` over two required text parts, compressed to ``"<left>:<right>"``."""

    widget = PairWidget

    def __init__(self) -> None:
        super().__init__((forms.CharField(), forms.CharField()))

    @override
    def compress(self, data_list: list[object]) -> str:
        return ":".join(str(part) for part in data_list)


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("transport", ["sync", "async"])
@pytest.mark.parametrize(
    ("prefix", "hooks"),
    [
        _PACKAGE_MAPPING,
        _UNDER_A_PREFIX,
        _MULTIVALUE,
        _PREFIXED_COPY,
        _PREFIXED_REPEATED_KEYS,
    ],
)
@pytest.mark.parametrize("operation", ["create", "update"])
def test_a_multi_value_field_writes_the_value_its_parts_compress_to(
    operation: str,
    prefix: str | None,
    hooks: Mapping[str, object],
    transport: str,
) -> None:
    """A consumer ``MultiValueField`` over a column reads its parts from the ``MultiWidget``'s keys.

    The value is split by the widget's own ``decompress`` into two halves bound under
    ``value_0`` and ``value_1``, so the field compresses exactly the value sent. Under
    a form prefix, from a ``MultiValueDict`` a ``get_form_kwargs`` override binds, and beside
    the whole value a hook's own prefixed copy (a ``dict`` or a ``QueryDict``) holds,
    the parts land on the keys the form reads.
    """
    model_class = row_model(value=models.TextField())
    with model_tables(model_class):
        payload = _MOUNT.write_row(
            operation,
            model_class,
            row_form(model_class, value=_PairField(), prefix=prefix),
            transport,
            {"title": "New", "value": "left:right"},
            {"value": "old:pair"},
            hooks,
        )
        assert payload == WRITTEN
        assert stored_rows(model_class, "title", "value") == [("New", "left:right")]


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("transport", ["sync", "async"])
@pytest.mark.parametrize(
    ("prefix", "hooks"),
    [
        _PACKAGE_MAPPING,
        _UNDER_A_PREFIX,
        _MULTIVALUE,
        _PREFIXED_COPY,
    ],
)
def test_an_update_omitting_a_multi_value_field_keeps_the_stored_value(
    prefix: str | None,
    hooks: Mapping[str, object],
    transport: str,
) -> None:
    """An update omitting a consumer ``MultiValueField`` over two required parts keeps its value."""
    model_class = row_model(value=models.TextField())
    with model_tables(model_class):
        payload = _MOUNT.update_row(
            model_class,
            row_form(model_class, value=_PairField(), prefix=prefix),
            transport,
            {"title": "New"},
            {"value": "old:pair"},
            hooks,
        )
        assert payload == WRITTEN
        assert stored_rows(model_class, "title", "value") == [("New", "old:pair")]


# ---------------------------------------------------------------------------
# A split-array widget on every database
#
# ``django.contrib.postgres.forms`` needs the PostgreSQL driver, so these writes read their
# list through a double of its ``SplitArrayWidget``, over a column any database has.
# ---------------------------------------------------------------------------


@pytest.fixture
def split_array_double(monkeypatch: pytest.MonkeyPatch) -> None:
    """``FakeSplitArrayWidget`` stands in for ``django.contrib.postgres``'s ``SplitArrayWidget``."""
    monkeypatch.setattr(widgets_module, "_SPLIT_ARRAY_WIDGET", FakeSplitArrayWidget)


def _split_json_field(*, disabled: bool = False) -> forms.JSONField:
    """A ``forms.JSONField`` read through a split widget of ``size`` 2."""
    return forms.JSONField(
        widget=FakeSplitArrayWidget(forms.TextInput(), size=2),
        disabled=disabled,
    )


class _BareKeyMultiWidget(forms.MultiWidget):
    """A one-widget ``MultiWidget`` in dict form: its part reads the bare key."""

    def __init__(self) -> None:
        super().__init__({"": forms.TextInput})

    @override
    def decompress(self, value: object) -> list[object]:
        """Answer the value itself as its one part."""
        return [value]


@pytest.mark.django_db(transaction=True)
def test_a_json_field_on_a_bare_key_multi_widget_reads_the_value_as_given() -> None:
    """A ``JSONField`` on a bare-key ``MultiWidget`` reads the value, never JSON text.

    The widget reads the one bare key but hands the field the list it
    assembles, so presenting a sent object as JSON text would store a list
    holding that text; the value as given is stored instead, one element a
    list holding the object sent.
    """
    model_class = row_model(tags=models.JSONField())
    with model_tables(model_class):
        payload = _MOUNT.create_row(
            model_class,
            row_form(model_class, tags=forms.JSONField(widget=_BareKeyMultiWidget())),
            "sync",
            {"title": "New", "tags": {"a": 1}},
            {},
        )
        assert payload == WRITTEN
        assert stored_rows(model_class, "title", "tags") == [("New", [{"a": 1}])]


@pytest.mark.django_db(transaction=True)
@pytest.mark.usefixtures("split_array_double")
@pytest.mark.parametrize(
    ("prefix", "hooks"),
    [_PACKAGE_MAPPING, _PREFIXED_COPY, _PREFIXED_MULTIVALUE],
)
@pytest.mark.parametrize(
    ("sent", "written"),
    [pytest.param([1, 2], [1, 2], id="full-size"), pytest.param([1], [1, None], id="short")],
)
def test_a_split_widget_reads_each_element_padded_to_size(
    sent: list[int],
    written: list[int | None],
    prefix: str | None,
    hooks: Mapping[str, object],
) -> None:
    """Each element is bound under ``<name>_<index>``, padded with ``None`` to the widget's ``size``.

    The field reads the padded list the widget's keys hold (a ``JSONField`` keeps the
    padding, where a ``SplitArrayField`` would drop it under ``remove_trailing_nulls``):
    from the package's mapping, and from a hook's own prefixed copy, a ``dict`` or a
    ``MultiValueDict``, whose whole value gets its parts beside it.
    """
    model_class = row_model(tags=models.JSONField())
    with model_tables(model_class):
        payload = _MOUNT.create_row(
            model_class,
            row_form(model_class, tags=_split_json_field(), prefix=prefix),
            "sync",
            {"title": "New", "tags": sent},
            hooks,
        )
        assert payload == WRITTEN
        assert stored_rows(model_class, "title", "tags") == [("New", written)]


@pytest.mark.django_db(transaction=True)
@pytest.mark.usefixtures("split_array_double")
@pytest.mark.parametrize(
    ("prefix", "hooks"),
    [
        _PACKAGE_MAPPING,
        _MULTIVALUE,
        _REPEATED_KEYS,
        _PREFIXED_COPY,
        _PREFIXED_MULTIVALUE,
        _PREFIXED_REPEATED_KEYS,
    ],
)
@pytest.mark.parametrize(
    (
        "operation",
        "sent",
        "stored",
        "kept",
        "message",
    ),
    [
        pytest.param("create", {"tags": [1, 2, 3]}, None, [], _too_long(3, 2), id="create"),
        pytest.param(
            "update",
            {"tags": [1, 2, 3]},
            [9],
            [("Old", [9])],
            _too_long(3, 2),
            id="update-sent",
        ),
        pytest.param(
            "update",
            {},
            [7, 8, 9],
            [("Old", [7, 8, 9])],
            _TOO_LONG_UNSENT,
            id="update-omitted",
        ),
    ],
)
def test_a_list_longer_than_the_split_widgets_size_is_refused(
    operation: str,
    sent: dict[str, object],
    stored: list[int] | None,
    kept: list[tuple[object, ...]],
    message: str,
    prefix: str | None,
    hooks: Mapping[str, object],
) -> None:
    """A list longer than the widget's ``size`` is the field's ``max_length`` error, nothing written.

    Django's message counts a list sent, never one cleaned from the row. The refusal holds
    from the package's mapping, a ``MultiValueDict`` or a ``QueryDict`` of repeated keys a
    ``get_form_kwargs`` override binds (the whole list read, never its last element), and a
    hook's own prefixed copy.
    """
    model_class = row_model(tags=models.JSONField())
    with model_tables(model_class):
        payload = _MOUNT.write_row(
            operation,
            model_class,
            row_form(model_class, tags=_split_json_field(), prefix=prefix),
            "sync",
            {"title": "New", **sent},
            {"tags": stored},
            hooks,
        )
        assert payload == _too_long_refusal(message)
        assert stored_rows(model_class, "title", "tags") == kept


@pytest.mark.django_db(transaction=True)
@pytest.mark.usefixtures("split_array_double")
@pytest.mark.parametrize(
    ("prefix", "hooks"),
    [_PACKAGE_MAPPING, _UNDER_A_PREFIX, _PREFIXED_COPY],
)
def test_a_disabled_split_widget_field_keeps_a_stored_list_longer_than_size(
    prefix: str | None,
    hooks: Mapping[str, object],
) -> None:
    """A ``disabled`` field reads its initial, never the data, so no list is split or refused.

    The stored list is longer than the widget's ``size``; the update omitting it keeps it,
    unprefixed, under the form's prefix, and beside a hook's own prefixed copy.
    """
    model_class = row_model(tags=models.JSONField())
    with model_tables(model_class):
        payload = _MOUNT.update_row(
            model_class,
            row_form(model_class, tags=_split_json_field(disabled=True), prefix=prefix),
            "sync",
            {"title": "New"},
            {"tags": [7, 8, 9]},
            hooks,
        )
        assert payload == WRITTEN
        assert stored_rows(model_class, "title", "tags") == [("New", [7, 8, 9])]


def _tags_split_on_commas(form: forms.BaseForm, field: forms.Field, field_name: str) -> object:
    """A form's own ``get_initial_for_field``, splitting the stored ``tags`` text on commas."""
    initial = object_result(forms.BaseForm.get_initial_for_field, form, field, field_name)
    return str(initial).split(",") if field_name == "tags" else initial


def _tags_joined_with_commas(form: forms.BaseForm) -> str:
    """A ``clean_tags`` joining the cleaned list into the text the column stores."""
    return ",".join(str(tag) for tag in list_of(dict_of(form.cleaned_data)["tags"]))


def _comma_list_form(model_class: type[models.Model]) -> type[forms.BaseForm]:
    """A list field over the text column ``tags``, read through a split widget of ``size`` 1."""
    return row_form(
        model_class,
        tags=forms.MultipleChoiceField(
            choices=[("a", "A"), ("b", "B")],
            required=False,
            widget=FakeSplitArrayWidget(forms.TextInput(), size=1),
        ),
        get_initial_for_field=_tags_split_on_commas,
        clean_tags=_tags_joined_with_commas,
    )


@pytest.mark.django_db(transaction=True)
@pytest.mark.usefixtures("split_array_double")
def test_an_omitted_split_widget_field_cleans_the_forms_own_initial() -> None:
    """An omitted list field over a text column cleans the form's own initial and keeps the text.

    ``get_initial_for_field`` splits the stored text into the list the field validates, and
    ``clean_tags`` joins it back.
    """
    model_class = row_model(tags=models.TextField())
    with model_tables(model_class):
        payload = _MOUNT.update_row(
            model_class,
            _comma_list_form(model_class),
            "sync",
            {"title": "New"},
            {"tags": "a"},
        )
        assert payload == WRITTEN
        assert stored_rows(model_class, "title", "tags") == [("New", "a")]


@pytest.mark.django_db(transaction=True)
@pytest.mark.usefixtures("split_array_double")
def test_an_omitted_split_widget_fields_own_initial_longer_than_size_is_refused() -> None:
    """An omitted field whose own initial is longer than the widget's ``size`` is refused.

    The form's ``get_initial_for_field`` splits the stored ``"a,b"`` into two elements, which
    the one-element widget's field answers with its ``max_length`` error; nothing is written.
    """
    model_class = row_model(tags=models.TextField())
    with model_tables(model_class):
        payload = _MOUNT.update_row(
            model_class,
            _comma_list_form(model_class),
            "sync",
            {"title": "New"},
            {"tags": "a,b"},
        )
        assert payload == _too_long_refusal(_TOO_LONG_UNSENT)
        assert stored_rows(model_class, "title", "tags") == [("Old", "a,b")]
