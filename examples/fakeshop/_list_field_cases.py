"""Ordering cases, project expressions and context helpers the live list-field suites share.

``test_query/test_list_field_api.py`` (sync view) and
``test_query/test_list_field_async_api.py`` (async view) drive the same
``DjangoListField`` / ``DjangoConnectionField`` ordering, context and degradation
contracts over HTTP; the definitions both suites read identically live here once.
Importable through the ``pythonpath = examples/fakeshop`` seam, like
``graphql_client.py``.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import TYPE_CHECKING, TypeAlias

import strawberry
from apps.library import models as library_models
from apps.library import schema as library_schema
from django.db import models
from django.db.backends.base.base import BaseDatabaseWrapper
from django.db.models.expressions import Func, OrderBy
from django.db.models.functions import Random
from django.db.models.sql.compiler import SQLCompiler
from django.http import HttpRequest, HttpResponse
from graphql_client import (
    middleware_without_debug_toolbar,
    read_attr,
)
from strawberry.django.context import StrawberryDjangoContext
from typing_extensions import override

from django_strawberry_framework import (
    DjangoConnection,
    DjangoConnectionField,
    DjangoListField,
    strawberry_config,
)
from django_strawberry_framework.schema import DjangoSchema

if TYPE_CHECKING:
    from django.db.models.sql.compiler import _AsSqlType


ListResolver: TypeAlias = Callable[[object, strawberry.Info[object, object]], object]


ERROR_POLICY_PASS_THROUGH = {"DEBUG": True, "MIDDLEWARE": middleware_without_debug_toolbar()}


def list_resolver(resolver: ListResolver) -> ListResolver:
    return resolver


#: Django spells a random order ``RAND()`` on SQLite and MySQL and ``RANDOM()`` on
#: PostgreSQL (``django/db/models/functions/math.py::Random``), so the prefix is
#: what an emitted-order assertion can read on every tier this suite runs under.
#: Neither the table nor a column here contains it.
RANDOM_ORDER_SQL = "RAND"


def seed_three_shelves_with_genres_and_tags() -> None:
    """Three shelves, each with one book in one genre, and each branch with one tag."""
    for name in ("Alpha", "Bravo", "Charlie"):
        branch = library_models.Branch.objects.create(name=name, city="Boston")
        shelf = library_models.Shelf.objects.create(code=f"{name}-1", branch=branch)
        book = library_models.Book.objects.create(title=f"{name} book", shelf=shelf)
        book.genres.add(library_models.Genre.objects.create(name=f"{name} genre"))
        _ = library_models.TaggedItem.objects.create(
            tag=f"{name.lower()}-tag",
            content_object=branch,
        )


class ProjectFunc(Func):
    """A project expression that emits its own SQL regardless of the column it holds."""

    function = "RANDOM"

    @override
    def as_sql(
        self,
        compiler: SQLCompiler,
        connection: BaseDatabaseWrapper,
        function: str | None = None,
        template: str | None = None,
        arg_joiner: str | None = None,
        **extra_context: object,
    ) -> _AsSqlType:
        return "RANDOM()", ()


class ProjectF(models.F):
    """A reference subclass that resolves to SQL of its own instead of to the name it holds."""

    @override
    def resolve_expression(self, *args: object, **kwargs: object) -> Random:
        return Random()


class ProjectName(str):
    """A string subclass Django reads as an expression because it carries the method."""

    def resolve_expression(self, *_args: object, **_kwargs: object) -> Random:
        return Random()

    def asc(self) -> OrderBy:
        return OrderBy(Random())


def prefetched_shelves(
    root: object,
    _info: strawberry.Info[object, object],
) -> models.QuerySet[library_models.Shelf]:
    """Hand back the holder's branch's shelves, which the parent query prefetched."""
    branch = read_attr(root, "branch")
    assert isinstance(branch, library_models.Branch)
    return branch.shelves.all()


@dataclass
class MarkedContext(StrawberryDjangoContext):
    """The stock Django context carrying one attribute a consumer set before execution."""

    consumer_marker: object = None


class FrozenContext:
    """A context that refuses every attribute write or delete after construction."""

    def __init__(self, request: HttpRequest, response: HttpResponse) -> None:
        object.__setattr__(self, "request", request)
        object.__setattr__(self, "response", response)

    @override
    def __setattr__(self, name: str, value: object) -> None:
        raise AttributeError(f"frozen context refuses write to {name!r}")

    @override
    def __delattr__(self, name: str) -> None:
        raise AttributeError(f"frozen context refuses delete of {name!r}")


def build_context_schema() -> DjangoSchema:
    @strawberry.type
    class _ContextQuery:
        branches: list[library_schema.BranchType] = DjangoListField(library_schema.BranchType)
        genres: DjangoConnection[library_schema.GenreType] = DjangoConnectionField(
            library_schema.GenreType,
        )

    return DjangoSchema(query=_ContextQuery, config=strawberry_config())


#: ``(id, control query, ordered query)`` - one entry per collection surface
#: whose ordering could leave a trace on the consumer's context.
ORDERED_CONTEXT_REQUESTS: tuple[tuple[str, str, str], ...] = (
    (
        "list",
        "{ branches(limit: 1) { name } }",
        "{ branches(orderBy: [{ city: ASC }], offset: 1, limit: 1) { name } }",
    ),
    (
        "connection",
        "{ genres { edges { node { name } } } }",
        "{ genres(orderBy: [{ name: ASC }]) { edges { node { name } } } }",
    ),
)


def degrading_branch_manager() -> models.Manager[library_models.Branch]:
    def _all(_self: models.Manager[library_models.Branch]) -> list[str]:
        return ["secret"]

    manager = type("ListManager", (models.Manager,), {"all": _all})()
    manager.model = library_models.Branch
    manager._db = None
    return manager
