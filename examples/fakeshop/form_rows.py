"""Model-form writes over test-made tables, posted to a live module's own mount.

The live form suites declare the column under test on an unmanaged model, a ``ModelForm``
over it, and create or update one row through a ``DjangoModelFormMutation`` served at the
module's sync and async routes. Wrap each write in ``tests/_idioms.py::model_tables`` so
the model has a table. Importable through the ``pythonpath = examples/fakeshop`` seam, like
``graphql_client.py``.
"""

from __future__ import annotations

import asyncio
import copy
from collections.abc import Mapping

import strawberry
from django import forms
from django.db import models
from django.utils.datastructures import MultiValueDict
from graphql_client import JSONObject, SchemaMount, response_json

from django_strawberry_framework import (
    DjangoModelFormMutation,
    DjangoMutationField,
    DjangoOptimizerExtension,
    DjangoSchema,
    DjangoType,
    finalize_django_types,
)
from django_strawberry_framework.testing import AsyncTestClient
from django_strawberry_framework.utils._narrowing import pk_of

#: The payload of a write that sent ``title: "New"`` and was not refused.
WRITTEN: dict[str, object] = {"data": {"write": {"result": {"title": "New"}, "errors": []}}}


@strawberry.type
class _Query:
    ping: int = 1


def mutation_schema(mutation: type) -> DjangoSchema:
    """An optimized schema over ``mutation`` whose error messages reach the client unmasked."""
    optimizer = DjangoOptimizerExtension()
    return DjangoSchema(
        query=_Query,
        mutation=mutation,
        extensions=[lambda: optimizer],
        error_policy={"enabled": False},
    )


def row_model(
    constraints: tuple[models.BaseConstraint, ...] = (),
    **attrs: object,
) -> type[models.Model]:
    """An unmanaged model of a ``title`` beside ``attrs``: its other columns and methods.

    Each column is a copy, so one a ``parametrize`` row holds joins a fresh model per test.
    """
    meta = {"app_label": "products", "managed": False, "constraints": list(constraints)}
    return type(
        "FormRow",
        (models.Model,),
        {
            "__module__": __name__,
            "title": models.TextField(),
            "Meta": type("Meta", (), meta),
            **{name: copy.deepcopy(value) for name, value in attrs.items()},
        },
    )


def row_form(model_class: type[models.Model], **attrs: object) -> type[forms.BaseForm]:
    """A ``ModelForm`` named ``RowForm`` over every column, declaring ``attrs``."""
    meta = type("Meta", (), {"model": model_class, "fields": "__all__"})
    return type("RowForm", (forms.ModelForm,), {"Meta": meta, **attrs})


def row_schema(
    model_class: type[models.Model],
    form_class: type[forms.BaseForm],
    operation: str,
    hooks: Mapping[str, object],
) -> DjangoSchema:
    """A ``write`` mutation running ``operation`` through ``form_class``, declaring ``hooks``."""

    class RowType(DjangoType):
        class Meta:
            model = model_class
            fields = ("title",)

    _ = RowType
    meta: dict[str, object] = {
        "form_class": form_class,
        "operation": operation,
        "permission_classes": [],
    }
    write_row = type(
        "WriteRow",
        (DjangoModelFormMutation,),
        {"Meta": type("Meta", (), meta), **hooks},
    )

    @strawberry.type
    class Mutation:
        write = DjangoMutationField(write_row)

    finalize_django_types()
    return mutation_schema(Mutation)


def multivalue_form_kwargs(
    self: DjangoModelFormMutation,
    info: strawberry.Info[object, object],
    *,
    data: dict[str, object],
    files: dict[str, object],
    instance: models.Model | None = None,
) -> dict[str, object]:
    """A ``get_form_kwargs`` binding each value as the one entry of a ``MultiValueDict``."""
    kwargs = DjangoModelFormMutation.get_form_kwargs(
        self,
        info,
        data=data,
        files=files,
        instance=instance,
    )
    kwargs["data"] = MultiValueDict({name: [value] for name, value in data.items()})
    return kwargs


def stored_rows(model_class: type[models.Model], *columns: str) -> list[tuple[object, ...]]:
    """Every stored row's ``columns``, oldest first."""
    return list(model_class._base_manager.order_by("pk").values_list(*columns))


class FormRowMount(SchemaMount):
    """A module's sync and async routes, and the row writes posted to them."""

    def __init__(
        self,
        module: str,
        route: str,
        *,
        async_route: str,
    ) -> None:
        """Build the sync route at ``route`` and the async one at ``async_route``."""
        super().__init__(module, route, async_route=async_route)
        self.async_route = async_route

    def post_over(
        self,
        transport: str,
        schema: DjangoSchema,
        query: str,
        variables: Mapping[str, object],
    ) -> JSONObject:
        """POST ``query`` to the ``transport`` route (``sync`` or ``async``)."""
        if transport == "sync":
            return self.payload(schema, query, variables)

        async def send() -> JSONObject:
            result = await AsyncTestClient(path=f"/{self.async_route}").query(
                query,
                variables=variables,
                assert_no_errors=False,
            )
            return response_json(result.response)

        with self.serving(schema):
            return asyncio.run(send())

    def create_row(
        self,
        model_class: type[models.Model],
        form_class: type[forms.BaseForm],
        transport: str,
        data: Mapping[str, object],
        hooks: Mapping[str, object] | None = None,
    ) -> JSONObject:
        """Create a row from ``data`` over ``transport``."""
        return self.post_over(
            transport,
            row_schema(model_class, form_class, "create", hooks or {}),
            "mutation($data: RowFormInput!) { write(data:$data) "
            "{ result{ title } errors{ field messages codes path } } }",
            {"data": data},
        )

    def update_row(
        self,
        model_class: type[models.Model],
        form_class: type[forms.BaseForm],
        transport: str,
        data: Mapping[str, object],
        stored: Mapping[str, object],
        hooks: Mapping[str, object] | None = None,
    ) -> JSONObject:
        """Update a row titled ``Old`` and holding ``stored`` from ``data`` over ``transport``."""
        row = model_class._base_manager.create(title="Old", **stored)
        return self.post_over(
            transport,
            row_schema(model_class, form_class, "update", hooks or {}),
            "mutation($id: ID!, $data: RowFormPartialInput!) { write(id:$id,data:$data) "
            "{ result{ title } errors{ field messages codes path } } }",
            {"id": str(pk_of(row)), "data": data},
        )

    def write_row(
        self,
        operation: str,
        model_class: type[models.Model],
        form_class: type[forms.BaseForm],
        transport: str,
        data: Mapping[str, object],
        stored: Mapping[str, object],
        hooks: Mapping[str, object] | None = None,
    ) -> JSONObject:
        """Create a row, or update one holding ``stored``, as ``operation`` names."""
        if operation == "create":
            return self.create_row(model_class, form_class, transport, data, hooks)
        return self.update_row(model_class, form_class, transport, data, stored, hooks)
