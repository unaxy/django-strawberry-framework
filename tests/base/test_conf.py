"""Package settings-reader tests for DJANGO_STRAWBERRY_FRAMEWORK.

The ``Settings`` class internals a GraphQL request cannot express: the live
read from ``django.conf.settings``, singleton identity, dunder probes,
the recursion guard, wrong-shape rejection, and the thin reader
helpers' Python return values. Request-shaped consequences of keys a query
can turn live in ``examples/fakeshop/test_query/test_transport_api.py`` (body
cap, a non-mapping project dict on GET, ``None`` as empty settings,
``APPLY_UPSTREAM_PATCHES``), ``test_library_api.py`` (``HIDE_FLAT_FILTERS``),
``test_single_parent_fastpath_api.py``, ``test_client_api.py``
(``TESTING_ENDPOINT``), and ``test_products_api.py``
(``RELAY_GLOBALID_STRATEGY``). ``test_error_policy_api.py`` and
``test_resource_policy_api.py`` pin the ``DjangoSchema(...)`` kwarg path,
which outranks ``ERROR_POLICY`` / ``RESOURCE_POLICY``; those settings keys
have no live pin. Constructor precedence lives in
``tests/test_error_policy.py`` and ``tests/test_resource_policy.py``.
``MAX_FLAT_FILTERS`` is read when a filter set's expansion builds, not per
request; its limit and validation rows live in ``tests/filters/test_sets.py``.
"""

from collections.abc import Callable, Iterator, Mapping
from functools import partial
from types import MappingProxyType
from typing import NoReturn

import pytest
import pytest_django
from typing_extensions import override

from django_strawberry_framework import conf
from django_strawberry_framework.conf import (
    Settings,
    error_policy_setting,
    hide_flat_filters_setting,
    max_flat_filters_setting,
    max_request_body_bytes_setting,
    nested_connection_strategy_setting,
    relay_globalid_strategy_setting,
    resource_policy_setting,
    testing_endpoint_setting,
    upstream_patches_enabled,
)
from django_strawberry_framework.conf import settings as bound_settings
from django_strawberry_framework.exceptions import ConfigurationError
from django_strawberry_framework.utils._narrowing import read_attr
from tests._idioms import ClaimsClassBase, ClassReadRaises

_PATCH_DEPENDENCIES = sorted(conf.UPSTREAM_PATCH_DEPENDENCIES)

# ---------------------------------------------------------------------------
# Settings.__getattr__
# ---------------------------------------------------------------------------


def test_settings_invalid_attribute_raises(settings: pytest_django.Settings) -> None:
    settings.DJANGO_STRAWBERRY_FRAMEWORK = {}
    with pytest.raises(AttributeError, match="Invalid setting: `BOGUS`"):
        _ = conf.settings.BOGUS


def test_settings_returns_user_setting_when_provided(settings: pytest_django.Settings) -> None:
    settings.DJANGO_STRAWBERRY_FRAMEWORK = {"FILTER_KEY": "where"}
    assert conf.settings.FILTER_KEY == "where"


# ---------------------------------------------------------------------------
# Settings.user_settings: live read and normalization
# ---------------------------------------------------------------------------


def test_settings_user_settings_accepts_mapping_values(settings: pytest_django.Settings) -> None:
    settings.DJANGO_STRAWBERRY_FRAMEWORK = MappingProxyType({"X": "y"})
    assert conf.settings.user_settings == {"X": "y"}


def test_settings_user_settings_falsy_falls_back_to_empty_dict(
    settings: pytest_django.Settings,
) -> None:
    """``None`` normalizes to ``{}`` on ``Settings.user_settings``.

    The request-shaped half (``/graphql/`` still serves under
    ``override_settings(DJANGO_STRAWBERRY_FRAMEWORK=None)``) lives in
    ``test_transport_api.py::test_a_none_framework_dict_still_serves_on_get``.
    """
    settings.DJANGO_STRAWBERRY_FRAMEWORK = None
    s = Settings()
    assert s.user_settings == {}


# ---------------------------------------------------------------------------
# Live reads under override_settings and pytest-django
# ---------------------------------------------------------------------------


def test_bound_settings_reference_follows_every_change(settings: pytest_django.Settings) -> None:
    """A reference bound via ``from .conf import settings`` sees every change.

    The module global is never rebound and the object keeps no copy, so the
    docstring's recommended import pattern reads the live value under
    ``override_settings`` / ``pytest-django``'s ``settings`` fixture.
    """
    settings.DJANGO_STRAWBERRY_FRAMEWORK = {"FILTER_KEY": "first"}
    assert bound_settings.FILTER_KEY == "first"
    settings.DJANGO_STRAWBERRY_FRAMEWORK = {"FILTER_KEY": "second"}
    assert bound_settings.FILTER_KEY == "second"
    assert bound_settings is conf.settings


# ---------------------------------------------------------------------------
# Dunder lookups and the recursion guard
# ---------------------------------------------------------------------------


def test_settings_dunder_lookup_raises_plain_attributeerror() -> None:
    """Dunder probes from introspection tools must not surface as 'Invalid setting'."""
    s = Settings()
    with pytest.raises(AttributeError) as exc:
        _ = s.__wrapped__
    assert "Invalid setting" not in str(exc.value)


def test_settings_normalization_attribute_error_does_not_recurse(
    settings: pytest_django.Settings,
) -> None:
    """An AttributeError from the ``user_settings`` read must not recurse through __getattr__."""

    class RaisingIter(Mapping[str, object]):
        @override
        def __getitem__(self, key: str) -> int:
            return 1

        @override
        def __iter__(self) -> NoReturn:
            raise AttributeError("Simulated normalization AttributeError")

        @override
        def __len__(self) -> int:
            return 1

    settings.DJANGO_STRAWBERRY_FRAMEWORK = RaisingIter()
    s = Settings()
    with pytest.raises(AttributeError, match="user_settings"):
        _ = s.SOME_KEY


# ---------------------------------------------------------------------------
# upstream_patches_enabled (APPLY_UPSTREAM_PATCHES toggle)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("dependency", _PATCH_DEPENDENCIES, ids=_PATCH_DEPENDENCIES)
def test_upstream_patches_enabled_defaults_true_when_key_absent(
    settings: pytest_django.Settings,
    dependency: str,
) -> None:
    """Missing key (or whole dict) -> ``True``: consumers opt out, not in."""
    settings.DJANGO_STRAWBERRY_FRAMEWORK = {}
    assert upstream_patches_enabled(dependency) is True


@pytest.mark.parametrize("dependency", _PATCH_DEPENDENCIES, ids=_PATCH_DEPENDENCIES)
def test_upstream_patches_enabled_true_when_set_true(
    settings: pytest_django.Settings,
    dependency: str,
) -> None:
    settings.DJANGO_STRAWBERRY_FRAMEWORK = {"APPLY_UPSTREAM_PATCHES": True}
    assert upstream_patches_enabled(dependency) is True


@pytest.mark.parametrize("dependency", _PATCH_DEPENDENCIES, ids=_PATCH_DEPENDENCIES)
def test_upstream_patches_enabled_false_when_set_false(
    settings: pytest_django.Settings,
    dependency: str,
) -> None:
    """The plain global ``False`` turns every dependency's patches off."""
    settings.DJANGO_STRAWBERRY_FRAMEWORK = {"APPLY_UPSTREAM_PATCHES": False}
    assert upstream_patches_enabled(dependency) is False


def test_upstream_patches_enabled_mapping_opts_out_per_dependency(
    settings: pytest_django.Settings,
) -> None:
    """A mapping disables the named dependency."""
    settings.DJANGO_STRAWBERRY_FRAMEWORK = {"APPLY_UPSTREAM_PATCHES": {"strawberry": False}}
    assert upstream_patches_enabled("strawberry") is False


@pytest.mark.parametrize("dependency", _PATCH_DEPENDENCIES, ids=_PATCH_DEPENDENCIES)
def test_upstream_patches_enabled_empty_mapping_keeps_every_patch_on(
    settings: pytest_django.Settings,
    dependency: str,
) -> None:
    """An empty mapping is "no opt-outs", identical to the missing key."""
    settings.DJANGO_STRAWBERRY_FRAMEWORK = {"APPLY_UPSTREAM_PATCHES": {}}
    assert upstream_patches_enabled(dependency) is True


def test_upstream_patches_enabled_mapping_accepts_non_dict_mappings(
    settings: pytest_django.Settings,
) -> None:
    """Any ``Mapping`` works, mirroring ``Settings.user_settings``'s contract."""
    settings.DJANGO_STRAWBERRY_FRAMEWORK = {
        "APPLY_UPSTREAM_PATCHES": MappingProxyType({"strawberry": False}),
    }
    assert upstream_patches_enabled("strawberry") is False


@pytest.mark.parametrize(
    ("mapping", "match"),
    [
        # A typo'd dependency name must not silently keep patching; the whole mapping
        # is validated on every read, so the raise fires even though the requested
        # dependency itself is spelled correctly.
        pytest.param({"stawberry": False}, "stawberry", id="unknown_mapping_name"),
        # ``"false"`` must fail loud, not silently invert intent.
        pytest.param({"strawberry": "false"}, "must be a bool", id="non_bool_mapping_value"),
    ],
)
def test_upstream_patches_enabled_rejects_a_malformed_mapping(
    settings: pytest_django.Settings,
    mapping: dict[str, object],
    match: str,
) -> None:
    """A malformed ``APPLY_UPSTREAM_PATCHES`` mapping raises ``ConfigurationError`` on read."""
    settings.DJANGO_STRAWBERRY_FRAMEWORK = {"APPLY_UPSTREAM_PATCHES": mapping}
    with pytest.raises(ConfigurationError, match=match):
        upstream_patches_enabled("strawberry")


def test_upstream_patches_enabled_rejects_non_string_mapping_key(
    settings: pytest_django.Settings,
) -> None:
    """A non-string mapping key gets the ``ConfigurationError`` framing, not a ``TypeError``.

    Mixed unorderable key types (``{1: False, "x": False}``) once leaked
    ``TypeError: '<' not supported`` from the unknown-name framing's
    ``sorted()`` while building the error message; the key-type guard runs
    first (the ``types/base.py::_validate_relation_shapes`` precedent) so the
    docstring-promised ``ConfigurationError`` fires instead.
    """
    settings.DJANGO_STRAWBERRY_FRAMEWORK = {"APPLY_UPSTREAM_PATCHES": {1: False, "x": False}}
    with pytest.raises(ConfigurationError, match="dependency name strings"):
        upstream_patches_enabled("strawberry")


@pytest.mark.parametrize(
    "value",
    [
        "false",
        0,
        1,
        None,
    ],
    ids=[
        "string-false",
        "zero",
        "one",
        "none",
    ],
)
def test_upstream_patches_enabled_rejects_non_bool_non_mapping_value(
    settings: pytest_django.Settings,
    value: str | int | None,
) -> None:
    """A non-bool/non-mapping top-level value fails loud.

    A ``bool()`` coercion would silently accept wrong shapes: a
    ``"false"`` string is truthy and would ENABLE the patches; ``0``/``1``
    would silently coerce. An explicit ``None`` is a per-key value, not the
    missing-key case, so it is rejected like any other wrong shape.
    """
    settings.DJANGO_STRAWBERRY_FRAMEWORK = {"APPLY_UPSTREAM_PATCHES": value}
    with pytest.raises(ConfigurationError, match="bool or a mapping"):
        upstream_patches_enabled("strawberry")


def test_upstream_patches_enabled_rejects_unknown_dependency_argument() -> None:
    """The gate call sites and ``UPSTREAM_PATCH_DEPENDENCIES`` cannot drift.

    A future patch module whose ``apply()`` passes a name missing from the
    constant would otherwise be silently un-opt-out-able; the internal-API
    guard fails loud at the first gate read instead.
    """
    with pytest.raises(ValueError, match="unknown_dependency"):
        upstream_patches_enabled("unknown_dependency")


# ---------------------------------------------------------------------------
# testing_endpoint_setting pytest-collection guard
# ---------------------------------------------------------------------------


def test_testing_endpoint_setting_carries_pytest_collection_guard() -> None:
    """The reader's ``test*``-matching name must never be collected as a test.

    Self-proving: this module imports ``testing_endpoint_setting`` UNALIASED,
    so if the ``__test__ = False`` guard is ever dropped, pytest collects the
    function, its ``str`` return trips ``PytestReturnNotNoneWarning``, and
    the suite fails under ``filterwarnings = error`` at this very import.
    """
    assert read_attr(testing_endpoint_setting, "__test__") is False


@pytest.mark.parametrize(
    ("key", "reader", "value"),
    [
        pytest.param(
            "NESTED_CONNECTION_STRATEGY",
            nested_connection_strategy_setting,
            5,
            id="nested-strategy",
        ),
        pytest.param("TESTING_ENDPOINT", testing_endpoint_setting, None, id="testing-endpoint"),
        pytest.param("HIDE_FLAT_FILTERS", hide_flat_filters_setting, 1, id="flat-filters"),
        pytest.param(
            "RELAY_GLOBALID_STRATEGY",
            relay_globalid_strategy_setting,
            5,
            id="globalid-strategy",
        ),
        pytest.param(
            "MAX_REQUEST_BODY_BYTES",
            max_request_body_bytes_setting,
            "1024",
            id="body-cap",
        ),
    ],
)
def test_setting_reader_helpers_return_wrong_typed_values_verbatim(
    settings: pytest_django.Settings,
    key: str,
    reader: Callable[[], object],
    value: object,
) -> None:
    """Each thin reader returns the exact wrong-typed setting for its downstream validator."""
    settings.DJANGO_STRAWBERRY_FRAMEWORK = {key: value}
    assert reader() is value


# ---------------------------------------------------------------------------
# Reads after django.conf mutates without setting_changed
# ---------------------------------------------------------------------------


def test_delattr_restores_every_reader_default(settings: pytest_django.Settings) -> None:
    """``del settings.DJANGO_STRAWBERRY_FRAMEWORK`` returns every reader to its default.

    pytest-django's ``settings`` fixture deletes the key on a
    ``UserSettingsHolder`` without emitting ``setting_changed`` for that key;
    the next read finds no key and answers empty settings. Every accessor with
    a default belongs in this enumeration: a key added without a row here is
    never checked after the delete.
    """
    settings.DJANGO_STRAWBERRY_FRAMEWORK = {
        "FILTER_KEY": "x",
        "APPLY_UPSTREAM_PATCHES": False,
        "NESTED_CONNECTION_STRATEGY": "eager",
        "SINGLE_PARENT_FAST_PATH": False,
        "TESTING_ENDPOINT": "/custom/",
        "HIDE_FLAT_FILTERS": True,
        "RELAY_GLOBALID_STRATEGY": "type",
        "MAX_REQUEST_BODY_BYTES": 4096,
        "MAX_FLAT_FILTERS": 25,
        "RESOURCE_POLICY": {"max_query_depth": 5},
        "ERROR_POLICY": {"enabled": False},
    }
    assert conf.settings.FILTER_KEY == "x"
    assert upstream_patches_enabled("strawberry") is False
    assert nested_connection_strategy_setting() == "eager"
    assert conf.settings.SINGLE_PARENT_FAST_PATH is False
    assert testing_endpoint_setting() == "/custom/"
    assert hide_flat_filters_setting() is True
    assert relay_globalid_strategy_setting() == "type"
    assert max_request_body_bytes_setting() == 4096
    assert max_flat_filters_setting() == 25
    assert resource_policy_setting() == {"max_query_depth": 5}
    assert error_policy_setting() == {"enabled": False}

    del settings.DJANGO_STRAWBERRY_FRAMEWORK

    assert conf.settings.user_settings == {}
    with pytest.raises(AttributeError, match="Invalid setting: `FILTER_KEY`"):
        _ = conf.settings.FILTER_KEY
    assert upstream_patches_enabled("strawberry") is True
    assert nested_connection_strategy_setting() == "windowed"
    assert testing_endpoint_setting() == "/graphql/"
    assert hide_flat_filters_setting() is False
    assert relay_globalid_strategy_setting() is None
    assert max_request_body_bytes_setting() == 1_048_576
    assert max_flat_filters_setting() == 10_000
    assert resource_policy_setting() is None
    assert error_policy_setting() is None


@pytest.mark.parametrize(
    (
        "key",
        "reader",
        "default",
        "value",
    ),
    [
        pytest.param(
            "NESTED_CONNECTION_STRATEGY",
            nested_connection_strategy_setting,
            "windowed",
            "in_memory",
            id="nested-strategy",
        ),
        pytest.param(
            "TESTING_ENDPOINT",
            testing_endpoint_setting,
            "/graphql/",
            "/api/graphql/",
            id="testing-endpoint",
        ),
        pytest.param(
            "HIDE_FLAT_FILTERS",
            hide_flat_filters_setting,
            False,
            True,
            id="flat-filters",
        ),
        pytest.param(
            "RELAY_GLOBALID_STRATEGY",
            relay_globalid_strategy_setting,
            None,
            "type+model",
            id="globalid-strategy",
        ),
        pytest.param(
            "MAX_REQUEST_BODY_BYTES",
            max_request_body_bytes_setting,
            1048576,
            8192,
            id="body-cap",
        ),
        pytest.param("MAX_FLAT_FILTERS", max_flat_filters_setting, 10000, 50, id="flat-cap"),
        pytest.param(
            "RESOURCE_POLICY",
            resource_policy_setting,
            None,
            {"max_page_size": 20},
            id="resource-policy",
        ),
        pytest.param(
            "ERROR_POLICY",
            error_policy_setting,
            None,
            {"enabled": True},
            id="error-policy",
        ),
    ],
)
def test_setting_reader_helpers_default_and_override_values(
    settings: pytest_django.Settings,
    key: str,
    reader: Callable[[], object],
    default: object,
    value: object,
) -> None:
    """Each reader follows a default-to-explicit settings replacement."""
    settings.DJANGO_STRAWBERRY_FRAMEWORK = {}
    actual = reader()
    assert type(actual) is type(default)
    assert actual == default
    settings.DJANGO_STRAWBERRY_FRAMEWORK = {key: value}
    actual = reader()
    assert type(actual) is type(value)
    assert actual == value


def test_a_bad_live_value_fails_loud_on_every_read(settings: pytest_django.Settings) -> None:
    """A non-mapping assigned after a good read fails on every read after it.

    The assignment itself raises nothing (no receiver validates it); each read
    takes the live value, so none answers from the earlier good mapping.
    """
    settings.DJANGO_STRAWBERRY_FRAMEWORK = {"FILTER_KEY": "good"}
    assert conf.settings.FILTER_KEY == "good"
    settings.DJANGO_STRAWBERRY_FRAMEWORK = ["bad"]
    with pytest.raises(ConfigurationError, match="must be a mapping"):
        _ = conf.settings.user_settings
    with pytest.raises(ConfigurationError, match="must be a mapping"):
        _ = conf.settings.FILTER_KEY


# ---------------------------------------------------------------------------
# Wrong shapes reject typed; hostile metadata never runs; iteration errors propagate
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("case", "message"),
    [
        pytest.param(
            "mapping",
            "`DJANGO_STRAWBERRY_FRAMEWORK` must be a mapping or None; got str.",
            id="mapping",
        ),
        pytest.param(
            "value",
            "`APPLY_UPSTREAM_PATCHES['strawberry']` must be a bool; got str.",
            id="dependency-value",
        ),
        pytest.param(
            "key",
            "`APPLY_UPSTREAM_PATCHES` keys must be dependency name strings; got 1.",
            id="dependency-key",
        ),
    ],
)
def test_setting_rejection_messages_are_pinned(
    settings: pytest_django.Settings,
    case: str,
    message: str,
) -> None:
    """Each independent normalization failure retains its own exact diagnostic."""
    operation: Callable[[], object]
    if case == "mapping":
        settings.DJANGO_STRAWBERRY_FRAMEWORK = "bad"
        operation = partial(getattr, conf.settings, "user_settings")
    else:
        value = {"strawberry": "no"} if case == "value" else {1: False}
        settings.DJANGO_STRAWBERRY_FRAMEWORK = {"APPLY_UPSTREAM_PATCHES": value}
        operation = partial(upstream_patches_enabled, "strawberry")
    with pytest.raises(ConfigurationError) as error:
        operation()
    assert str(error.value) == message


def test_normalize_mapping_iteration_error_propagates(settings: pytest_django.Settings) -> None:
    """``dict(value)`` runs the mapping's own iteration; what it raises propagates."""

    class RaisingIter(Mapping[str, object]):
        @override
        def __getitem__(self, key: str) -> int:
            return 1

        @override
        def __iter__(self) -> NoReturn:
            raise RuntimeError("iteration boom")

        @override
        def __len__(self) -> int:
            return 1

    settings.DJANGO_STRAWBERRY_FRAMEWORK = RaisingIter()
    with pytest.raises(RuntimeError, match="iteration boom"):
        _ = conf.settings.user_settings


def test_normalize_hostile_iter_raising_configurationerror_propagates(
    settings: pytest_django.Settings,
) -> None:
    """A ``ConfigurationError`` from ``dict(value)`` must propagate without wrapping."""

    class HostileConfigError(Mapping[str, object]):
        @override
        def __getitem__(self, key: str) -> NoReturn:
            raise ConfigurationError("hostile config boom")

        @override
        def __iter__(self) -> Iterator[str]:
            yield "x"

        @override
        def __len__(self) -> int:
            return 1

    settings.DJANGO_STRAWBERRY_FRAMEWORK = HostileConfigError()
    with pytest.raises(ConfigurationError, match="hostile config boom"):
        _ = conf.settings.user_settings


def test_normalize_dict_subclass_is_copied_to_a_plain_dict(
    settings: pytest_django.Settings,
) -> None:
    """A ``dict`` subclass is copied into a plain ``dict`` whose lookup is the base one."""

    class OverridingDict(dict[str, object]):
        @override
        def __getitem__(self, key: str) -> NoReturn:
            raise RuntimeError("override ran")

    d = OverridingDict({"A": 1})
    settings.DJANGO_STRAWBERRY_FRAMEWORK = d
    normalized = conf.settings.user_settings
    assert type(normalized) is dict
    assert normalized["A"] == 1
    assert conf.settings.A == 1


def test_upstream_patches_enabled_liar_bool_is_not_bool(settings: pytest_django.Settings) -> None:
    """``__class__``-spoofing liar that passes ``isinstance(..., bool)`` must not disable patches."""

    class LiarMapping(ClaimsClassBase, Mapping[str, object]):
        claimed = bool

        @override
        def __getitem__(self, key: str) -> bool:
            return False

        @override
        def __iter__(self) -> Iterator[str]:
            return iter([])

        @override
        def __len__(self) -> int:
            return 0

        def __bool__(self) -> bool:
            return False

    liar = LiarMapping()
    assert isinstance(liar, bool)  # spoof works
    assert type(liar) is not bool
    settings.DJANGO_STRAWBERRY_FRAMEWORK = {"APPLY_UPSTREAM_PATCHES": liar}
    # Empty liar mapping -> defensive copy is {} -> defaults to True (not disabled)
    assert upstream_patches_enabled("strawberry") is True

    class LiarScalar(ClaimsClassBase):
        claimed = bool

        def __bool__(self) -> bool:
            return False

    liar2 = LiarScalar()
    assert isinstance(liar2, bool)
    assert type(liar2) is not bool
    settings.DJANGO_STRAWBERRY_FRAMEWORK = {"APPLY_UPSTREAM_PATCHES": liar2}
    with pytest.raises(ConfigurationError, match="bool or a mapping"):
        upstream_patches_enabled("strawberry")


def test_upstream_patches_mapping_iteration_error_propagates(
    settings: pytest_django.Settings,
) -> None:
    """The one copy of the toggle mapping runs its own iteration; what it raises propagates."""

    class RaisingIter(Mapping[str, object]):
        @override
        def __getitem__(self, key: str) -> bool:
            return True

        @override
        def __iter__(self) -> NoReturn:
            raise RuntimeError("iteration boom")

        @override
        def __len__(self) -> int:
            return 1

    settings.DJANGO_STRAWBERRY_FRAMEWORK = {"APPLY_UPSTREAM_PATCHES": RaisingIter()}
    with pytest.raises(RuntimeError, match="iteration boom"):
        upstream_patches_enabled("strawberry")


def test_upstream_patches_enabled_hostile_key_isinstance_becomes_configurationerror(
    settings: pytest_django.Settings,
) -> None:
    """A key whose ``__class__`` read raises is classified by its real class and rejected."""
    # Need a mapping whose key is hostile; dict() will preserve that key object
    hostile_key = ClassReadRaises(message="hostile __class__ boom")

    class HostileMapping(dict[object, object]):
        def __init__(self) -> None:
            super().__init__({hostile_key: True})

    settings.DJANGO_STRAWBERRY_FRAMEWORK = {"APPLY_UPSTREAM_PATCHES": HostileMapping()}
    with pytest.raises(ConfigurationError, match="dependency name strings"):
        upstream_patches_enabled("strawberry")
