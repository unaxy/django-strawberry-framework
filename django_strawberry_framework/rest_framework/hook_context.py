"""The frozen serializer-hook context.

The consumer hooks receive a ``SerializerHookContext`` instead of the LIVE located model instance.
An override holding the row that was just authorized could ``setattr`` unvalidated values that
``serializer.save()`` then persists, or re-point its ``pk`` at a row the caller was never
authorized for. A hook that needs more of the row queries it through the pinned alias.
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class SerializerHookContext:
    """The immutable context every serializer consumer hook receives.

    - ``operation`` - ``"create"`` or ``"update"`` (the mutation's declared kind).
    - ``write_alias`` - the pipeline's pinned write alias; a hook that queries
      routes through it so the read joins the one transaction.
    - ``instance_pk`` - the authorized target's pk SNAPSHOT (captured immediately
      after the locate, before the permission check); ``None`` on create.
    """

    operation: str
    write_alias: str
    instance_pk: object
