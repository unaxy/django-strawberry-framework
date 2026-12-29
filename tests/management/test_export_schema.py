"""Package tests for export_schema contracts that need no project schema.

Argparse refuses a missing selector and a bare ``--path`` before ``handle`` runs, the
``--path`` help is read off the parser, and the project schema holds no text that UTF-8
cannot encode. The command's other tests are in
``examples/fakeshop/tests/test_export_schema.py``.
"""

import sys
import types
from pathlib import Path

import pytest
import strawberry
from django.core.management import CommandError, call_command

from django_strawberry_framework.management.commands.export_schema import Command


def _make_test_module(monkeypatch: pytest.MonkeyPatch, **attrs: object) -> types.ModuleType:
    module = types.ModuleType("test_module")
    for key, value in attrs.items():
        setattr(module, key, value)
    monkeypatch.setitem(sys.modules, "test_module", module)
    return module


def _make_schema(*, description: str) -> strawberry.Schema:
    @strawberry.type(description=description)
    class Query:
        hello: str = "world"

    return strawberry.Schema(query=Query)


def test_export_schema_raises_command_error_for_missing_positional_argument() -> None:
    with pytest.raises(CommandError):
        call_command("export_schema")


def test_export_schema_raises_command_error_when_path_flag_has_no_value() -> None:
    with pytest.raises(CommandError, match="expected one argument"):
        call_command("export_schema", "config.schema:schema", "--path")


def test_export_schema_path_help_documents_destructive_utf8_write() -> None:
    parser = Command().create_parser("manage.py", "export_schema")
    path_action = next(action for action in parser._actions if "--path" in action.option_strings)

    assert path_action.help == "Write UTF-8 SDL to this file, overwriting it without prompting"


def test_export_schema_raises_command_error_when_sdl_cannot_be_encoded(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """SDL that UTF-8 cannot encode is a ``CommandError``.

    The kept bytes are no promise to a user. They tell the bytes write from a text write,
    which empties the file before it encodes. Where lines end in LF, no other test does.
    """
    _make_test_module(monkeypatch, schema=_make_schema(description="\ud83d"))
    path = tmp_path / "schema.graphql"
    _ = path.write_bytes(b"kept")

    with pytest.raises(CommandError, match="surrogates not allowed"):
        call_command("export_schema", "test_module:schema", "--path", str(path))

    assert path.read_bytes() == b"kept"
