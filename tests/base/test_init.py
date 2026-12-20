"""Package init tests for version metadata and public exports.

No GraphQL field exposes ``__version__``, ``__all__``, logger identity,
``__getattr__`` hygiene, or star-import membership. The DRF soft names stay
out of ``__all__`` so ``import *`` stays DRF-free (spec-039 Decision 12).
"""

import logging
import os
import textwrap
from importlib.metadata import version

import pytest

import django_strawberry_framework
from django_strawberry_framework import (
    DjangoErrorPolicyExtension,
    DjangoFileType,
    DjangoFormMutation,
    DjangoImageType,
    DjangoModelFormMutation,
    DjangoModelPermission,
    DjangoMutation,
    DjangoMutationField,
    DjangoOptimizerExtension,
    DjangoResourcePolicyExtension,
    DjangoType,
    FieldError,
    ListArgumentError,
    PaginationArgumentError,
    SyncMisuseError,
    Upload,
    __version__,
    finalize_django_types,
    logger,
)
from django_strawberry_framework.extensions import (
    DjangoErrorPolicyExtension as ExtErrorPolicy,
)
from django_strawberry_framework.extensions import (
    DjangoResourcePolicyExtension as ExtResourcePolicy,
)
from django_strawberry_framework.forms import (
    DjangoFormMutation as FormsDjangoFormMutation,
)
from django_strawberry_framework.forms import (
    DjangoModelFormMutation as FormsDjangoModelFormMutation,
)
from django_strawberry_framework.list_field import (
    ListArgumentError as ListListArgumentError,
)
from django_strawberry_framework.mutations import (
    DjangoModelPermission as MutationsDjangoModelPermission,
)
from django_strawberry_framework.mutations import (
    DjangoMutation as MutationsDjangoMutation,
)
from django_strawberry_framework.mutations import (
    DjangoMutationField as MutationsDjangoMutationField,
)
from django_strawberry_framework.mutations import (
    FieldError as MutationsFieldError,
)
from django_strawberry_framework.optimizer import (
    DjangoOptimizerExtension as OptDjangoOptimizerExtension,
)
from django_strawberry_framework.optimizer import logger as optimizer_logger
from django_strawberry_framework.scalars import Upload as ScalarsUpload
from django_strawberry_framework.types import (
    DjangoType as TypesDjangoType,
)
from django_strawberry_framework.types import (
    SyncMisuseError as TypesSyncMisuseError,
)
from django_strawberry_framework.types import converters
from django_strawberry_framework.types import (
    finalize_django_types as types_finalize_django_types,
)
from django_strawberry_framework.utils._narrowing import read_attr
from django_strawberry_framework.utils.connections import (
    PaginationArgumentError as ConnectionsPaginationArgumentError,
)
from scripts.check_annotation_subscripts import CHECKER_ONLY, SUBSCRIPTABLE
from tests._subprocess import run_in_fresh_process


def test_version() -> None:
    """The installed distribution metadata is derived from the package's one version literal."""
    assert version("django-strawberry-framework") == __version__


def test_logger_name_is_django_strawberry_framework() -> None:
    # The logger name is the consumer-visible key used in Django's
    # ``LOGGING`` config dict. Pin the string so an accidental rename
    # (e.g., to ``"djsf"``) is caught at test time.
    assert isinstance(logger, logging.Logger)
    assert logger.name == "django_strawberry_framework"


def test_optimizer_subpackage_reexports_top_level_logger() -> None:
    # ``optimizer/__init__.py`` re-exports the top-level package logger
    # rather than declaring a second ``getLogger`` call, so the
    # ``"django_strawberry_framework"`` literal lives in exactly one
    # source location.
    assert optimizer_logger is logger


def test_public_api_surface_is_pinned() -> None:
    # Pin ``__all__`` so silent surface widening (e.g., accidental
    # re-export of an internal name) shows up at test time. New public
    # names only land when a spec adds them; a version bump alone
    # does not imply public-surface widening.
    # The four-symbol mutation surface (spec-036): ``FieldError``,
    # ``DjangoMutation`` + ``DjangoModelPermission``, and ``DjangoMutationField``.
    # spec-037 adds the three file/upload symbols: ``Upload`` (the
    # re-exported Strawberry scalar) plus ``DjangoFileType`` / ``DjangoImageType``
    # (the structured read-output objects). spec-038 adds two form-mutation
    # symbols (``DjangoFormMutation`` / ``DjangoModelFormMutation``). The spec-039
    # serializer flavor adds no ``__all__`` name (its DRF-soft names resolve lazily
    # outside ``__all__``, spec-039 Decision 12), and the spec-040 auth surface adds
    # NO package-root exports (submodule-only per spec-040 Decision 3). Mutation
    # atomicity adds the two
    # schema symbols: ``DjangoSchema`` (the
    # REQUIRED schema class for generated mutations - its execution context holds
    # each mutation's transaction open through response completion) and
    # ``DjangoMutationExecutionContext`` (the subclassing seam for consumers with
    # their own execution context). The resource policy (spec-047) adds
    # ``DEFAULT_RESOURCE_POLICY`` / ``RESOURCE_LIMIT_ERROR_CODE`` /
    # ``ResourceLimitExceeded`` / ``ResourcePolicy`` /
    # ``DjangoResourcePolicyExtension``. The secure output (spec-048) adds the
    # two opt-in file/image output objects (``DjangoFilePathType`` /
    # ``DjangoImagePathType``, spec-048 Decision 1) and the three
    # production-error-policy symbols (``DEFAULT_ERROR_POLICY`` /
    # ``ErrorPolicy`` / ``DjangoErrorPolicyExtension``, Decision 7). The list-field
    # arguments add ``ListArgumentError`` (spec-050), and the connection pagination
    # rejection adds ``PaginationArgumentError``.
    assert django_strawberry_framework.__all__ == (
        "DEFAULT_ERROR_POLICY",
        "DEFAULT_RESOURCE_POLICY",
        "RESOURCE_LIMIT_ERROR_CODE",
        "SCHEMA_CONFIGURATION_ERROR_CODE",
        "BigInt",
        "DjangoConnection",
        "DjangoConnectionField",
        "DjangoErrorPolicyExtension",
        "DjangoFilePathType",
        "DjangoFileType",
        "DjangoFormMutation",
        "DjangoImagePathType",
        "DjangoImageType",
        "DjangoListField",
        "DjangoModelFormMutation",
        "DjangoModelPermission",
        "DjangoMutation",
        "DjangoMutationExecutionContext",
        "DjangoMutationField",
        "DjangoNodeField",
        "DjangoNodesField",
        "DjangoOptimizerExtension",
        "DjangoResourcePolicyExtension",
        "DjangoSchema",
        "DjangoType",
        "ErrorPolicy",
        "FieldError",
        "ListArgumentError",
        "OptimizerHint",
        "PaginationArgumentError",
        "ResourceLimitExceeded",
        "ResourcePolicy",
        "SyncMisuseError",
        "Upload",
        "__version__",
        "aapply_cascade_permissions",
        "apply_cascade_permissions",
        "auto",
        "finalize_django_types",
        "strawberry_config",
    )


def test_file_upload_exports_resolve_to_their_source_definitions() -> None:
    # The three spec-037 root exports are re-exports, not new
    # definitions: ``Upload`` rides through ``.scalars`` (which itself
    # re-exports Strawberry's built-in), and the two output objects are the
    # exact ``types.converters`` classes. Pin the re-export IDENTITY so a stray
    # parallel definition (or a wrong canonical import site) is caught, not just
    # ``__all__`` membership.
    assert Upload is ScalarsUpload
    assert DjangoFileType is converters.DjangoFileType
    assert DjangoImageType is converters.DjangoImageType


def test_dynamic_drf_soft_exports_via_getattr() -> None:
    """Verify DRF soft exports resolve dynamically through package __getattr__."""
    from django_strawberry_framework import (  # noqa: PLC0415 - the import is the getattr probe
        NestedSerializerConfig,
        SerializerFieldConversion,
        SerializerHookContext,
        SerializerMutation,
        describe_serializer_input,
        register_serializer_field_converter,
    )

    assert SerializerMutation is not None
    assert callable(register_serializer_field_converter)
    assert SerializerFieldConversion is not None
    assert callable(describe_serializer_input)
    assert NestedSerializerConfig is not None
    assert SerializerHookContext is not None


def test_dynamic_getattr_non_memoization() -> None:
    """Verify package __getattr__ does not pollute module __dict__."""
    _ = django_strawberry_framework.SerializerMutation
    assert "SerializerMutation" not in django_strawberry_framework.__dict__


def test_dynamic_getattr_unknown_attribute_error() -> None:
    """Verify unknown attribute access on package root raises AttributeError."""
    with pytest.raises(AttributeError, match="has no attribute 'unregistered_symbol_xyz'"):
        _ = read_attr(django_strawberry_framework, "unregistered_symbol_xyz")


def test_star_import_preserves_namespace_hygiene() -> None:
    """Verify `from django_strawberry_framework import *` only imports __all__."""
    ns: dict[str, object] = {}
    exec("from django_strawberry_framework import *", ns)  # noqa: S102 - star import is module-level syntax; literal source

    assert "SerializerMutation" not in ns
    assert "_DRF_SOFT_EXPORTS" not in ns
    assert "__getattr__" not in ns

    assert [sym for sym in django_strawberry_framework.__all__ if sym not in ns] == []


def test_reexported_types_resolve_to_canonical_subpackage_definitions() -> None:
    """Verify all re-exported symbols on root resolve by identity to their defining modules."""
    assert DjangoType is TypesDjangoType
    assert SyncMisuseError is TypesSyncMisuseError
    assert finalize_django_types is types_finalize_django_types
    assert DjangoOptimizerExtension is OptDjangoOptimizerExtension
    assert DjangoFormMutation is FormsDjangoFormMutation
    assert DjangoModelFormMutation is FormsDjangoModelFormMutation
    assert DjangoModelPermission is MutationsDjangoModelPermission
    assert DjangoMutation is MutationsDjangoMutation
    assert DjangoMutationField is MutationsDjangoMutationField
    assert FieldError is MutationsFieldError
    assert ListArgumentError is ListListArgumentError
    assert PaginationArgumentError is ConnectionsPaginationArgumentError
    assert DjangoErrorPolicyExtension is ExtErrorPolicy
    assert DjangoResourcePolicyExtension is ExtResourcePolicy


def test_orders_submodule_not_imported_at_package_root() -> None:
    """Leave the order package and set declaration mixins unloaded at package import."""
    run_in_fresh_process(
        textwrap.dedent(
            """
            import sys

            import django_strawberry_framework

            assert "django_strawberry_framework.orders" not in sys.modules
            assert "django_strawberry_framework.sets_mixins" not in sys.modules
            """,
        ),
        fakeshop=False,
    )


def test_plain_type_finalization_leaves_sidecar_packages_unloaded() -> None:
    """Keep both sidecar packages unloaded through ordinary type finalization and schema use."""
    run_in_fresh_process(
        textwrap.dedent(
            r"""
            import sys

            import strawberry
            from apps.library.models import Branch
            from django_strawberry_framework import (
                DjangoListField,
                DjangoSchema,
                DjangoType,
                finalize_django_types,
            )

            families = ("django_strawberry_framework.filters", "django_strawberry_framework.orders")

            def sidecar_modules():
                return sorted(
                    name for name in sys.modules
                    if any(name == family or name.startswith(family + ".") for family in families)
                )

            class PlainBranch(DjangoType):
                class Meta:
                    model = Branch
                    fields = ("name",)

            @strawberry.type
            class Query:
                branches: list[PlainBranch] = DjangoListField(PlainBranch)

                @strawberry.field
                def status(self) -> str:
                    return "ordinary"

            assert not sidecar_modules()
            finalize_django_types()
            assert not sidecar_modules(), sidecar_modules()

            schema = DjangoSchema(query=Query)
            assert "type PlainBranch {\n  name: String!\n}" in schema.as_str()
            result = schema.execute_sync("{ status }")
            assert result.errors is None
            assert result.data == {"status": "ordinary"}
            assert not sidecar_modules(), sidecar_modules()
            """,
        ),
    )


_UNPATCHED_IMPORT = textwrap.dedent(
    """
    import importlib
    import pkgutil
    import sys

    import django
    from django.conf import settings

    settings.configure(
        INSTALLED_APPS=[
            "django.contrib.contenttypes",
            "django.contrib.auth",
            "debug_toolbar",
            "django_strawberry_framework",
        ],
        STATIC_URL="static/",
        DATABASES={"default": {"ENGINE": "django.db.backends.sqlite3", "NAME": ":memory:"}},
    )
    django.setup()

    from django.contrib.admin import ModelAdmin
    from django.db.models import Prefetch

    def assert_unpatched():
        assert "django_stubs_ext" not in sys.modules, "django_stubs_ext is imported"
        for patched in (Prefetch, ModelAdmin):
            assert not hasattr(patched, "__class_getitem__"), f"{patched.__name__} is patched"


    assert_unpatched()

    import django_strawberry_framework

    modules = [django_strawberry_framework] + [
        importlib.import_module(info.name)
        for info in pkgutil.walk_packages(
            django_strawberry_framework.__path__,
            prefix="django_strawberry_framework.",
        )
    ]
    """,
)

_ANNOTATION_CHECK = _UNPATCHED_IMPORT + textwrap.dedent(
    """
    import ast
    import importlib.util
    import inspect
    import typing


    class TypeCheckingOnly:
        def __getitem__(self, item):
            return self

        def __or__(self, other):
            return self

        __ror__ = __or__

        def __call__(self, *args, **kwargs):
            return self

        def __getattr__(self, name):
            if name.startswith("__"):
                raise AttributeError(name)
            return self


    def flat_statements(statements):
        for statement in statements:
            if isinstance(statement, (ast.If, ast.Try)):
                yield from flat_statements(statement.body)
                yield from flat_statements(statement.orelse)
            else:
                yield statement


    def bound_names(statements):
        for statement in flat_statements(statements):
            if isinstance(statement, (ast.Import, ast.ImportFrom)):
                for alias in statement.names:
                    yield (alias.asname or alias.name).split(".")[0]
            elif isinstance(statement, (ast.ClassDef, ast.FunctionDef)):
                yield statement.name
            elif isinstance(statement, (ast.Assign, ast.AnnAssign)):
                targets = getattr(statement, "targets", [getattr(statement, "target", None)])
                yield from (target.id for target in targets if isinstance(target, ast.Name))


    def type_checking_blocks(module):
        with open(module.__file__, encoding="utf-8") as handle:
            tree = ast.parse(handle.read())
        return [
            node.body
            for node in tree.body
            if isinstance(node, ast.If)
            and ast.unparse(node.test) in ("TYPE_CHECKING", "typing.TYPE_CHECKING")
        ]


    def type_checking_names(module):
        return {name for body in type_checking_blocks(module) for name in bound_names(body)}


    def imported_module(statement, alias, package):
        if isinstance(statement, ast.Import):
            return alias.name
        return importlib.util.resolve_name("." * statement.level + (statement.module or ""), package)


    def bind_type_checking_imports(module):
        package = module.__name__ if hasattr(module, "__path__") else module.__package__
        for body in type_checking_blocks(module):
            for statement in flat_statements(body):
                if not isinstance(statement, (ast.Import, ast.ImportFrom)):
                    continue
                for alias in statement.names:
                    source = imported_module(statement, alias, package)
                    if source.split(".")[0] == "django_stubs_ext":
                        continue
                    single = ast.Module(
                        body=[type(statement)(**{**vars(statement), "names": [alias]})],
                        type_ignores=[],
                    )
                    namespace = {"__name__": module.__name__, "__package__": package}
                    try:
                        exec(compile(ast.fix_missing_locations(single), module.__file__, "exec"), namespace)
                    except ImportError:
                        continue
                    name = (alias.asname or alias.name).split(".")[0]
                    bound = namespace[name]
                    if inspect.isclass(bound) or inspect.ismodule(bound):
                        vars(module).setdefault(name, bound)


    def defined_in(module, owner):
        for member in vars(owner).values():
            if isinstance(member, property):
                member = member.fget
            member = getattr(member, "__func__", member)
            if (
                inspect.isfunction(member)
                and member.__code__.co_filename == module.__file__
                and "<locals>" not in member.__qualname__
            ):
                yield member
            elif (
                inspect.isclass(member)
                and member.__module__ == module.__name__
                and member.__qualname__.startswith(getattr(owner, "__qualname__", ""))
                and "<locals>" not in member.__qualname__
            ):
                yield member
                yield from defined_in(module, member)


    for module in modules:
        bind_type_checking_imports(module)
    assert_unpatched()
    for module in modules:
        for name in type_checking_names(module):
            vars(module).setdefault(name, TypeCheckingOnly())

    failures = []
    for module in modules:
        for obj in [module, *defined_in(module, module)]:
            try:
                if inspect.isfunction(obj):
                    typing.get_type_hints(obj)
                else:
                    inspect.get_annotations(obj, eval_str=True)
            except Exception as exc:
                label = getattr(obj, "__qualname__", "<module>")
                failures.append(f"{module.__name__}:{label}: {type(exc).__name__}: {exc}")
    for failure in failures:
        print(failure, file=sys.stderr)
    sys.exit(1 if failures else 0)
    """,
)


def _run_without_django_stubs_ext(script: str) -> None:
    env = {key: value for key, value in os.environ.items() if key != "DJANGO_SETTINGS_MODULE"}
    run_in_fresh_process(script, fakeshop=False, env=env, timeout=120)


def test_every_module_imports_without_django_stubs_ext_patch() -> None:
    """Verify every package module imports in a process ``django_stubs_ext`` never patched.

    The fakeshop settings every test loads call ``django_stubs_ext.monkeypatch()``,
    which makes ``Prefetch``, ``Field``, ``Options``, ``ModelAdmin`` and the rest
    subscriptable at runtime; a consumer's process has no such patch, so an eager
    ``Prefetch[str]`` at module level passes the suite and raises ``TypeError`` at
    the consumer's import. The subprocess configures a bare Django (no fakeshop
    settings), asserts the patch is absent, then imports every package module.
    ``debug_toolbar`` and ``STATIC_URL`` are there because
    ``middleware.debug_toolbar`` refuses to import without the app installed.
    On 3.10-3.13 it is also the runtime catch for an eager annotation naming a
    ``TYPE_CHECKING``-only import (ruff ``TC004`` is the static one).
    """
    _run_without_django_stubs_ext(_UNPATCHED_IMPORT)


def test_annotations_evaluate_without_django_stubs_ext_patch() -> None:
    """Verify every package annotation evaluates in a process ``django_stubs_ext`` never patched.

    ``from __future__ import annotations`` (and lazy annotations on 3.14) defer a
    ``Prefetch[str]`` annotation until something introspects it, so the same
    unpatched-subscript ``TypeError`` waits for ``typing.get_type_hints``, or for a
    builtin generic the floor interpreter lacks. Functions go through
    ``typing.get_type_hints``; modules and classes through
    ``inspect.get_annotations(eval_str=True)``, which reads a class's own
    annotations instead of walking third-party bases. A name bound only under a
    module-level ``if TYPE_CHECKING:`` is absent at runtime by design. Each such
    import, nested ``if`` and ``try`` branches included, that resolves at runtime
    (one alias at a time, in the module's package) to a class or a module binds the
    real object, so ``Options[Model]`` behind a
    ``TYPE_CHECKING``-only ``Options`` fails exactly as it would once the import
    moves to runtime; ``django_stubs_ext`` is never imported, and the process is
    asserted unpatched again after the binding. Every other such name (an import
    that raises ``ImportError``, a non-class object, an alias or class defined in
    the block) is replaced by a permissive stand-in and evaluation continues past
    it; any other ``NameError`` fails. Function-local classes are skipped: their
    annotations close over a scope no module namespace holds.
    """
    _run_without_django_stubs_ext(_ANNOTATION_CHECK)


_SUBSCRIPT_HOOK_CHECK = textwrap.dedent(
    """
    def resolve(target):
        parts = target.split(".")
        for cut in range(len(parts), 0, -1):
            try:
                found = importlib.import_module(".".join(parts[:cut]))
            except ModuleNotFoundError:
                continue
            for name in parts[cut:]:
                found = getattr(found, name)
            return found
        raise ModuleNotFoundError(target)


    def has_subscript_hook(found):
        # CPython's subscript dispatch: the type's ``__getitem__``, then a class's
        # ``__class_getitem__``, with ``type`` itself special-cased.
        if found is type or hasattr(type(found), "__getitem__"):
            return True
        return isinstance(found, type) and hasattr(found, "__class_getitem__")


    def exists(target):
        try:
            resolve(target)
        except AttributeError:
            return False
        return True


    def expected(verdict):
        # A ``(major, minor)`` verdict: the hook exists from that Python on.
        return verdict if isinstance(verdict, bool) else sys.version_info[:2] >= verdict


    assert_unpatched()
    wrong = [
        f"{target}: SUBSCRIPTABLE {verdict}, runtime {has_subscript_hook(resolve(target))}"
        for target, verdict in subscriptable.items()
        if has_subscript_hook(resolve(target)) is not expected(verdict)
    ]
    wrong += [f"{target}: CHECKER_ONLY, yet defined at runtime" for target in checker_only if exists(target)]
    assert_unpatched()
    for line in wrong:
        print(line, file=sys.stderr)
    sys.exit(1 if wrong else 0)
    """,
)


def test_annotation_subscript_tables_match_runtime_without_django_stubs_ext_patch() -> None:
    """Verify the annotation-subscript gate's tables in a process ``django_stubs_ext`` never patched.

    ``scripts/check_annotation_subscripts.py`` refuses a package annotation by
    ``SUBSCRIPTABLE``, which records whether each subscripted target has a runtime
    subscript hook (its type's ``__getitem__``, or a class's ``__class_getitem__``)
    without the patch, or the Python it gains one in, and passes a ``CHECKER_ONLY``
    target, a package class defined only under ``if TYPE_CHECKING:``. Every
    ``SUBSCRIPTABLE`` row is resolved by import and its verdict compared, and every
    ``CHECKER_ONLY`` row must have no runtime object, so each CI cell, the floor and the
    latest included, re-audits both.
    """
    _run_without_django_stubs_ext(
        _UNPATCHED_IMPORT
        + f"subscriptable = {dict(SUBSCRIPTABLE)!r}\n"
        + f"checker_only = {sorted(CHECKER_ONLY)!r}\n"
        + _SUBSCRIPT_HOOK_CHECK,
    )
