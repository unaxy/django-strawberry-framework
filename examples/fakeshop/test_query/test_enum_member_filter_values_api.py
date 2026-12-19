"""Filter names and choice values spelled as mixin enum members answer as their values over HTTP.

``str()`` of a ``(str, Enum)`` or ``(int, Enum)`` member spells its class and member name
(``_SpecimenName.SIGNED_BIG``), where a ``TextChoices`` member or a ``StrEnum`` member spells
its value. A declared filter whose ``field_name`` or ``lookup_expr`` is such a member is
published holding the value it spells (``filters/sets.py::_declared_as_text``), so the leaf
answers what its value answers, over the generated filter input and on raw form data alike.
An ``in`` list over a column whose choices are such members hands each member on as the
value the column stores (``filters/inputs.py::_unwrap_enum_member``), so ``in`` answers the
rows ``exact`` answers.

Each row serves a module-local set over ``ScalarSpecimen`` or a module-local model on the
module's own mount; no fakeshop declaration spells a name or a choice as such a member.
"""

import enum

import pytest
import strawberry
from apps.scalars.models import ScalarSpecimen
from django.db import connection
from django.db.models import CharField, IntegerField, Model, QuerySet, TextField
from django.db.models.expressions import Combinable
from django.test.utils import isolate_apps
from django_filters import Filter, NumberFilter
from graphql_client import JSONObject, SchemaMount, json_list, json_str
from strawberry import relay
from typing_extensions import override

from django_strawberry_framework import (
    DjangoConnection,
    DjangoConnectionField,
    DjangoSchema,
    DjangoType,
    finalize_django_types,
    strawberry_config,
)
from django_strawberry_framework.filters import FilterSet
from tests._cleaned_filter_sets import cleaned_specimen

pytestmark = pytest.mark.usefixtures("private_registry")

_MOUNT = SchemaMount(__name__, "graphql-enum-member-filter-values/")
urlpatterns = _MOUNT.urlpatterns
_post = _MOUNT.payload


class _SpecimenName(str, enum.Enum):
    """A column and a lookup of ``ScalarSpecimen`` spelled as ``(str, Enum)`` members."""

    SIGNED_BIG = "signed_big"
    GT = "gt"


def _probe_schema(probe: Filter) -> DjangoSchema:
    """Serve a set declaring ``probe`` at ``rows``, and its raw form data at ``rawProbe``."""
    meta = type("Meta", (), {"model": ScalarSpecimen, "fields": ()})
    served = type("ProbeFilter", (FilterSet,), {"probe": probe, "Meta": meta})

    class SpecimenNode(DjangoType):
        class Meta:
            model = ScalarSpecimen
            fields = ("id", "label")
            interfaces = (relay.Node,)
            filterset_class = served

    @strawberry.type
    class Query:
        rows: DjangoConnection[SpecimenNode] = DjangoConnectionField(SpecimenNode)

        @strawberry.field
        def raw_probe(self, value: str) -> list[str]:
            """The labels the set answers for raw form data ``probe=<value>``."""
            filterset = served(data={"probe": value}, queryset=ScalarSpecimen.objects.all())
            rows: QuerySet[ScalarSpecimen] = filterset.qs
            return sorted(row.label for row in rows)

    finalize_django_types()
    return DjangoSchema(query=Query, config=strawberry_config())


@pytest.mark.django_db
@pytest.mark.parametrize(
    "probe",
    [
        pytest.param(
            NumberFilter(field_name=_SpecimenName.SIGNED_BIG, lookup_expr="gt"),
            id="field-name",
        ),
        pytest.param(
            NumberFilter(field_name="signed_big", lookup_expr=_SpecimenName.GT),
            id="lookup-expr",
        ),
    ],
)
def test_a_declared_leaf_named_by_a_str_enum_member_answers_its_value(probe: Filter) -> None:
    """A ``(str, Enum)`` member ``field_name`` or ``lookup_expr`` filters by the value it spells.

    ``small`` holds ``signed_big`` 7 and ``large`` 900, so ``gt 7`` keeps ``large`` alone,
    through the generated input and through raw form data.
    """
    _ = cleaned_specimen("small", kept=True)
    _ = cleaned_specimen("large", kept=False)
    schema = _probe_schema(probe)
    assert _post(
        schema,
        '{ rows(filter: {probe: {gt: "7"}}) { edges { node { label } } } rawProbe(value: "7") }',
    ) == {
        "data": {"rows": {"edges": [{"node": {"label": "large"}}]}, "rawProbe": ["large"]},
    }


class _EnumSize(str, enum.Enum):
    """Text choice values declared as ``(str, Enum)`` members."""

    SMALL = "s"
    LARGE = "l"


class _EnumRank(int, enum.Enum):
    """Integer choice values declared as ``(int, Enum)`` members."""

    LOW = 1
    HIGH = 2


def _choice_schema(model: type[Model], column: str) -> DjangoSchema:
    """Serve a set generating ``exact`` and ``in`` on ``column`` of ``model`` at ``rows``."""
    meta = type("Meta", (), {"model": model, "fields": {column: ["exact", "in"]}})
    served = type("ChoiceFilter", (FilterSet,), {"Meta": meta})
    node_meta = {
        "model": model,
        "fields": ("id", "label"),
        "interfaces": (relay.Node,),
        "filterset_class": served,
    }
    node = type("ChoiceNode", (DjangoType,), {"Meta": type("Meta", (), node_meta)})
    query = strawberry.type(
        type(
            "Query",
            (),
            {
                "__annotations__": {"rows": DjangoConnection[node]},
                "rows": DjangoConnectionField(node),
            },
        ),
    )
    finalize_django_types()
    return DjangoSchema(query=query, config=strawberry_config())


def _labels(payload: JSONObject) -> list[str]:
    """The ``label`` of every ``rows`` edge ``payload`` answers, in order."""
    return [
        json_str(edge, "node", "label") for edge in json_list(payload, "data", "rows", "edges")
    ]


@pytest.mark.django_db(transaction=True)
@isolate_apps("apps.scalars")
@pytest.mark.parametrize(
    ("column", "member"),
    [("size", "s"), ("rank", "MEMBER_1")],
    ids=["str-enum-mixin", "int-enum-mixin"],
)
@pytest.mark.parametrize("lookup", ["exact", "in"])
def test_a_lookup_over_enum_member_choices_compares_each_members_stored_value(
    column: str,
    member: str,
    lookup: str,
) -> None:
    """``exact`` and ``in`` over a column whose choices are enum members keep the same row.

    The column stores a ``(str, Enum)`` or ``(int, Enum)`` member as its value and its choice
    enum names each member by that value; ``str()`` of the member spells its class and member
    name, which an ``in`` list's form field would clean to and match no row by.
    """

    class EnumChoiceSpecimen(Model):
        label: TextField[str | Combinable, str] = TextField()
        size: CharField[str | int | Combinable, str] = CharField(
            max_length=4,
            choices=[(m, m.name) for m in _EnumSize],
        )
        rank: IntegerField[float | int | str | Combinable, int] = IntegerField(
            choices=[(m, m.name) for m in _EnumRank],
        )

        class Meta:
            app_label = "scalars"

        @override
        def __str__(self) -> str:
            return self.label

    with connection.schema_editor() as editor:
        editor.create_model(EnumChoiceSpecimen)
    try:
        _ = EnumChoiceSpecimen.objects.create(
            label="small",
            size=_EnumSize.SMALL,
            rank=_EnumRank.LOW,
        )
        _ = EnumChoiceSpecimen.objects.create(
            label="large",
            size=_EnumSize.LARGE,
            rank=_EnumRank.HIGH,
        )
        value = member if lookup == "exact" else f"[{member}]"
        payload = _post(
            _choice_schema(EnumChoiceSpecimen, column),
            f"{{ rows(filter: {{{column}: {{{lookup}: {value}}}}}) {{ edges {{ node {{ label }} }} }} }}",
        )
    finally:
        with connection.schema_editor() as editor:
            editor.delete_model(EnumChoiceSpecimen)
    assert _labels(payload) == ["small"], payload
