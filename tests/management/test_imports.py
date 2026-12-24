"""Package tests for management-command import helpers' CommandError wrapping.

``import_or_command_error``, ``import_module_symbol_or_command_error``, and
``import_string_or_command_error`` translate ``ImportError`` / ``AttributeError``
to ``CommandError`` with ``__cause__`` preserved, reject empty/relative selectors
before ``importlib`` raises an unrelated type, and must not swallow a consumer
module's ``ValueError``. Command-level twins live in
``examples/fakeshop/tests/test_export_schema.py`` (malformed / unimportable
selectors) and ``examples/fakeshop/tests/test_inspect_django_type.py`` (dotted
path and ``--schema`` selector failures). Those rows do not pin the ValueError
passthrough.
"""

import importlib
import sys
from pathlib import Path
from types import ModuleType
from typing import NoReturn

import pytest
from django.core.management import CommandError

from django_strawberry_framework.management.commands._imports import (
    import_module_symbol_or_command_error,
    import_or_command_error,
    import_string_or_command_error,
)
from django_strawberry_framework.utils._narrowing import read_attr
from tests._idioms import stub_module


def test_import_or_command_error_passes_through_return_value() -> None:
    sentinel = object()
    assert import_or_command_error(lambda: sentinel) is sentinel


def test_import_or_command_error_wraps_import_error() -> None:
    original = ImportError("No module named 'nope'")

    def importer() -> NoReturn:
        raise original

    with pytest.raises(CommandError, match="No module named 'nope'") as exc_info:
        import_or_command_error(importer)
    assert exc_info.value.__cause__ is original


def test_import_or_command_error_wraps_attribute_error() -> None:
    original = AttributeError("module 'm' has no attribute 'x'")

    def importer() -> NoReturn:
        raise original

    with pytest.raises(CommandError, match="has no attribute 'x'") as exc_info:
        import_or_command_error(importer)
    assert str(exc_info.value) == str(original)
    assert exc_info.value.__cause__ is original


def test_import_or_command_error_does_not_swallow_other_exceptions() -> None:
    def importer() -> NoReturn:
        raise ValueError("unrelated")

    with pytest.raises(ValueError, match="unrelated"):
        import_or_command_error(importer)


# ---------------------------------------------------------------------------
# Cases for import_module_symbol_or_command_error
# ---------------------------------------------------------------------------


def _make_module(
    monkeypatch: pytest.MonkeyPatch,
    name: str = "imports_probe_module",
) -> ModuleType:
    module = stub_module(name, schema=object())
    monkeypatch.setitem(sys.modules, name, module)
    return module


@pytest.mark.parametrize("selector", ["", ":schema"], ids=["empty", "colon-only"])
def test_import_module_symbol_or_command_error_rejects_empty_module_path(selector: str) -> None:
    # ``import_module_symbol`` reports an empty module path as ``ValueError``
    # ("Empty module name"), which the (ImportError, AttributeError) catch would
    # miss; the selector guard raises a clean CommandError before any import.
    with pytest.raises(CommandError, match="the module path is empty"):
        import_module_symbol_or_command_error(selector, default_symbol_name="schema")


@pytest.mark.parametrize(
    "selector",
    [".relative", ".relative:schema", ".a.b"],
    ids=["bare-relative", "relative-with-symbol", "dotted-relative"],
)
def test_import_module_symbol_or_command_error_rejects_relative_module_path(selector: str) -> None:
    # ``import_module_symbol`` reports a relative module path as ``TypeError``
    # (relative import without a package), also missed by the narrow catch.
    with pytest.raises(CommandError, match="relative module paths"):
        import_module_symbol_or_command_error(selector, default_symbol_name="schema")


def test_import_module_symbol_or_command_error_resolves_valid_selector(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    module = _make_module(monkeypatch)
    resolved = import_module_symbol_or_command_error(
        "imports_probe_module:schema",
        default_symbol_name="schema",
    )
    assert resolved is read_attr(module, "schema")


def test_import_module_symbol_or_command_error_applies_default_symbol_name(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    module = _make_module(monkeypatch)
    resolved = import_module_symbol_or_command_error(
        "imports_probe_module",
        default_symbol_name="schema",
    )
    assert resolved is read_attr(module, "schema")


def test_import_module_symbol_or_command_error_wraps_import_error() -> None:
    # A genuinely unimportable (but well-formed) module path still routes through
    # the ImportError -> CommandError wrapper, not the selector guard.
    with pytest.raises(CommandError, match="No module named") as exc_info:
        import_module_symbol_or_command_error(
            "definitely.not.a.real.module",
            default_symbol_name="schema",
        )
    assert isinstance(exc_info.value.__cause__, ImportError)


def test_import_module_symbol_or_command_error_preserves_symbol_lookup_valueerror(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # A ValueError raised during symbol lookup on the imported object reaches the caller unchanged.
    name = "imports_valueerror_module"

    class _Raiser:
        def __getattr__(self, item: str) -> NoReturn:
            raise ValueError("consumer schema construction blew up")

    monkeypatch.setitem(sys.modules, name, _Raiser())
    with pytest.raises(ValueError, match="consumer schema construction blew up"):
        import_module_symbol_or_command_error(f"{name}:schema", default_symbol_name="schema")


# ---------------------------------------------------------------------------
# Cases for import_string_or_command_error
# ---------------------------------------------------------------------------


def test_import_string_or_command_error_resolves_valid_path(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    module = _make_module(monkeypatch)
    resolved = import_string_or_command_error("imports_probe_module.schema")
    assert resolved is read_attr(module, "schema")


@pytest.mark.parametrize(
    "dotted_path",
    ["schema", ".schema", ".relative.schema"],
    ids=["no-module", "dot-attr", "relative-module"],
)
def test_import_string_or_command_error_rejects_malformed_module_path(dotted_path: str) -> None:
    with pytest.raises(CommandError, match=r"module path is empty|relative module paths"):
        import_string_or_command_error(dotted_path)


def test_import_string_or_command_error_wraps_import_error() -> None:
    with pytest.raises(CommandError, match="No module named") as exc_info:
        import_string_or_command_error("definitely.not.a.real.module.schema")
    assert isinstance(exc_info.value.__cause__, ImportError)


def test_import_string_or_command_error_does_not_mask_consumer_valueerror(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class _Raiser:
        def __getattr__(self, item: str) -> NoReturn:
            raise ValueError("consumer module blew up")

    monkeypatch.setitem(sys.modules, "imports_valueerror_module", _Raiser())
    with pytest.raises(ValueError, match="consumer module blew up"):
        import_string_or_command_error("imports_valueerror_module.schema")


def test_import_string_or_command_error_resolves_nested_attribute_path(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sentinel = object()

    class Outer:
        Inner = sentinel

    module = stub_module("imports_nested_module", Outer=Outer)
    monkeypatch.setitem(sys.modules, module.__name__, module)
    assert import_string_or_command_error("imports_nested_module.Outer.Inner") is sentinel


def test_import_string_or_command_error_resolves_doubly_nested_attribute_path(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sentinel = object()

    class Outer:
        class Mid:
            Deep = sentinel

    module = stub_module("imports_deeply_nested_module", Outer=Outer)
    monkeypatch.setitem(sys.modules, module.__name__, module)
    assert (
        import_string_or_command_error("imports_deeply_nested_module.Outer.Mid.Deep") is sentinel
    )


def test_import_string_or_command_error_missing_nested_attribute_wraps_attribute_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    module = stub_module("imports_nested_missing_module", Outer=object())
    monkeypatch.setitem(sys.modules, module.__name__, module)
    with pytest.raises(CommandError, match="has no attribute 'Inner'") as exc_info:
        import_string_or_command_error("imports_nested_missing_module.Outer.Inner")
    assert isinstance(exc_info.value.__cause__, AttributeError)


def test_import_string_or_command_error_does_not_mask_foreign_module_not_found_on_walk(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class _MissingDep:
        def __getattr__(self, item: str) -> NoReturn:
            raise ModuleNotFoundError("No module named 'missing_dep_xyz'", name="missing_dep_xyz")

    monkeypatch.setitem(sys.modules, "imports_missing_dep_module", _MissingDep())
    with pytest.raises(CommandError, match="missing_dep_xyz") as exc_info:
        import_string_or_command_error("imports_missing_dep_module.schema")
    assert isinstance(exc_info.value.__cause__, ModuleNotFoundError)
    assert exc_info.value.__cause__.name == "missing_dep_xyz"


def test_import_string_or_command_error_preserves_module_body_missing_dependency(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    package = tmp_path / "imports_body_dep_pkg"
    package.mkdir()
    _ = (package / "__init__.py").write_text("", encoding="utf-8")
    _ = (package / "mod.py").write_text(
        "import missing_dep_xyz_h34\nSomeType = object()\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(sys, "path", [str(tmp_path), *sys.path])
    importlib.invalidate_caches()
    with pytest.raises(CommandError, match="missing_dep_xyz_h34") as exc_info:
        import_string_or_command_error("imports_body_dep_pkg.mod.SomeType")
    assert isinstance(exc_info.value.__cause__, ModuleNotFoundError)
    assert exc_info.value.__cause__.name == "missing_dep_xyz_h34"
    assert "imports_body_dep_pkg.mod" not in sys.modules
