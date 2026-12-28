"""The revalidating consumer factory proves its bases carry the hooks it overrides.

``consumers.py::build_revalidating_consumer_class`` derives the package consumer,
its two protocol handlers and its WebSocket adapter from classes read off the base
consumer at run time. Each is checked for the hooks its subclass extends before
anything derives from it, so a base that lacks one is refused with a typed error
naming the base instead of producing a consumer whose overrides delegate nowhere.
"""

from __future__ import annotations

import pytest
from strawberry.channels import GraphQLWSConsumer
from strawberry.subscriptions.protocols.graphql_transport_ws.handlers import (
    BaseGraphQLTransportWSHandler,
)
from strawberry.subscriptions.protocols.graphql_ws.handlers import BaseGraphQLWSHandler

from django_strawberry_framework import consumers as cmod
from django_strawberry_framework.exceptions import ConfigurationError


class _TransportHandler:
    async def handle(self) -> None:
        return None

    async def handle_subscribe(self, _message: object) -> None:
        return None

    async def run_operation(self, _operation: object) -> None:
        return None

    async def send_message(self, _message: object) -> None:
        return None


class _LegacyHandler:
    async def handle(self) -> None:
        return None

    async def handle_start(self, _message: object) -> None:
        return None

    async def handle_async_results(self, *_args: object) -> None:
        return None

    async def send_data_message(self, _result: object, _operation_id: str) -> None:
        return None


class _Adapter:
    async def send_json(self, _message: object) -> None:
        return None

    async def close(self, _code: int, _reason: str) -> None:
        return None


class _AdapterWithoutClose:
    async def send_json(self, _message: object) -> None:
        return None


class _BaseConsumer:
    graphql_transport_ws_handler_class: type[object] = _TransportHandler
    graphql_ws_handler_class: type[object] = _LegacyHandler
    websocket_adapter_class: type[object] = _Adapter

    @classmethod
    def as_asgi(cls, **_initkwargs: object) -> object:
        return cls

    def decode_json(self, data: str) -> object:
        return data

    async def disconnect(self, _code: int) -> None:
        return None


def test_base_with_every_hook_builds_the_consumer() -> None:
    """A base whose classes carry every overridden hook is derived from."""
    # basedpyright: a plain stand-in carrying exactly the hooks the factory checks;
    # build_revalidating_consumer_class types the parameter as type[GraphQLWSConsumer]
    consumer_class = cmod.build_revalidating_consumer_class(_BaseConsumer)  # pyright: ignore[reportArgumentType]

    assert issubclass(consumer_class, _BaseConsumer)


def test_base_whose_adapter_lacks_close_is_refused() -> None:
    """An adapter without ``close`` is refused before any class derives from it."""

    class _Base(_BaseConsumer):
        websocket_adapter_class: type[object] = _AdapterWithoutClose

    with pytest.raises(ConfigurationError, match="is not a Strawberry Channels GraphQLWSConsumer"):
        # basedpyright: a plain stand-in whose adapter lacks a hook the factory checks
        cmod.build_revalidating_consumer_class(_Base)  # pyright: ignore[reportArgumentType]


@pytest.mark.parametrize(
    ("handler", "hook"),
    [
        (BaseGraphQLTransportWSHandler, "run_operation"),
        (BaseGraphQLTransportWSHandler, "send_message"),
        (BaseGraphQLWSHandler, "handle_async_results"),
        (BaseGraphQLWSHandler, "send_data_message"),
    ],
)
def test_base_whose_handler_lacks_a_hook_that_ends_a_revoked_operation_is_refused(
    handler: type[object],
    hook: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A Strawberry without a hook the revocation relies on builds no consumer."""
    monkeypatch.setattr(handler, hook, None)

    with pytest.raises(ConfigurationError, match="is not a Strawberry Channels GraphQLWSConsumer"):
        cmod.build_revalidating_consumer_class(GraphQLWSConsumer)


def test_base_consumer_without_decode_json_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    """Strawberry's consumer is derived from, and refused once it has no ``decode_json``."""
    assert issubclass(cmod.build_revalidating_consumer_class(GraphQLWSConsumer), GraphQLWSConsumer)
    monkeypatch.setattr(GraphQLWSConsumer, "decode_json", None)

    with pytest.raises(ConfigurationError, match="is not a Strawberry Channels GraphQLWSConsumer"):
        cmod.build_revalidating_consumer_class(GraphQLWSConsumer)
