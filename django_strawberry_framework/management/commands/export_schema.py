"""manage.py export_schema - print or write the GraphQL SDL for a Strawberry schema symbol."""

import pathlib

from django.core.management.base import BaseCommand, CommandError, CommandParser
from strawberry import Schema
from strawberry.printer import print_schema
from typing_extensions import override

from django_strawberry_framework.management.commands._imports import (
    import_module_symbol_or_command_error,
)
from django_strawberry_framework.utils._narrowing import is_str, require


class Command(BaseCommand):
    """Export the GraphQL SDL for a strawberry.Schema symbol."""

    help: str = "Export the GraphQL schema"

    @override
    def add_arguments(self, parser: CommandParser) -> None:
        """Register the positional schema argument and the optional --path flag."""
        _ = parser.add_argument("schema", type=str, help="The schema location")
        _ = parser.add_argument(
            "--path",
            type=str,
            help="Write UTF-8 SDL to this file, overwriting it without prompting",
        )

    @override
    def handle(self, *args: object, **options: object) -> None:
        """Resolve the dotted-path schema symbol and emit SDL.

        Without ``--path`` the SDL goes to stdout, with no newline added. ``--path <file>``
        writes it to that file as UTF-8, overwriting without prompting. An empty or blank
        ``--path`` is a ``CommandError``; argparse refuses one with no value before this runs.
        """
        schema_symbol = import_module_symbol_or_command_error(
            require(options["schema"], is_str),
            default_symbol_name="schema",
        )

        if not isinstance(schema_symbol, Schema):
            raise CommandError("The `schema` must be an instance of strawberry.Schema")

        schema_output = print_schema(schema_symbol)
        path = options.get("path")
        if path is None:
            # Django would add a final newline, which the ``--path`` file does not have.
            self.stdout.write(schema_output, ending="")
            return
        if not isinstance(path, str) or not path.strip():
            raise CommandError("--path requires a non-empty value")
        try:
            # Bytes, because a text write by default changes line endings on some platforms.
            _ = pathlib.Path(path).write_bytes(schema_output.encode())
        except (OSError, ValueError) as e:
            raise CommandError(str(e)) from e
        self.stdout.write(self.style.SUCCESS(f"Wrote schema to {path}"))
