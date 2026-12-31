"""Shared fixtures for the fakeshop acceptance (live ``/graphql/``) suites.

The complete-reload discipline these suites depend on lives in the shared
``schema_reload`` module (``examples/fakeshop/schema_reload.py``, importable via
``pytest.ini``'s ``pythonpath = examples/fakeshop``) so it is single-sited across
every fakeshop suite that rebuilds the aggregate ``config.schema`` - both these
acceptance suites and the project-level ``examples/fakeshop/tests/`` modules. See that
module's docstring for why a partial reload leaves the combined build raising a
``LazyType`` ``KeyError`` or a ``DuplicatedTypeName``.

``reload_all_project_schemas`` rebuilds the full project schema by reloading every
contributing app in a dependency-safe order, so the rebuild is complete and
order-independent. It takes seconds, so a worker runs it only for a test that reads the
result. A function-scoped guard empties the served schema's optimizer plan cache for
every test and fingerprints the complete registration state. If a test changes any app
registration or contributing module, teardown marks the registry stale, including after
an assertion failure, and the next test that reads the project schema runs the full
rebuild under ambient settings first. The registry also counts as stale when a worker
reaches these suites from another one, and a stale registry is rebuilt when it leaves
them for another.

Two fixtures take the place of that rebuild. A test that requests ``private_registry``
starts on an empty registry it fills with its own types. A test that requests
``project_schema_override`` builds the project schema itself, under its own settings.
Either is served no project schema, whichever test ran before it.

``delete_after_authorization`` stands in for a concurrent transaction that deletes an
update's located row between the locate and the write: it wraps the fakeshop mutation's
``check_permission`` so the row is deleted once authorization has run, outside any
savepoint the write opens.

``record_compiled_sql`` records the read statements a request compiles where the compiler
builds them. ``CaptureQueriesContext`` watches one connection object, and the async
pipeline hands its ORM work to a ``sync_to_async`` executor thread holding a different one,
so an async suite counts statements here instead.
"""

from __future__ import annotations

import sys
from collections.abc import Callable, Iterator
from pathlib import Path

import pytest
from django.core.exceptions import EmptyResultSet
from django.db.models.sql.compiler import SQLCompiler
from django.urls import clear_url_caches
from graphql_client import DeleteAfterAuthorization, RecordCompiledSql, read_attr
from schema_reload import _PROJECT_APP_SCHEMA_MODULES, reload_all_project_schemas
from strawberry.types import Info

from django_strawberry_framework import DjangoMutation
from django_strawberry_framework.optimizer import DjangoOptimizerExtension
from django_strawberry_framework.registry import registry
from django_strawberry_framework.utils.write_transaction import pipeline_write_phase

_LIVE_SUITES = Path(__file__).parent

#: ``stale``: whether this worker's registrations are anything but the last full rebuild's.
#: ``leaving``: whether the worker's next test belongs to another suite.
_PROJECT_SCHEMA: dict[str, bool] = {"stale": True, "leaving": False}


@pytest.hookimpl(tryfirst=True)
def pytest_runtest_teardown(nextitem: pytest.Item | None) -> None:
    """Note whether this worker's next test is outside the acceptance suites."""
    _PROJECT_SCHEMA["leaving"] = nextitem is not None and not nextitem.path.is_relative_to(
        _LIVE_SUITES,
    )


def _withdraw_project_schema() -> None:
    """Serve no project schema: an empty registry, no routes and no ``config.schema.schema``.

    A test that reads the project schema before building its own fails on any of the three,
    whichever test ran before it. The rebuild puts them all back.
    """
    registry.clear()
    if hasattr(sys.modules["config.schema"], "schema"):
        del vars(sys.modules["config.schema"])["schema"]
    if "config.urls" in sys.modules:
        vars(sys.modules["config.urls"])["urlpatterns"] = []
    clear_url_caches()


def _registry_registration_identity() -> tuple[object, ...]:
    """Fingerprint every registration map plus contributing module identities."""
    return (
        registry._finalized,
        tuple(
            sorted(
                (id(model), tuple(id(type_cls) for type_cls in type_classes))
                for model, type_classes in registry._types.items()
            ),
        ),
        tuple(
            sorted((id(model), id(type_cls)) for model, type_cls in registry._primaries.items()),
        ),
        tuple(
            sorted(
                (id(model), field_name, id(enum_cls))
                for model, enums_by_field in registry._enums.items()
                for field_name, enum_cls in enums_by_field.items()
            ),
        ),
        tuple(
            sorted(
                (id(type_cls), id(definition))
                for type_cls, definition in registry.iter_definitions()
            ),
        ),
        tuple(id(sys.modules.get(module_name)) for module_name in _PROJECT_APP_SCHEMA_MODULES),
    )


@pytest.fixture(scope="module")
def reload_all_project_app_schemas() -> Callable[[], None]:
    """Return the :func:`schema_reload.reload_all_project_schemas` callable for an autouse fixture."""
    return reload_all_project_schemas


@pytest.fixture(scope="module", autouse=True)
def _reload_project_schema_for_acceptance_tests(
    reload_all_project_app_schemas: Callable[[], None],
) -> Iterator[None]:
    """Leave the full project schema to a suite that runs after these on this worker.

    That suite may change what the registration fingerprint does not see, so the registry
    counts as stale once the worker comes back.
    """
    yield
    if _PROJECT_SCHEMA["leaving"]:
        if _PROJECT_SCHEMA["stale"]:
            reload_all_project_app_schemas()
        _PROJECT_SCHEMA["stale"] = True


@pytest.fixture(autouse=True)
def _isolate_project_schema_for_acceptance_test(
    request: pytest.FixtureRequest,
    _reload_project_schema_for_acceptance_tests: None,
    reload_all_project_app_schemas: Callable[[], None],
) -> Iterator[None]:
    """Start each test on the full project schema with an empty plan cache.

    A registry an earlier test left stale is rebuilt first unless this test requests
    ``private_registry`` or ``project_schema_override``; the latter is served no project
    schema until it builds one. ``config/schema.py`` serves one module-level optimizer, so
    emptying its plan cache makes every test's hit and miss counts absolute. A test
    that changes any registration leaves the registry stale for the next test.
    """
    if "config.schema" not in sys.modules:
        reload_all_project_app_schemas()
        _PROJECT_SCHEMA["stale"] = False
    if "project_schema_override" in request.fixturenames:
        _withdraw_project_schema()
        _PROJECT_SCHEMA["stale"] = True
    elif _PROJECT_SCHEMA["stale"] and "private_registry" not in request.fixturenames:
        reload_all_project_app_schemas()
        _PROJECT_SCHEMA["stale"] = False
    optimizer = read_attr(sys.modules["config.schema"], "_optimizer")
    assert isinstance(optimizer, DjangoOptimizerExtension), optimizer
    optimizer.cache_clear()
    registration_identity = _registry_registration_identity()
    try:
        yield
    finally:
        if _registry_registration_identity() != registration_identity:
            _PROJECT_SCHEMA["stale"] = True


@pytest.fixture
def private_registry(_isolate_project_schema_for_acceptance_test: None) -> None:
    """Start the test on an empty registry it fills with its own types.

    The test never reads the project schema, so the autouse guard does not rebuild one an
    earlier test left stale, and none is served (``_withdraw_project_schema``). A test whose
    helper clears the registry requests this too, or it waits for a rebuild it discards.
    """
    _withdraw_project_schema()


@pytest.fixture
def project_schema_override(
    reload_all_project_app_schemas: Callable[[], None],
) -> Callable[[], None]:
    """Build the project schema under temporary settings, which this test must call itself.

    Until the first call the test is served no project schema (``_withdraw_project_schema``);
    the autouse guard rebuilds the ambient one for the next test that reads it.
    """
    return reload_all_project_app_schemas


@pytest.fixture
def delete_after_authorization(monkeypatch: pytest.MonkeyPatch) -> DeleteAfterAuthorization:
    """Return an arming callable; each armed ``check_permission`` deletes after authorizing.

    The concurrent delete is SIMULATED on the request's own connection: the wrapped
    ``check_permission`` runs the mutation's real authorization, then ``delete()`` inside
    ``pipeline_write_phase`` (the guarded phases are database-read-only before the
    write, and the stand-in writer borrows the write seam), so it lands after the locate
    and before the write, outside any savepoint the write opens, and rolls back with the
    transaction.
    ``mutation_cls`` is read off its schema module at test time, the class the rebuilt
    schema serves. The armed classes are restored at teardown.
    """

    def arm(mutation_cls: type[DjangoMutation], delete: Callable[[], object], /) -> None:
        original = mutation_cls.check_permission

        def deleting(
            mutation: DjangoMutation,
            info: Info,
            operation: str,
            data: object,
            instance: object = None,
        ) -> bool:
            allowed = original(mutation, info, operation, data, instance)
            with pipeline_write_phase():
                _ = delete()
            return allowed

        monkeypatch.setattr(mutation_cls, "check_permission", deleting)

    return arm


def _pass_through(method: Callable[..., object]) -> Callable[..., object]:
    """``method`` as a blind forwarding target that binds none of its own overloads.

    A recorder hands its arguments on untouched, so no single overload of the
    wrapped method describes the call; seen through this signature, the call
    answers ``object`` instead of an overload the arguments cannot select.
    """
    return method


@pytest.fixture
def record_compiled_sql(monkeypatch: pytest.MonkeyPatch) -> RecordCompiledSql:
    """Return a recording callable; each call returns the list it appends statements to.

    A query Django compiles to "no rows possible" never reaches the database, so it
    is skipped rather than recorded. Only the backend's plain SELECT compiler is read
    (``connection.ops.compiler("SQLCompiler")``, a subclass on PostgreSQL below Django 6.1):
    compiling a write compiler a second time re-runs its pre-SQL setup, which for a
    multi-table update executes a SELECT and rewrites the query's own filter, so an
    instrument must not ask one for its SQL. The compiler is restored at teardown.
    """

    def record(table: str = "", /) -> list[str]:
        recorded: list[str] = []
        original_execute_sql = _pass_through(SQLCompiler.execute_sql)

        def _recording_execute_sql(self: SQLCompiler, *args: object, **kwargs: object) -> object:
            if type(self) is self.connection.ops.compiler("SQLCompiler"):
                try:
                    sql = self.as_sql()[0]
                except EmptyResultSet:
                    sql = ""
                if sql and table in sql:
                    recorded.append(sql)
            return original_execute_sql(self, *args, **kwargs)

        monkeypatch.setattr(SQLCompiler, "execute_sql", _recording_execute_sql)
        return recorded

    return record
