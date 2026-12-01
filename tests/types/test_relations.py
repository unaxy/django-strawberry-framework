"""PendingRelationAnnotation tests for the sentinel annotation repr.

No GraphQL request observes the sentinel: finalization replaces it before any
schema exists. Live relation fields live in
``examples/fakeshop/test_query/test_library_api.py``.
"""

from django_strawberry_framework.types.relations import PendingRelationAnnotation


def test_pending_relation_annotation_repr() -> None:
    """``PendingRelationAnnotation`` provides a diagnostic repr for unfinalized schemas."""
    assert repr(PendingRelationAnnotation) == (
        "<unfinalized DjangoType relation; "
        "call finalize_django_types() before constructing strawberry.Schema>"
    )
