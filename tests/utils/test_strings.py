"""String utility tests for Pascal case conversion and Django lookup-path flattening.

The live naming test checks generated operator bag names by introspection. See
``examples/fakeshop/test_query/test_filter_declarations_api.py::test_filter_input_names_preserve_digit_and_underscore_boundaries_over_http``.
"""

from collections.abc import Callable
from typing import NoReturn

import pytest
from django.utils.functional import SimpleLazyObject
from typing_extensions import override

from django_strawberry_framework.exceptions import ConfigurationError
from django_strawberry_framework.utils.strings import (
    check_graphql_name,
    flatten_lookup_path,
    pascal_case,
)
from tests._idioms import ClaimsClass, ClassReadRaises


class _HostileString(str):
    """A string subclass whose ordinary operations cannot be trusted."""

    @override
    def __hash__(self) -> int:
        raise RuntimeError("hostile hash")

    @override
    def split(self, *args: object, **kwargs: object) -> NoReturn:
        raise RuntimeError("hostile split")

    @override
    def replace(self, *args: object, **kwargs: object) -> NoReturn:
        raise RuntimeError("hostile replace")

    @override
    def __str__(self) -> str:
        raise RuntimeError("hostile string")


def test_pascal_case_handles_snake_case_inputs() -> None:
    assert pascal_case("status") == "Status"
    assert pascal_case("is_active") == "IsActive"
    assert pascal_case("payment_method") == "PaymentMethod"
    assert pascal_case("http_server") == "HttpServer"
    assert pascal_case("http2_server") == "Http2Server"
    assert pascal_case("field2") == "Field2"
    # Underscore-before-digit is retained so ``field_2`` / ``field2`` stay distinct
    # GraphQL type-name stems for operator bags and choice enums.
    assert pascal_case("field_2") == "Field_2"
    assert pascal_case("my_HTTP_response") == "MyHttpResponse"
    # Preserving edge underscores keeps ``price``, ``price_``, and ``_price``
    # distinct when they name generated operator bags and choice enums.
    assert pascal_case("_leading") == "_Leading"
    assert pascal_case("trailing_") == "Trailing_"
    assert pascal_case("_price_") == "_Price_"
    assert pascal_case("___x_foo") == "___XFoo"
    # Interior runs still collapse: a LOOKUP_SEP boundary never survives into
    # a generated identifier and Django forbids ``__`` in model field names.
    assert pascal_case("double__underscore") == "DoubleUnderscore"


def test_pascal_case_empty_output_edges() -> None:
    # The helper returns an empty stem. The set type-name builder raises
    # ConfigurationError when it receives that stem.
    assert pascal_case("") == ""
    assert pascal_case("_") == ""


def test_flatten_lookup_path_flattens_every_lookup_sep() -> None:
    """LOOKUP_SEP never survives into a generated identifier."""
    assert flatten_lookup_path("name") == "name"
    assert flatten_lookup_path("category__name") == "category_name"
    assert flatten_lookup_path("entries__property__category__name") == (
        "entries_property_category_name"
    )
    assert flatten_lookup_path("a____b") == "a_b"
    assert flatten_lookup_path("a____b") == flatten_lookup_path(flatten_lookup_path("a____b"))


def test_string_helpers_normalize_hostile_string_subclasses() -> None:
    """Hostile subclass overrides cannot escape through helper internals."""
    assert pascal_case(_HostileString("is_private")) == "IsPrivate"
    assert flatten_lookup_path(_HostileString("category__name")) == "category_name"


@pytest.mark.parametrize(
    "helper",
    [pascal_case, flatten_lookup_path],
)
def test_string_helpers_reject_non_string_inputs(helper: Callable[[str], object]) -> None:
    """Malformed helper inputs fail with the package's typed configuration error."""
    with pytest.raises(ConfigurationError) as exc:
        # basedpyright: a non-string input is the bad value the helper must reject
        helper(42)  # pyright: ignore[reportArgumentType]
    assert str(exc.value) == "String helper input must be a string; got int."


@pytest.mark.parametrize(
    "helper",
    [pascal_case, flatten_lookup_path],
)
@pytest.mark.parametrize(
    ("value", "type_name"),
    [
        pytest.param(ClassReadRaises(RuntimeError), "ClassReadRaises", id="class-read-raises"),
        pytest.param(
            ClassReadRaises(KeyboardInterrupt),
            "ClassReadRaises",
            id="class-read-interrupts",
        ),
        pytest.param(ClaimsClass(str), "ClaimsClass", id="claims-str"),
        pytest.param(SimpleLazyObject(lambda: "a_b"), "SimpleLazyObject", id="lazy-str"),
    ],
)
def test_string_helpers_reject_a_value_that_is_not_really_a_string(
    helper: Callable[[str], object],
    value: object,
    type_name: str,
) -> None:
    """A value is a string only if its real type is: its ``__class__`` is never consulted.

    ``introspection.text`` copies only a real ``str`` through the base slot and renders anything else
    through its own ``__str__``, so a value whose ``__class__`` raises or claims ``str`` (or a
    lazy proxy of a string) has to meet the typed rejection before that read, without its
    ``__class__`` being read.
    """
    with pytest.raises(ConfigurationError) as excinfo:
        # basedpyright: a non-string input is the bad value the helper must reject
        helper(value)  # pyright: ignore[reportArgumentType]
    assert str(excinfo.value) == f"String helper input must be a string; got {type_name}."


@pytest.mark.parametrize(
    "name",
    ["__x", "2Field", "A_\u0663b"],
)
def test_check_graphql_name_refuses_unpublishable_names(name: str) -> None:
    """Names outside GraphQL's grammar (or under its reserved prefix) are refused.

    ``A_`` followed by an Arabic-Indic digit holds a legal Django field-name
    character outside the GraphQL Name grammar; ``__x`` keeps the
    introspection prefix graphql-core only enforces while validating a built
    schema.
    """
    with pytest.raises(ConfigurationError) as excinfo:
        check_graphql_name(name, "Generated test name")
    assert str(excinfo.value) == f"Generated test name must be a valid GraphQL name; got {name!r}."


@pytest.mark.parametrize("name", ["ItemType", "_Private1", "Field_2Enum"])
def test_check_graphql_name_accepts_publishable_names(name: str) -> None:
    """Plain, underscored and digit-bearing names pass unchanged."""
    check_graphql_name(name, "Generated test name")
