"""Tests for the shared field-directives validation (``utils/directives.py``).

``validated_field_directives`` raises at field construction. Per-factory call
sites stay in ``tests/test_list_field.py`` / ``tests/mutations/test_fields.py``;
consumer fields over HTTP live in ``examples/fakeshop/test_query/test_list_field_api.py``.
"""

from collections.abc import Callable, Iterator

import pytest
from django.utils.functional import SimpleLazyObject, lazy
from django.utils.translation import gettext_lazy

from django_strawberry_framework.exceptions import ConfigurationError
from django_strawberry_framework.utils.directives import validated_field_directives
from tests._idioms import ClaimsStr, ClassReadRaises


@pytest.mark.parametrize(
    ("value", "type_name"),
    [
        ("@deprecated", "str"),
        (b"@deprecated", "bytes"),
        (bytearray(b"@deprecated"), "bytearray"),
        (memoryview(b"@deprecated"), "memoryview"),
        (gettext_lazy("@deprecated"), "__proxy__"),
        (lazy(lambda: ["@deprecated"], list)(), "__proxy__"),
    ],
)
def test_char_wise_sequences_are_rejected_typed(value: object, type_name: str) -> None:
    """The Iterable-but-not-directives text atoms reject at the construction line.

    A bare `str` iterates into characters and a `bytes` / `bytearray` /
    `memoryview` into ints; a lazy translation string walks its text character by
    character, and every lazy ``Promise`` is text whatever result class it wraps,
    so a lazy list is refused with it. Unvalidated, the value builds a field out of
    chars or ints that fails only when its SDL is printed, instead of here.
    """
    with pytest.raises(ConfigurationError) as exc:
        validated_field_directives("DjangoListField", value)
    assert str(exc.value) == (
        f"DjangoListField directives must be a sequence of directive instances; got {type_name}."
    )


def test_label_names_the_consuming_factory() -> None:
    """The label is interpolated so the message points at the assignment site."""
    with pytest.raises(ConfigurationError, match=r"^auth field directives must be"):
        validated_field_directives("auth field", "oops")


@pytest.mark.parametrize(
    "supplied",
    [
        (),
        [],
        ("a", "b"),
        ["a", "b"],
    ],
)
def test_ordinary_sequences_pass_through_as_tuples(supplied: tuple[str, ...] | list[str]) -> None:
    """Benign input is returned as a tuple with its contents and order intact."""
    assert validated_field_directives("DjangoListField", supplied) == tuple(supplied)


def test_generator_directives_are_materialized_once() -> None:
    """A single-pass iterable is consumed exactly once and handed back materialized.

    Returning the generator itself would hand Strawberry an exhausted iterator,
    silently dropping every directive from the SDL.
    """
    seen: list[str] = []

    def _gen() -> Iterator[str]:
        for tag in ("a", "b"):
            seen.append(tag)
            yield tag

    result = validated_field_directives("DjangoListField", _gen())

    assert result == ("a", "b")
    assert seen == ["a", "b"]
    # Re-reading the RESULT does not re-drive the source generator.
    assert tuple(result) == ("a", "b")
    assert seen == ["a", "b"]


def test_non_iterable_raises_configuration_error_chaining_the_typeerror() -> None:
    """A non-iterable is a ``ConfigurationError``, not a raw TypeError in ``strawberry.field``."""
    with pytest.raises(ConfigurationError) as exc:
        validated_field_directives("DjangoListField", 42)
    assert str(exc.value) == "DjangoListField directives could not be read (TypeError)."
    assert isinstance(exc.value.__cause__, TypeError)


@pytest.mark.parametrize("raised", [RuntimeError, TypeError])
def test_iterator_error_propagates(raised: type[Exception]) -> None:
    """An iterable's own iteration runs untouched; what it raises propagates.

    A ``TypeError`` too: only ``iter()``'s refusal of the value is the typed reject,
    so a generator expression whose directive construction raises surfaces that error.
    """

    class RaisingDirectives:
        def __iter__(self) -> Iterator[str]:
            yield "a"
            raise raised("iterator detonated")

    with pytest.raises(raised, match="iterator detonated"):
        validated_field_directives("DjangoMutationField", RaisingDirectives())


@pytest.mark.parametrize(
    "raised",
    [
        RuntimeError,
        ValueError,
        KeyboardInterrupt,
        SystemExit,
    ],
)
def test_value_whose_class_read_raises_is_judged_by_its_real_class(
    raised: type[BaseException],
) -> None:
    """The text-or-bytes check never reads ``__class__``, so a raising one never fires.

    The value's real class is neither text nor iterable: the typed unreadable reject,
    chaining ``iter()``'s ``TypeError``. An ``isinstance`` check would let the value's own
    exception (an interrupt included) escape before any iteration starts.
    """
    with pytest.raises(ConfigurationError) as exc:
        validated_field_directives("DjangoListField", ClassReadRaises(raised))
    assert str(exc.value) == "DjangoListField directives could not be read (TypeError)."
    assert isinstance(exc.value.__cause__, TypeError)


@pytest.mark.parametrize(
    "wrapped",
    [
        pytest.param(lambda: "@deprecated", id="str"),
        pytest.param(lambda: gettext_lazy("@deprecated"), id="lazy-translation"),
        pytest.param(lambda: b"@deprecated", id="bytes"),
    ],
)
def test_lazy_proxy_over_text_is_rejected_as_text(wrapped: Callable[[], object]) -> None:
    """A ``SimpleLazyObject`` is checked as the object it wraps: wrapped text is text.

    Checking the proxy's own real class would let the proxy's characters through,
    and the raw ``AttributeError`` at SDL print would return; a lazy
    translation string or bytes under the proxy are text atoms the same way.
    """
    with pytest.raises(ConfigurationError) as exc:
        validated_field_directives("DjangoListField", SimpleLazyObject(wrapped))
    assert str(exc.value) == (
        "DjangoListField directives must be a sequence of directive instances; "
        "got SimpleLazyObject."
    )


def test_lazy_proxy_over_a_list_is_read_as_the_list() -> None:
    """A ``SimpleLazyObject`` over a list is that list, never a text atom."""
    assert validated_field_directives("DjangoListField", SimpleLazyObject(lambda: ["a"])) == ("a",)


def test_value_claiming_text_through_its_class_is_judged_by_its_real_class() -> None:
    """A ``__class__`` that claims ``str`` is not a ``str``: the value is still rejected.

    Its real class is not iterable, so it takes the typed unreadable reject.
    """
    with pytest.raises(ConfigurationError) as exc:
        validated_field_directives("DjangoListField", ClaimsStr())
    assert str(exc.value) == "DjangoListField directives could not be read (TypeError)."
    assert isinstance(exc.value.__cause__, TypeError)
