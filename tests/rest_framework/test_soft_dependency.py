"""The DRF soft-dependency import guard.

Covers the ``rest_framework/__init__.py`` import guard + the root
``django_strawberry_framework.__getattr__`` plumbing:

- ``import django_strawberry_framework`` succeeds without DRF;
- every lazy root serializer-export lookup, ``import ...rest_framework``, and
  ``import ...rest_framework.sets`` ALL raise ``ImportError`` with the install hint
  when DRF is absent;
- ``from django_strawberry_framework import *`` stays DRF-free and binds no
  serializer export;
- the root ``__getattr__`` does NOT memoize any successful serializer export
  access (the guard runs again after the framework subpackage is evicted).

DRF is INSTALLED in the test env, so absence is SIMULATED via the shared
``sys.modules["rest_framework"] = None`` sentinel (``tests/_soft_dependency.py``), which
raises ``ImportError`` for the guard's import. The eviction discipline is strict -
both ``rest_framework*`` AND ``django_strawberry_framework.rest_framework*`` are evicted
and restored (the two-sided restore) so this test does not poison sibling tests that DO
use DRF - and the fixture defensively
clears the root ``SerializerMutation`` binding state. The initial root-import contract runs
in a fresh subprocess, because re-importing the already-loaded test-process module cannot
detect a newly introduced eager DRF import.
"""

from __future__ import annotations

import ast
import contextlib
import importlib
from collections.abc import Iterator
from pathlib import Path
from typing import Any, get_type_hints

import pytest

import django_strawberry_framework
from django_strawberry_framework.utils._narrowing import read_attr
from tests._soft_dependency import simulated_absence
from tests._subprocess import run_in_fresh_process

# The verified DRF floor, RE-TYPED here rather than imported: a test comparing
# ``utils/imports.py::DRF_FLOOR`` against itself could never notice the hint
# drifting. The hint interpolates the constant; the tests match the hint
# against this literal.
_HINT_SUBSTRING = "djangorestframework>=3.17.0"


@pytest.fixture
def _simulate_drf_absent() -> Iterator[None]:
    """Simulate DRF absence via the shared ``sys.modules[...] = None`` sentinel; restore on teardown.

    Evicts the framework's own ``rest_framework`` subpackage too so the module-body
    import guard re-executes on the next import (the package/sets import tests
    depend on it), and defensively clears any bound root ``SerializerMutation`` attribute
    (the non-memoizing ``__getattr__`` never binds one, but the delete keeps the absent
    path clean even if a prior test mutated globals). The two-sided restore belongs to the
    shared helper (``tests/_soft_dependency.py::evicted_modules``).
    """
    with simulated_absence(
        "rest_framework",
        "rest_framework",
        "django_strawberry_framework.rest_framework",
        parent=django_strawberry_framework,
        attr="rest_framework",
    ):
        with contextlib.suppress(AttributeError):
            delattr(django_strawberry_framework, "SerializerMutation")
        yield


def test_fresh_root_package_import_and_star_import_succeed_without_drf() -> None:
    """A fresh process imports the root and its ``__all__`` while DRF is absent."""
    script = """
import sys

sys.modules["rest_framework"] = None
import django_strawberry_framework as package

assert "django_strawberry_framework.rest_framework" not in sys.modules
namespace = {}
exec("from django_strawberry_framework import *", namespace)
assert not set(package._DRF_SOFT_EXPORTS) & namespace.keys()
try:
    package.SerializerMutation
except ImportError as exc:
    assert "djangorestframework>=3.17.0" in str(exc)
else:
    raise AssertionError("SerializerMutation must reach the DRF install guard")
"""
    run_in_fresh_process(script, fakeshop=False, timeout=15)


@pytest.mark.parametrize("name", tuple(django_strawberry_framework._DRF_SOFT_EXPORTS))
@pytest.mark.usefixtures("_simulate_drf_absent")
def test_each_root_serializer_surface_lookup_raises_install_hint(
    name: str,
) -> None:
    """Every root serializer export stays lazy and raises the guarded install hint."""
    with pytest.raises(ImportError, match=_HINT_SUBSTRING):
        getattr(django_strawberry_framework, name)


@pytest.mark.usefixtures("_simulate_drf_absent")
def test_rest_framework_package_import_raises_install_hint() -> None:
    """``import django_strawberry_framework.rest_framework`` raises the same guarded hint."""
    with pytest.raises(ImportError, match=_HINT_SUBSTRING):
        importlib.import_module("django_strawberry_framework.rest_framework")


@pytest.mark.usefixtures("_simulate_drf_absent")
def test_rest_framework_sets_import_raises_install_hint() -> None:
    """``import django_strawberry_framework.rest_framework.sets`` raises the same guarded hint."""
    with pytest.raises(ImportError, match=_HINT_SUBSTRING):
        importlib.import_module("django_strawberry_framework.rest_framework.sets")


@pytest.mark.usefixtures("_simulate_drf_absent")
def test_star_import_stays_drf_free_and_binds_no_serializer_surface() -> None:
    """``from django_strawberry_framework import *`` succeeds and binds no DRF surface."""
    namespace: dict[str, object] = {}
    exec("from django_strawberry_framework import *", namespace)  # noqa: S102 - star import is module-level syntax; literal source
    # The star import consulted ``__all__`` (DRF-free) and never tripped the guard.
    assert not set(django_strawberry_framework._DRF_SOFT_EXPORTS) & namespace.keys()
    assert "DjangoMutation" in namespace  # a normal eager export still binds


def test_other_attribute_miss_raises_attribute_error() -> None:
    """A non-``SerializerMutation`` attribute miss raises the normal ``AttributeError`` (not ImportError)."""
    with pytest.raises(AttributeError, match="DefinitelyNotAName"):
        _ = read_attr(django_strawberry_framework, "DefinitelyNotAName")


@pytest.mark.parametrize("name", tuple(django_strawberry_framework._DRF_SOFT_EXPORTS))
def test_successful_lookup_does_not_memoize(name: str) -> None:
    """Resolve a DRF export without binding it in the root module.

    The subpackage guard runs again after the framework subpackage is evicted.
    """
    with contextlib.suppress(AttributeError):
        delattr(django_strawberry_framework, name)
    exported = read_attr(django_strawberry_framework, name)
    assert exported is not None
    assert name not in vars(django_strawberry_framework)


def test_getattr_return_annotation_admits_function_valued_exports() -> None:
    """The PEP 562 hook's return annotation must not claim ``type`` for every soft export.

    Two of the ``_DRF_SOFT_EXPORTS`` targets (``register_serializer_field_converter`` /
    ``describe_serializer_input``) are plain functions, and the package ships
    ``py.typed`` (PEP 561), so a ``-> type`` return hands a type-checking consumer a
    false ``type`` for those names. ``routers.py``'s module ``__getattr__`` resolves one
    class and declares it; the root hook resolves classes and functions, so it declares
    ``Any``.
    """
    hints = get_type_hints(django_strawberry_framework.__getattr__)
    assert hints["return"] is Any
    # The runtime tie-in: two soft exports genuinely are functions, so the
    # annotation must admit non-type returns (and the names must still resolve).
    assert callable(django_strawberry_framework.register_serializer_field_converter)
    assert callable(django_strawberry_framework.describe_serializer_input)
    assert not isinstance(django_strawberry_framework.register_serializer_field_converter, type)
    assert not isinstance(django_strawberry_framework.describe_serializer_input, type)


def test_drf_soft_export_membership_is_exactly_the_six_lazy_names() -> None:
    """The lazy root serializer surface holds exactly the six documented names.

    The per-name guard / non-memoization tests parametrize FROM the table, so an
    seventh lazy entry with a valid target would extend their coverage and break
    nothing - silent surface widening. This spells the membership from the
    consumer contract (the same rationale as the eager ``__all__`` pin): adding
    or dropping a lazy export fails here.
    """
    assert set(django_strawberry_framework._DRF_SOFT_EXPORTS) == {
        "NestedSerializerConfig",
        "SerializerFieldConversion",
        "SerializerHookContext",
        "SerializerMutation",
        "describe_serializer_input",
        "register_serializer_field_converter",
    }


def test_each_lazy_export_has_its_type_checking_import() -> None:
    """The ``TYPE_CHECKING`` block imports every lazy export, re-exported, from its table module.

    ``__getattr__`` returns ``Any``, so a lazy name the block misses (or imports from another
    module) reaches a consumer's checker as ``Any`` while the import still works at run time.
    """
    tree = ast.parse(Path(str(django_strawberry_framework.__file__)).read_text(encoding="utf-8"))
    statements = [
        statement
        for node in tree.body
        if isinstance(node, ast.If) and ast.unparse(node.test) == "TYPE_CHECKING"
        for statement in node.body
    ]
    imports = [statement for statement in statements if isinstance(statement, ast.ImportFrom)]
    assert [ast.unparse(statement) for statement in statements if statement not in imports] == []
    assert [
        ast.unparse(statement)
        for statement in imports
        if any(alias.asname != alias.name for alias in statement.names)
    ] == []
    imported = {
        alias.name: "." * statement.level + (statement.module or "")
        for statement in imports
        for alias in statement.names
    }
    assert imported == django_strawberry_framework._DRF_SOFT_EXPORTS
