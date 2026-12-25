"""Live GraphQL HTTP tests for the kanban board docs-as-data API.

Mirrors ``test_products_api.py``'s harness. Seeds a small deterministic board
directly (not via the importer, so assertions stay independent of how the real
``KANBAN.md`` evolves) and drives the kanban schema end to end:

* ``RelatedFilter`` on a lookup ``key`` (the FK-dense filter surface) -- the
  central showcase of this app -- and its flat relation keys (``statusKey``),
  which answer as the nested branch does in one query;
* own-PK Relay ``GlobalID`` filtering (``id: { in: [...] }``) on ``CardType``;
* plain-integer ``id: { in: [...] }`` on the non-Relay ``CardItemType``;
* M2M-through filtering + selection (``parity`` / ``parityClaims``);
* self-referential M2M filtering + selection (``dependencies``);
* normalized card-to-card references parsed out of prose
  (``outgoingReferences``);
* O2O selection (``spec``) plus the reverse ``uuid`` side-table and the
  inherited ``createdDate`` audit column;
* reverse-FK from a lookup (``status { cards }``);
* the nested ``decisionsConnection`` window, whose target is the one example
  model ordered by a single non-pk column (``Decision.decided_at``).
* the same connection under the async ``node`` root (a module-local
  ``/graphql-async/`` mount), whose filter refuses a ``decidedAt`` bound the
  database cannot bind as ``FILTER_INVALID``;
* the plain ``def`` root ``allCards`` on that mount, its ``apply_sync`` calls run on
  the event loop, answering the sync view's rows in its statements.
"""

from datetime import timedelta
from typing import NoReturn

import pytest
from apps.glossary import models as glossary_models
from apps.kanban import factories as kf
from apps.kanban import models, services
from apps.kanban.filters import MilestoneFilter
from asgiref.sync import sync_to_async
from config import schema as config_schema
from django.db import connection
from django.test import override_settings
from django.test.utils import CaptureQueriesContext
from django.utils import timezone
from graphql import GraphQLError
from graphql_client import (
    JSONObject,
    RecordCompiledSql,
    SchemaMount,
    captured_sql,
    graphql_payload,
    json_at,
    json_list,
    json_object,
    json_str,
    middleware_without_debug_toolbar,
    post_graphql,
    response_json,
    table_reads,
)
from graphql_client import assert_graphql_data as _assert_graphql_data
from graphql_client import assert_graphql_success as _graphql_data
from strawberry import relay
from typing_extensions import TypedDict

from django_strawberry_framework.testing import AsyncTestClient

#: Settings that open the spec-048 error policy's pass-through gate for ONE live
#: request. ``settings.DEBUG`` is the gate, and on this tier it is the only
#: reachable instrument - the project schema is constructed by the app, not by the
#: test. Fakeshop's shipped settings also wire django-debug-toolbar behind
#: ``DEBUG``, so the toolbar middleware is dropped for the duration: left in, it
#: would try to inject a panel referencing the ``djdt`` routes that ``config.urls``
#: computed under the ambient ``DEBUG=False`` and fail the request for a reason
#: that has nothing to do with the row. Dropping the middleware is the deterministic
#: form of that - the toolbar's own show-gate is memoized per process, so overriding
#: its callback would not reliably take effect.
_ERROR_POLICY_PASS_THROUGH = {"DEBUG": True, "MIDDLEWARE": middleware_without_debug_toolbar()}


class _SeededBoard(TypedDict):
    """The rows :func:`_seed_board` writes that the tests read back, by role."""

    filters: models.Card
    conn: models.Card
    item_filters: models.CardItem
    item_conn: models.CardItem
    reference: models.CardReference
    glossary_link: models.CardGlossaryTerm
    related_glossary_link: models.CardGlossaryTerm
    board_doc: models.BoardDoc
    board_doc_reference: models.BoardDocCardReference
    current_tracked_path: models.TrackedPath
    historical_tracked_path: models.TrackedPath


def _seed_board() -> _SeededBoard:
    """A tiny deterministic board: two cards + docs + lookups + edges."""
    done = models.Status.objects.create(key="done", label="Done", order=3)
    todo = models.Status.objects.create(key="todo", label="To Do", order=0)
    wip = models.Status.objects.create(key="wip", label="In Progress", order=2)
    alpha = models.Milestone.objects.create(key="alpha", label="Alpha", order=0)
    version = models.TargetVersion.objects.create(number="0.0.8", milestone=alpha)
    xl = models.RelativeSize.objects.create(key="xl", label="XL", order=4)
    size_m = models.RelativeSize.objects.create(key="m", label="M", order=2)
    high = models.Priority.objects.create(key="high", label="High", order=0)
    graphene = models.Upstream.objects.create(
        key="graphene_django",
        label="graphene-django",
        emoji="⚛️",
        order=0,
    )
    straw = models.Upstream.objects.create(
        key="strawberry_django",
        label="strawberry-graphql-django",
        emoji="🍓",
        order=1,
    )
    required = models.ParityLevel.objects.create(key="required", label="Required", order=0)
    adjacent = models.ParityLevel.objects.create(key="adjacent", label="Parity-adjacent", order=1)
    scope = models.Section.objects.create(key="scope", label="Scope", order=0)
    dependency = models.CardReferenceKind.objects.create(
        key="dependency",
        label="Dependency",
        order=0,
    )
    reference_doc = models.BoardDocKind.objects.create(
        key="reference",
        label="Reference",
        order=1,
    )
    glossary_status = glossary_models.GlossaryStatus.objects.create(
        key="shipped",
        label="Shipped",
        order=0,
    )
    filterset_term = glossary_models.GlossaryTerm.objects.create(
        title="`FilterSet`",
        title_sort="filterset",
        anchor="filterset",
        status=glossary_status,
        status_text="shipped (`0.0.8`)",
        body="Declarative filtering sidecar.",
        entry_order=1,
        index_order=1,
    )
    related_filter_term = glossary_models.GlossaryTerm.objects.create(
        title="`RelatedFilter`",
        title_sort="relatedfilter",
        anchor="relatedfilter",
        status=glossary_status,
        status_text="shipped (`0.0.8`)",
        body="Cross-relation filter helper.",
        entry_order=2,
        index_order=2,
    )
    filters_card = models.Card.objects.create(
        title="Filtering subsystem",
        number=21,
        status=todo,
        target_version=version,
        priority=high,
        relative_size=xl,
    )
    models.SpecDoc.objects.create(
        card=filters_card,
        name="spec-027-filters-0_0_8",
        path="docs/SPECS/spec-027-filters-0_0_8.md",
    )
    # A done card requires >=1 glossary link
    # (examples/fakeshop/apps/kanban/signals.py::_validate_done_card_has_glossary_link);
    # attach the links BEFORE flipping the card to ``done`` so the pre_save
    # validation is satisfied.
    glossary_link = models.CardGlossaryTerm.objects.create(
        card=filters_card,
        term=filterset_term,
        raw_text="FilterSet",
        order=0,
    )
    related_glossary_link = models.CardGlossaryTerm.objects.create(
        card=filters_card,
        term=related_filter_term,
        raw_text="RelatedFilter",
        order=1,
    )
    # The status state machine forbids todo -> done; bridge through wip.
    filters_card.status = wip
    filters_card.save(update_fields=["status"])
    filters_card.status = done
    filters_card.save(update_fields=["status"])
    current_tracked_path = models.TrackedPath.objects.create(
        path="django_strawberry_framework/filters/base.py",
        state=models.TRACKED_PATH_CURRENT,
    )
    historical_tracked_path = models.TrackedPath.objects.create(
        path="django_strawberry_framework/old_filters.py",
        state=models.TRACKED_PATH_HISTORICAL,
    )
    filters_card.changed_files.add(
        current_tracked_path,
        through_defaults={"kind": models.CARD_PATH_LINK_CHANGED},
    )
    conn_card = models.Card.objects.create(
        title="DjangoConnectionField",
        number=24,
        status=todo,
        target_version=version,
        priority=high,
        relative_size=size_m,
    )
    conn_card.changed_files.add(
        historical_tracked_path,
        through_defaults={"kind": models.CARD_PATH_LINK_PREDICTED},
    )
    reference = models.CardReference.objects.create(
        source_card=conn_card,
        target_card=filters_card,
        kind=dependency,
        raw_text="planned; gated on `DONE-021-0.0.8`",
        order=0,
    )
    models.ParityClaim.objects.create(card=filters_card, upstream=graphene, level=required)
    models.ParityClaim.objects.create(card=filters_card, upstream=straw, level=required)
    models.ParityClaim.objects.create(card=conn_card, upstream=straw, level=adjacent)

    board_doc = models.BoardDoc.objects.create(
        key="snapshot",
        kind=reference_doc,
        title="Snapshot",
        order=0,
        body="The active filter card is {{card_ref:0}}.",
    )
    board_doc_reference = models.BoardDocCardReference.objects.create(
        doc=board_doc,
        card=filters_card,
        raw_text="DONE-021-0.0.8",
        order=0,
    )

    item_filters = models.CardItem.objects.create(
        card=filters_card,
        section=scope,
        text="FilterSet",
        order=0,
    )
    item_conn = models.CardItem.objects.create(
        card=conn_card,
        section=scope,
        text="Relay connection field",
        order=0,
    )

    return {
        "filters": filters_card,
        "conn": conn_card,
        "item_filters": item_filters,
        "item_conn": item_conn,
        "reference": reference,
        "glossary_link": glossary_link,
        "related_glossary_link": related_glossary_link,
        "board_doc": board_doc,
        "board_doc_reference": board_doc_reference,
        "current_tracked_path": current_tracked_path,
        "historical_tracked_path": historical_tracked_path,
    }


@pytest.mark.django_db
def test_filter_cards_by_status_key_via_related_filter() -> None:
    """The FK-dense surface: filter cards by the related ``status.key``."""
    _seed_board()
    _assert_graphql_data(
        """
        query {
          allCards(filter: { status: { key: { exact: "done" } } }) {
            title
          }
        }
        """,
        {"allCards": [{"title": "Filtering subsystem"}]},
    )


#: ``Card``'s table, then the tables a card filter or a planned card relation walks: a
#: card request reads the card table once and none of these in a statement of its own.
_CARD_TABLES = (
    "kanban_card",
    "kanban_status",
    "kanban_upstream",
    "kanban_cardreference",
    "kanban_cardreferencekind",
)
_ONE_CARD_STATEMENT = dict.fromkeys(_CARD_TABLES, 0) | {"kanban_card": 1}


#: ``(case, flat spelling, nested spelling, titles)``: each flat relation key and the
#: nested branch it copies, with the cards both answer.
_FLAT_AND_NESTED_CARD_FILTERS = [
    (
        "one-hop",
        'statusKey: { exact: "done" }',
        'status: { key: { exact: "done" } }',
        ["Filtering subsystem"],
    ),
    (
        "two-hop",
        'outgoingReferencesKindKey: { exact: "dependency" }',
        'outgoingReferences: { some: { kind: { key: { exact: "dependency" } } } }',
        ["DjangoConnectionField"],
    ),
    (
        "or-arms",
        'or: [{ statusKey: { exact: "wip" } }, { parityKey: { exact: "graphene_django" } }]',
        (
            'or: [{ status: { key: { exact: "wip" } } }, '
            '{ parity: { some: { key: { exact: "graphene_django" } } } }]'
        ),
        ["Filtering subsystem"],
    ),
]


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("where", "titles"),
    [
        pytest.param(where, titles, id=f"{case}-{spelling}")
        for case, flat, nested, titles in _FLAT_AND_NESTED_CARD_FILTERS
        for spelling, where in (("flat", flat), ("nested", nested))
    ],
)
def test_a_flat_relation_filter_answers_as_its_nested_branch_in_one_query(
    where: str,
    titles: list[str],
) -> None:
    """A flat relation key on ``allCards(filter:)`` matches the cards its nested branch matches.

    ``CardFilter`` publishes about 1,500 flat filters; a request copies the set's
    own filters and the flat ones it names, and either spelling answers in one query.
    """
    _seed_board()
    with CaptureQueriesContext(connection) as ctx:
        data = _graphql_data("query { allCards(filter: { " + where + " }) { title } }")
    assert data == {"allCards": [{"title": title} for title in titles]}
    sql = captured_sql(ctx)
    assert table_reads(sql, *_CARD_TABLES) == _ONE_CARD_STATEMENT, sql


@pytest.mark.django_db
def test_flat_composite_milestone_filter_fires_target_permission_gate(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A flat composite relation path cannot bypass the target filter gate.

    ``CardFilter.milestone`` maps the one GraphQL branch onto the composite ORM
    path ``target_version__milestone``. Its generated ``milestoneKey`` flat
    sibling must fire ``MilestoneFilter.check_key_permission`` just like the
    nested ``milestone: { key: ... }`` form.
    """
    _seed_board()

    def deny_key(_self: MilestoneFilter, _request: object) -> NoReturn:
        raise GraphQLError("milestone key denied")

    # ``raising=False``: the gate is an opt-in hook the fixture filter does not
    # declare, so the undo has to be a delete rather than a restore.
    monkeypatch.setattr(MilestoneFilter, "check_key_permission", deny_key, raising=False)
    payload = graphql_payload(
        'query { allCards(filter: { milestoneKey: { exact: "alpha" } }) { title } }',
    )
    assert payload["data"] is None
    assert "milestone key denied" in json_str(payload, "errors", 0, "message")


@pytest.mark.django_db
def test_filter_cards_by_own_pk_relay_global_id_in() -> None:
    """Own-PK Relay ``id: { in: [...] }`` accepts a list of GlobalIDs."""
    seed = _seed_board()
    gid_filters = str(
        relay.GlobalID(type_name=models.Card._meta.label_lower, node_id=str(seed["filters"].pk)),
    )
    gid_conn = str(
        relay.GlobalID(type_name=models.Card._meta.label_lower, node_id=str(seed["conn"].pk)),
    )
    _assert_graphql_data(
        f"""
        query {{
          allCards(filter: {{ id: {{ in: ["{gid_filters}", "{gid_conn}"] }} }}) {{
            title
          }}
        }}
        """,
        {"allCards": [{"title": "Filtering subsystem"}, {"title": "DjangoConnectionField"}]},
    )


@pytest.mark.django_db
def test_filter_non_relay_card_items_by_plain_integer_id_in() -> None:
    """``CardItemType`` is non-Relay, so ``id: { in: [...] }`` takes plain ints."""
    seed = _seed_board()
    _assert_graphql_data(
        f"""
        query {{
          allKanbanCardItems(
            filter: {{ id: {{ in: [{seed["item_filters"].pk}, {seed["item_conn"].pk}] }} }}
          ) {{
            text
          }}
        }}
        """,
        {"allKanbanCardItems": [{"text": "FilterSet"}, {"text": "Relay connection field"}]},
    )


@pytest.mark.django_db
def test_select_card_glossary_terms_and_filter_by_term_anchor() -> None:
    """Kanban cards expose ordered glossary-term links through the live API."""
    seed = _seed_board()
    _assert_graphql_data(
        """
        query {
          allCards(
            filter: {
              glossaryLinks: { some: {
                term: { anchor: { exact: "filterset" } }
              } }
            }
          ) {
            title
            glossaryLinks {
              uuid { id }
              rawText
              order
              term {
                title
                anchor
                statusText
              }
            }
          }
        }
        """,
        {
            "allCards": [
                {
                    "title": "Filtering subsystem",
                    "glossaryLinks": [
                        {
                            "uuid": {"id": str(seed["glossary_link"].uuid.id)},
                            "rawText": "FilterSet",
                            "order": 0,
                            "term": {
                                "title": "`FilterSet`",
                                "anchor": "filterset",
                                "statusText": "shipped (`0.0.8`)",
                            },
                        },
                        {
                            "uuid": {"id": str(seed["related_glossary_link"].uuid.id)},
                            "rawText": "RelatedFilter",
                            "order": 1,
                            "term": {
                                "title": "`RelatedFilter`",
                                "anchor": "relatedfilter",
                                "statusText": "shipped (`0.0.8`)",
                            },
                        },
                    ],
                },
            ],
        },
    )


@pytest.mark.django_db
def test_select_and_filter_cards_by_changed_tracked_paths() -> None:
    """Kanban cards expose linked tracked paths through the live API."""
    seed = _seed_board()
    _assert_graphql_data(
        """
        query {
          allCards(
            filter: {
              changedFiles: { some: {
                path: { exact: "django_strawberry_framework/filters/base.py" }
              } }
            }
          ) {
            title
            changedFiles {
              uuid { id }
              path
              isCurrent
              isDirectory
            }
          }
        }
        """,
        {
            "allCards": [
                {
                    "title": "Filtering subsystem",
                    "changedFiles": [
                        {
                            "uuid": {"id": str(seed["current_tracked_path"].uuid.id)},
                            "path": "django_strawberry_framework/filters/base.py",
                            "isCurrent": True,
                            "isDirectory": False,
                        },
                    ],
                },
            ],
        },
    )


@pytest.mark.django_db
def test_filter_cards_by_own_pk_relay_id_isnull_coerces_boolean() -> None:
    """Own-PK Relay ``id: { isNull: ... }`` coerces a Boolean.

    Regression for forcing every non-``in`` lookup on a Relay PK to
    ``GlobalIDFilter``, which typed ``isNull`` as ``String`` so
    ``id: { isNull: true }`` failed coercion ("String cannot represent a non
    string value: true"). A PK is never null: ``isNull: false`` matches every
    card and ``isNull: true`` matches none. (A Relay PK's surface carries no
    ordering / pattern lookups.)
    """
    _seed_board()
    _assert_graphql_data(
        """
        query {
          present: allCards(filter: { id: { isNull: false } }) { title }
          absent: allCards(filter: { id: { isNull: true } }) { title }
        }
        """,
        {
            "present": [{"title": "Filtering subsystem"}, {"title": "DjangoConnectionField"}],
            "absent": [],
        },
    )


@pytest.mark.django_db
def test_filter_non_relay_card_items_by_plain_integer_id_exact() -> None:
    """Non-Relay int PK ``id: { exact: <int> }`` accepts an Int.

    Companion to the ``id: { in: [...] }`` case: the scalar catch-all uses
    the ``AutoField`` model field (-> ``Int``) as the source of truth instead
    of django-filter's ``NumberFilter`` form field (a ``DecimalField`` ->
    ``Decimal``). Filtering by a plain integer returns the matching item.
    """
    seed = _seed_board()
    _assert_graphql_data(
        f"""
        query {{
          allKanbanCardItems(filter: {{ id: {{ exact: {seed["item_filters"].pk} }} }}) {{
            text
          }}
        }}
        """,
        {"allKanbanCardItems": [{"text": "FilterSet"}]},
    )


@pytest.mark.django_db
def test_filter_cards_by_m2m_through_parity_key() -> None:
    """M2M-through traversal: only the card with a graphene parity claim matches."""
    _seed_board()
    _assert_graphql_data(
        """
        query {
          allCards(filter: { parity: { some: { key: { exact: "graphene_django" } } } }) {
            title
          }
        }
        """,
        {"allCards": [{"title": "Filtering subsystem"}]},
    )


@pytest.mark.django_db
def test_filter_cards_by_self_referential_dependency() -> None:
    """Self-referential M2M: cards depending on card #21."""
    _seed_board()
    _assert_graphql_data(
        """
        query {
          allCards(filter: { dependencies: { some: { number: { exact: 21 } } } }) {
            title
            dependencies { title }
          }
        }
        """,
        {
            "allCards": [
                {
                    "title": "DjangoConnectionField",
                    "dependencies": [{"title": "Filtering subsystem"}],
                },
            ],
        },
    )


def _nested_dependencies(depth: int, operator: str) -> JSONObject:
    """Post a ``dependencies`` filter nested ``depth`` levels of ``operator`` deep."""
    criteria: JSONObject = {"number": {"exact": 21}}
    for _ in range(depth):
        criteria = {"dependencies": {operator: criteria}}
    return graphql_payload(
        "query ($f: CardFilterInputType) { allCards(filter: $f) { title } }",
        variables={"f": criteria},
    )


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("operator", "depth", "titles"),
    [
        pytest.param("some", 8, [], id="some"),
        pytest.param("none", 8, ["Filtering subsystem"], id="none"),
        pytest.param("every", 6, ["DjangoConnectionField", "Filtering subsystem"], id="every"),
    ],
)
def test_deeply_nested_dependency_branches_answer_under_each_quantifier(
    operator: str,
    depth: int,
    titles: list[str],
) -> None:
    """An operator's child is one level of the budget, so eight chained branches answer.

    The board's one dependency chain is a single hop, so no card reaches eight of them.
    ``every`` holds one subquery more a hop, and SQLite refuses a long chain of them: over
    these sets six answer, and a hook or a ``queryset=`` that adds subqueries leaves fewer.
    """
    _seed_board()
    payload = _nested_dependencies(depth, operator)
    assert "errors" not in payload, payload
    cards = [json_object(card) for card in json_list(payload["data"], "allCards")]
    assert sorted(json_str(card, "title") for card in cards) == titles


@pytest.mark.django_db
@pytest.mark.parametrize("operator", ["some", "none", "every"])
@override_settings(**_ERROR_POLICY_PASS_THROUGH)
def test_deeply_nested_self_referential_dependency_filter_is_capped(operator: str) -> None:
    """A ninth nested ``dependencies`` branch raises a typed error, not a raw ``RecursionError``.

    ``CardFilter.dependencies`` is a real self-referential ``RelatedFilter``, so a
    client can nest the same branch arbitrarily deep. The permission pass runs before
    any branch is read, so its walk is the one the shared traversal budget caps at
    ``_MAX_LOGIC_DEPTH``, with a catchable ``ConfigurationError``. The request's own depth
    bounds count the operator's object beside the branch's, two levels a hop, so nine hops
    sit just inside them.

    The cap is a ``ConfigurationError``, so the spec-048 error policy classifies it
    as unexpected and would replace its wording with the stable production message,
    and this row pins the cap's own sentence. ``DEBUG=True`` opens the policy's
    pass-through gate so the live request returns the cap's own message; this is a
    live HTTP test against the project schema, so the schema constructor is not ours
    to pass an opt-out to.
    """
    _seed_board()
    payload = _nested_dependencies(9, operator)
    # A top-level resolver error nulls ``data`` and reports under ``errors``.
    assert payload["data"] is None
    messages = [json_str(error, "message") for error in json_list(payload, "errors")]
    assert messages == [
        (
            "CardFilter: related-branch nesting exceeded _MAX_LOGIC_DEPTH=8. Flatten "
            "the related input or split into multiple queries."
        ),
    ]


@pytest.mark.django_db
def test_filter_and_select_normalized_card_references() -> None:
    """Card references expose the parsed kind instead of only prose."""
    _seed_board()
    _assert_graphql_data(
        """
        query {
          allCards(filter: { outgoingReferences: { some: { kind: { key: { exact: "dependency" } } } } }) {
            title
            outgoingReferences {
              targetCard { title }
              kind { key }
              rawText
              order
            }
          }
        }
        """,
        {
            "allCards": [
                {
                    "title": "DjangoConnectionField",
                    "outgoingReferences": [
                        {
                            "targetCard": {"title": "Filtering subsystem"},
                            "kind": {"key": "dependency"},
                            "rawText": "planned; gated on `DONE-021-0.0.8`",
                            "order": 0,
                        },
                    ],
                },
            ],
        },
    )


@pytest.mark.django_db
def test_select_m2m_through_parity_claims_with_edge_level() -> None:
    """Select the through-edge data (level + upstream) off a card."""
    _seed_board()
    _assert_graphql_data(
        """
        query {
          allCards(filter: { status: { key: { exact: "todo" } } }) {
            title
            parityClaims {
              level { key }
              upstream { key emoji }
            }
          }
        }
        """,
        {
            "allCards": [
                {
                    "title": "DjangoConnectionField",
                    "parityClaims": [
                        {
                            "level": {"key": "adjacent"},
                            "upstream": {"key": "strawberry_django", "emoji": "🍓"},
                        },
                    ],
                },
            ],
        },
    )


@pytest.mark.django_db
def test_select_o2o_spec_uuid_side_table_and_timestamps() -> None:
    """O2O spec link, the reverse ``uuid`` side-table, and inherited timestamps."""
    _seed_board()
    data = _graphql_data(
        """
        query {
          allCards(filter: { status: { key: { exact: "done" } } }) {
            title
            createdDate
            spec { name url }
            uuid { id }
          }
        }
        """,
    )
    (card,) = json_list(data, "allCards")
    assert json_at(card, "title") == "Filtering subsystem"
    assert json_at(card, "spec") == {
        "name": "spec-027-filters-0_0_8",
        "url": (
            "https://github.com/unaxy/django-strawberry-framework/blob/main/"
            "docs/SPECS/spec-027-filters-0_0_8.md"
        ),
    }
    assert json_at(card, "createdDate") is not None
    # The UUID side-table row exists and exposes a UUID scalar (a UUIDField PK).
    assert len(json_str(card, "uuid", "id")) == 36


@pytest.mark.django_db
def test_reverse_fk_from_lookup_status_to_cards() -> None:
    """Query the board from the option side: ``status { cards }`` reverse-FK."""
    _seed_board()
    _assert_graphql_data(
        """
        query {
          allKanbanStatuses(filter: { key: { exact: "done" } }) {
            key
            cards { title }
          }
        }
        """,
        {"allKanbanStatuses": [{"key": "done", "cards": [{"title": "Filtering subsystem"}]}]},
    )


@pytest.mark.django_db
def test_select_board_docs_and_lookup_roots_for_static_dashboard() -> None:
    """The static dashboard can fetch board docs and FK options directly.

    ``Section`` is the one lookup on this query whose table is non-empty in a
    freshly migrated database (four rows seeded by a data migration), so its
    root is narrowed to the key ``_seed_board`` creates; every other root here
    is empty before seeding and stays an exact-equality assertion.
    """
    _seed_board()
    _assert_graphql_data(
        """
        query {
          allKanbanBoardDocs {
            key
            title
            body
            kind { key }
            cardReferences {
              rawText
              order
              card { title number slug }
            }
          }
          allKanbanPriorities { key }
          allKanbanParityLevels { key }
          allKanbanSections(filter: { key: { exact: "scope" } }) { key }
          allKanbanReferenceKinds { key }
          allKanbanBoardDocKinds { key docs { key } }
        }
        """,
        {
            "allKanbanBoardDocs": [
                {
                    "key": "snapshot",
                    "title": "Snapshot",
                    "body": "The active filter card is {{card_ref:0}}.",
                    "kind": {"key": "reference"},
                    "cardReferences": [
                        {
                            "rawText": "DONE-021-0.0.8",
                            "order": 0,
                            "card": {
                                "title": "Filtering subsystem",
                                "number": 21,
                                "slug": "filtering_subsystem",
                            },
                        },
                    ],
                },
            ],
            "allKanbanPriorities": [{"key": "high"}],
            "allKanbanParityLevels": [{"key": "required"}, {"key": "adjacent"}],
            "allKanbanSections": [{"key": "scope"}],
            "allKanbanReferenceKinds": [{"key": "dependency"}],
            "allKanbanBoardDocKinds": [{"key": "reference", "docs": [{"key": "snapshot"}]}],
        },
    )


# ---------------------------------------------------------------------------
# Logical composition (and / or / not)
# ---------------------------------------------------------------------------


@pytest.mark.django_db
def test_filter_cards_logical_or_across_statuses() -> None:
    """``or: [...]`` unions two status branches (ordered by number)."""
    _seed_board()
    _assert_graphql_data(
        """
        query {
          allCards(filter: {
            or: [
              { status: { key: { exact: "done" } } },
              { status: { key: { exact: "todo" } } }
            ]
          }) {
            title
          }
        }
        """,
        {"allCards": [{"title": "Filtering subsystem"}, {"title": "DjangoConnectionField"}]},
    )


@pytest.mark.django_db
def test_filter_cards_logical_not_scalar() -> None:
    """``not: {...}`` negates a scalar branch -- every card whose number isn't 21.

    (Negation is exercised over a direct scalar field; ``not`` over a
    *RelatedFilter* traversal is a separate, narrower path in the filter
    subsystem and is not asserted here.)
    """
    _seed_board()
    _assert_graphql_data(
        """
        query {
          allCards(filter: { not: { number: { exact: 21 } } }) {
            title
          }
        }
        """,
        {"allCards": [{"title": "DjangoConnectionField"}]},
    )


@pytest.mark.django_db
def test_filter_cards_logical_and_number_range() -> None:
    """``and: [...]`` intersects two number-range branches."""
    _seed_board()
    _assert_graphql_data(
        """
        query {
          allCards(filter: {
            and: [{ number: { gte: 20 } }, { number: { lt: 24 } }]
          }) {
            title
          }
        }
        """,
        {"allCards": [{"title": "Filtering subsystem"}]},
    )


# ---------------------------------------------------------------------------
# Per-field "__all__" lookups on Card's own scalar fields
# ---------------------------------------------------------------------------


@pytest.mark.django_db
def test_filter_cards_by_title_icontains() -> None:
    """``title: { iContains }`` -- a lookup that exists only via per-field "__all__"."""
    _seed_board()
    _assert_graphql_data(
        """
        query {
          allCards(filter: { title: { iContains: "subsystem" } }) {
            title
          }
        }
        """,
        {"allCards": [{"title": "Filtering subsystem"}]},
    )


@pytest.mark.django_db
def test_filter_cards_by_number_gt() -> None:
    """``number: { gt }`` numeric lookup on the card's own integer field."""
    _seed_board()
    _assert_graphql_data(
        """
        query {
          allCards(filter: { number: { gt: 21 } }) {
            title
          }
        }
        """,
        {"allCards": [{"title": "DjangoConnectionField"}]},
    )


# ---------------------------------------------------------------------------
# More RelatedFilter traversals
# ---------------------------------------------------------------------------


@pytest.mark.django_db
def test_filter_cards_by_milestone_key() -> None:
    """Filter by the related ``milestone.key``.

    Both cards target the same version, whose milestone is ``alpha``; the
    ``milestone`` field is derived from ``target_version`` on save, so both
    resolve to ``alpha`` and match.
    """
    _seed_board()
    _assert_graphql_data(
        """
        query {
          allCards(filter: { milestone: { key: { exact: "alpha" } } }) {
            title
          }
        }
        """,
        {"allCards": [{"title": "Filtering subsystem"}, {"title": "DjangoConnectionField"}]},
    )


@pytest.mark.django_db
def test_filter_cards_by_related_size_order_numeric_lookup() -> None:
    """A numeric lookup (``order: { gte }``) reached through the size RelatedFilter."""
    _seed_board()
    _assert_graphql_data(
        """
        query {
          allCards(filter: { relativeSize: { order: { gte: 4 } } }) {
            title
          }
        }
        """,
        {"allCards": [{"title": "Filtering subsystem"}]},
    )


@pytest.mark.django_db
def test_filter_cards_by_items_text_reverse_fk_related_filter() -> None:
    """Reverse-FK RelatedFilter: filter cards by a child ``CardItem.text``."""
    _seed_board()
    _assert_graphql_data(
        """
        query {
          allCards(filter: { items: { some: { text: { iContains: "connection" } } } }) {
            title
          }
        }
        """,
        {"allCards": [{"title": "DjangoConnectionField"}]},
    )


@pytest.mark.django_db
def test_filter_cards_combined_related_and_scalar() -> None:
    """Top-level fields AND together: a RelatedFilter plus a scalar lookup."""
    _seed_board()
    _assert_graphql_data(
        """
        query {
          allCards(filter: { status: { key: { exact: "done" } }, number: { gte: 21 } }) {
            title
          }
        }
        """,
        {"allCards": [{"title": "Filtering subsystem"}]},
    )


@pytest.mark.django_db
def test_filter_cards_empty_result() -> None:
    """A filter matching nothing returns an empty list, not an error."""
    _seed_board()
    _assert_graphql_data(
        """
        query {
          allCards(filter: { title: { exact: "Nonexistent Card" } }) {
            title
          }
        }
        """,
        {"allCards": []},
    )


# ---------------------------------------------------------------------------
# Deeper selections
# ---------------------------------------------------------------------------


@pytest.mark.django_db
def test_select_multi_fk_fanout_and_second_hop() -> None:
    """Select every FK lookup off a card, plus the second hop targetVersion -> milestone."""
    _seed_board()
    _assert_graphql_data(
        """
        query {
          allCards(filter: { status: { key: { exact: "todo" } } }) {
            title
            status { key }
            priority { key }
            relativeSize { key order }
            milestone { key }
            targetVersion { number major minor patch milestone { key } }
          }
        }
        """,
        {
            "allCards": [
                {
                    "title": "DjangoConnectionField",
                    "status": {"key": "todo"},
                    "priority": {"key": "high"},
                    "relativeSize": {"key": "m", "order": 2},
                    "milestone": {"key": "alpha"},
                    "targetVersion": {
                        "number": "0.0.8",
                        "major": 0,
                        "minor": 0,
                        "patch": 8,
                        "milestone": {"key": "alpha"},
                    },
                },
            ],
        },
    )


@pytest.mark.django_db
def test_select_self_referential_dependents_reverse() -> None:
    """The reverse side of the self-M2M: ``dependents`` off the depended-on card."""
    _seed_board()
    _assert_graphql_data(
        """
        query {
          allCards(filter: { status: { key: { exact: "done" } } }) {
            title
            dependents { title }
          }
        }
        """,
        {
            "allCards": [
                {
                    "title": "Filtering subsystem",
                    "dependents": [{"title": "DjangoConnectionField"}],
                },
            ],
        },
    )


@pytest.mark.django_db
def test_reverse_m2m_from_upstream_to_cards() -> None:
    """M2M-through reverse: an ``Upstream`` lists the cards that claim it."""
    _seed_board()
    _assert_graphql_data(
        """
        query {
          allKanbanUpstreams(filter: { key: { exact: "strawberry_django" } }) {
            key
            cards { title }
          }
        }
        """,
        {
            "allKanbanUpstreams": [
                {
                    "key": "strawberry_django",
                    "cards": [
                        {"title": "Filtering subsystem"},
                        {"title": "DjangoConnectionField"},
                    ],
                },
            ],
        },
    )


@pytest.mark.django_db
def test_select_lookup_uuid_side_table() -> None:
    """Lookups carry a UUID side-row too (the signal is connected for every model)."""
    _seed_board()
    data = _graphql_data(
        """
        query {
          allKanbanStatuses(filter: { key: { exact: "done" } }) {
            key
            uuid { id }
          }
        }
        """,
    )
    (status,) = json_list(data, "allKanbanStatuses")
    assert json_at(status, "key") == "done"
    assert len(json_str(status, "uuid", "id")) == 36


@pytest.mark.django_db
def test_select_labels_m2m() -> None:
    """Plain M2M selection: a card's labels."""
    _seed_board()
    filters_card = models.Card.objects.get(title="Filtering subsystem")
    filters_card.labels.add(models.Label.objects.create(key="security", color="#f00"))
    _assert_graphql_data(
        """
        query {
          allCards(filter: { status: { key: { exact: "done" } } }) {
            title
            labels { key }
          }
        }
        """,
        {
            "allCards": [
                {"title": "Filtering subsystem", "labels": [{"key": "security"}]},
            ],
        },
    )


@pytest.mark.django_db
def test_order_kanban_statuses_by_key_desc() -> None:
    """``orderBy: [{ key: DESC }]`` reorders the statuses list."""
    _seed_board()
    expected = [{"key": status.key} for status in models.Status.objects.order_by("-key")]
    _assert_graphql_data(
        "query { allKanbanStatuses(orderBy: [{ key: DESC }]) { key } }",
        {"allKanbanStatuses": expected},
    )


# ---------------------------------------------------------------------------
# Phase 2: work-tracking dimension (transitions / attempts / decisions / ready)
# ---------------------------------------------------------------------------


@pytest.mark.django_db
def test_ready_cards_over_http_excludes_done_and_blocked() -> None:
    """``readyCards`` returns unblocked ``todo`` cards whose dependencies are done.

    The seeded board's ``DjangoConnectionField`` (todo) depends only on the
    shipped ``Filtering subsystem`` (done), so it is ready; the done card itself
    is not ``todo`` and is excluded.
    """
    _seed_board()
    _assert_graphql_data(
        "query { readyCards { title } }",
        {"readyCards": [{"title": "DjangoConnectionField"}]},
    )


@pytest.mark.django_db
def test_set_card_status_transition_selectable_from_card() -> None:
    """A ``CardTransition`` written by the service is selectable off its card."""
    seed = _seed_board()
    # Ensure the maintainer actor exists: migration 0014 seeds it, but a prior
    # transactional test can flush it (Django does not restore migration seeds).
    kf.make_actor("maintainer")
    services.set_card_status(seed["conn"], "wip", actor="maintainer")
    _assert_graphql_data(
        """
        query {
          allCards(filter: { status: { key: { exact: "wip" } } }) {
            title
            transitions {
              fromStatus { key }
              toStatus { key }
              actor { key kind }
            }
          }
        }
        """,
        {
            "allCards": [
                {
                    "title": "DjangoConnectionField",
                    "transitions": [
                        {
                            "fromStatus": {"key": "todo"},
                            "toStatus": {"key": "wip"},
                            "actor": {"key": "maintainer", "kind": "human"},
                        },
                    ],
                },
            ],
        },
    )


@pytest.mark.django_db
def test_query_seeded_actor_and_attempt_outcome_lookups_with_filter() -> None:
    """The migration-seeded worklog lookups are queryable with a RelatedFilter."""
    # Re-assert the seed rows idempotently: migration 0014 creates them, but a
    # prior transactional test can flush them (migration seeds are not restored).
    kf.make_actor("maintainer")
    kf.make_attempt_outcome("succeeded")
    kf.make_verification_kind("coverage_gate")
    _assert_graphql_data(
        """
        query {
          maintainers: allKanbanActors(filter: { kind: { exact: human } }) { key kind }
          succeeded: allKanbanAttemptOutcomes(filter: { key: { exact: "succeeded" } }) { key }
          coverage: allKanbanVerificationKinds(filter: { key: { exact: "coverage_gate" } }) { key }
        }
        """,
        {
            "maintainers": [{"key": "maintainer", "kind": "human"}],
            "succeeded": [{"key": "succeeded"}],
            "coverage": [{"key": "coverage_gate"}],
        },
    )


@pytest.mark.django_db
def test_query_work_attempts_and_decisions_root_fields() -> None:
    """Root list fields for WorkAttempt and Decision expose their rows + filters."""
    seed = _seed_board()
    # Ensure the seeded worklog lookups exist (a prior transactional test may
    # have flushed migration 0014's seeds; Django does not restore them).
    actor = kf.make_actor("maintainer")
    models.WorkAttempt.objects.create(
        card=seed["conn"],
        actor=actor,
        summary="first attempt",
        outcome=kf.make_attempt_outcome("succeeded"),
    )
    models.Decision.objects.create(
        card=seed["conn"],
        actor=actor,
        question="Ship now?",
        choice="Yes",
    )
    _assert_graphql_data(
        """
        query {
          allKanbanWorkAttempts(filter: { outcome: { key: { exact: "succeeded" } } }) {
            summary
            outcome { key }
            card { title }
          }
          allKanbanDecisions {
            question
            choice
            card { title }
          }
        }
        """,
        {
            "allKanbanWorkAttempts": [
                {
                    "summary": "first attempt",
                    "outcome": {"key": "succeeded"},
                    "card": {"title": "DjangoConnectionField"},
                },
            ],
            "allKanbanDecisions": [
                {
                    "question": "Ship now?",
                    "choice": "Yes",
                    "card": {"title": "DjangoConnectionField"},
                },
            ],
        },
    )


@pytest.mark.django_db
def test_nested_decisions_connection_window_orders_by_decided_at_then_pk() -> None:
    """The nested ``decisionsConnection`` window orders by ``decided_at`` then pk.

    ``Decision`` is the board model whose ``Meta.ordering`` is a single non-pk
    column, so this is the live surface where the windowed prefetch's
    deterministic order (the target's own ordering, pk-suffixed) is observable in
    emitted SQL rather than only in a plan. The page also has to COME BACK in that
    order, so rows are seeded with ``decided_at`` deliberately against insertion
    order.
    """
    seed = _seed_board()
    actor = kf.make_actor("maintainer")
    base = timezone.now()
    # Both parents carry rows, so the fetch is ONE batched window rather than the
    # single-parent page query a one-card batch collapses to.
    for card_key, question, offset in (
        ("conn", "conn-third", 3),
        ("conn", "conn-first", 1),
        ("conn", "conn-second", 2),
        ("filters", "filters-second", 2),
        ("filters", "filters-first", 1),
    ):
        models.Decision.objects.create(
            card=seed[card_key],
            actor=actor,
            question=question,
            choice="Yes",
            decided_at=base + timedelta(minutes=offset),
        )

    with CaptureQueriesContext(connection) as ctx:
        data = _graphql_data(
            """
            query {
              allCards {
                title
                decisionsConnection(first: 2) {
                  edges { node { question } }
                }
              }
            }
            """,
        )

    pages = {
        json_at(row, "title"): [
            json_at(edge, "node", "question")
            for edge in json_list(row, "decisionsConnection", "edges")
        ]
        for row in json_list(data, "allCards")
    }
    assert pages[seed["conn"].title] == ["conn-first", "conn-second"]
    assert pages[seed["filters"].title] == ["filters-first", "filters-second"]

    decision_sql = [
        entry["sql"] for entry in ctx.captured_queries if "kanban_decision" in entry["sql"]
    ]
    # One window for both parents; a per-parent fallback would emit two.
    assert len(decision_sql) == 1, decision_sql
    sql = decision_sql[0]
    over = sql.upper().split("ROW_NUMBER() OVER (")[1].split(")")[0]
    window_order = over.split("ORDER BY")[1]
    decided_at_at = window_order.find('"DECIDED_AT"')
    pk_at = window_order.find('"ID"')
    assert decided_at_at != -1, sql
    assert pk_at > decided_at_at, sql


_MOUNT = SchemaMount(__name__, async_route="graphql-async/")
urlpatterns = _MOUNT.urlpatterns

_CARD_DECISIONS_AFTER = """
query ($id: ID!, $after: DateTime!) {
  node(id: $id) {
    ... on CardType {
      decisionsConnection(filter: { decidedAt: { gt: $after } }) {
        edges { node { question } }
      }
    }
  }
}
"""


def _card_with_a_decision() -> str:
    """Seed one card with one decision and return the card's ``GlobalID``."""
    card = kf.make_card()
    kf.make_decision(card=card, question="Ship now?", decided_at=timezone.now())
    return str(relay.GlobalID(type_name=models.Card._meta.label_lower, node_id=str(card.pk)))


_DECISION_PAGE = {
    "node": {"decisionsConnection": {"edges": [{"node": {"question": "Ship now?"}}]}},
}

_SQLITE_ONLY = pytest.mark.skipif(
    connection.vendor != "sqlite",
    reason="SQLite refuses this bound",
)
_NOT_SQLITE = pytest.mark.skipif(
    connection.vendor == "sqlite",
    reason="SQLite refuses this bound",
)
_NOT_POSTGRESQL = pytest.mark.skipif(
    connection.vendor == "postgresql",
    reason="PostgreSQL refuses this bound",
)


async def _decisions_after(card_id: str, after: str) -> tuple[JSONObject, JSONObject]:
    """Post the bindable control bound, then ``after``; return both envelopes."""
    with _MOUNT.serving(config_schema.schema):
        client = AsyncTestClient()
        control = await client.query(
            _CARD_DECISIONS_AFTER,
            variables={"id": card_id, "after": "2000-01-01T00:00:00+00:00"},
            assert_no_errors=False,
            url="/graphql-async/",
        )
        answered = await client.query(
            _CARD_DECISIONS_AFTER,
            variables={"id": card_id, "after": after},
            assert_no_errors=False,
            url="/graphql-async/",
        )
    return response_json(control.response), response_json(answered.response)


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize(
    "after",
    [
        pytest.param("0001-01-01T00:00:00+09:00", id="before-year-one", marks=_SQLITE_ONLY),
        pytest.param("2000-01-01T00:00:00+16:00", id="utc-offset-16", marks=pytest.mark.pg),
    ],
)
async def test_async_decisions_connection_refuses_an_unbindable_temporal_filter(
    after: str,
) -> None:
    """``decisionsConnection`` under the async ``node`` root holds its filter to the database.

    The async view runs the nested connection's ``apply_async``: a ``decidedAt``
    bound the database cannot bind is ``FILTER_INVALID`` keyed to its form field,
    never the driver's error, and a bound the database binds returns the card's
    decision. SQLite refuses a bound whose UTC projection falls in year 0; PostgreSQL
    refuses a UTC offset of 16:00. The backend that binds each bound filters on it
    (``test_async_decisions_connection_filters_a_bound_its_backend_binds``).
    """
    card_id = await sync_to_async(_card_with_a_decision)()

    control, payload = await _decisions_after(card_id, after)

    assert control == {"data": _DECISION_PAGE}
    assert payload["data"] == {"node": None}, payload
    (error,) = json_list(payload, "errors")
    assert json_at(error, "path") == ["node", "decisionsConnection"]
    assert json_at(error, "extensions") == {
        "code": "FILTER_INVALID",
        "errors": {
            "decided_at__gt": [
                {"message": "Enter a value the database can represent.", "code": "invalid"},
            ],
        },
    }


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize(
    "after",
    [
        pytest.param("0001-01-01T00:00:00+09:00", id="before-year-one", marks=_NOT_SQLITE),
        pytest.param("2000-01-01T00:00:00+16:00", id="utc-offset-16", marks=_NOT_POSTGRESQL),
    ],
)
async def test_async_decisions_connection_filters_a_bound_its_backend_binds(after: str) -> None:
    """A ``decidedAt`` bound the other backend refuses filters where the database binds it.

    PostgreSQL stores a bound whose UTC projection falls in year 0 as an instant and
    filters on it; SQLite projects a UTC offset of 16:00 onto UTC and filters on it.
    Either way the card's decision is returned, as for the bindable control.
    """
    card_id = await sync_to_async(_card_with_a_decision)()

    control, payload = await _decisions_after(card_id, after)

    assert control == {"data": _DECISION_PAGE}
    assert payload == {"data": _DECISION_PAGE}


#: ``allCards``, a plain ``def`` root whose resolver calls ``CardFilter.apply_sync`` /
#: ``CardOrder.apply_sync`` and returns the lazy queryset, as (document, response): bare
#: with a planned forward relation, with a related filter, and ordered.
_PLAIN_CARD_ROOT_CASES = [
    pytest.param(
        "{ allCards { number status { key } } }",
        {
            "allCards": [
                {"number": 21, "status": {"key": "done"}},
                {"number": 24, "status": {"key": "todo"}},
            ],
        },
        id="planned-relation",
    ),
    pytest.param(
        '{ allCards(filter: { status: { key: { exact: "done" } } }) { number title } }',
        {"allCards": [{"number": 21, "title": "Filtering subsystem"}]},
        id="related-filter",
    ),
    pytest.param(
        "{ allCards(orderBy: [{ number: DESC }]) { number } }",
        {"allCards": [{"number": 24}, {"number": 21}]},
        id="order",
    ),
]


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize(("document", "expected"), _PLAIN_CARD_ROOT_CASES)
async def test_async_all_cards_answers_as_the_sync_view(
    record_compiled_sql: RecordCompiledSql,
    document: str,
    expected: JSONObject,
) -> None:
    """``allCards`` answers on the async view as on the sync one, statement for statement.

    The resolver runs on the event loop under ``AsyncDjangoGraphQLView``, its
    ``apply_sync`` calls included, and returns its queryset unevaluated: neither call
    reads the database for these arguments, and list completion fetches the rows off
    the loop. The async request goes first, so it is the one that builds the plan.
    """
    await sync_to_async(_seed_board)()
    recorded = record_compiled_sql()
    with _MOUNT.serving(config_schema.schema):
        result = await AsyncTestClient().query(
            document,
            assert_no_errors=False,
            url="/graphql-async/",
        )
    async_sql = list(recorded)
    recorded.clear()
    sync_payload = await sync_to_async(lambda: response_json(post_graphql(document)))()
    assert result.response.status_code == 200
    assert response_json(result.response) == {"data": expected}
    assert sync_payload == {"data": expected}
    assert table_reads(recorded, *_CARD_TABLES) == _ONE_CARD_STATEMENT, recorded
    assert async_sql == recorded


def _innermost_type_name(field: JSONObject) -> object:
    """The named type an introspected input field's ``type`` wraps, unwrapping every ``ofType``."""
    field_type = json_object(field, "type")
    while field_type.get("ofType") is not None:
        field_type = json_object(field_type, "ofType")
    return field_type["name"]


def test_kanban_card_order_input_type_exposes_only_column_backed_all_fields() -> None:
    """``Meta.fields = "__all__"`` exposes FK columns but not reverse/M2M managers."""
    data = _graphql_data(
        """
        query {
          __type(name: "CardOrderInputType") {
            inputFields {
              name
              type {
                kind
                name
                ofType {
                  kind
                  name
                  ofType {
                    kind
                    name
                  }
                }
              }
            }
          }
        }
        """,
    )
    fields = {
        json_str(field, "name"): json_object(field)
        for field in json_list(data, "__type", "inputFields")
    }

    column_backed = (
        "status",
        "targetVersion",
        "priority",
        "relativeSize",
    )
    assert {name: _innermost_type_name(fields[name]) for name in column_backed} == dict.fromkeys(
        column_backed,
        "Ordering",
    )

    # ``milestone`` is a derived property (no column), so it is absent from
    # the order-input surface alongside the reverse/M2M/property fields.
    assert {
        "milestone",
        "dependencies",
        "dependents",
        "parity",
        "labels",
        "glossaryTerms",
        "items",
        "uuid",
    }.isdisjoint(fields)


@pytest.mark.django_db
def test_select_derived_card_id_slug_blocked_and_ready_fields() -> None:
    """The derived ``cardId`` / ``slug`` / ``isBlocked`` / ``isReady`` fields resolve.

    The seeded board's ``Filtering subsystem`` is ``done`` (its card id drops the
    milestone segment and it is neither blocked nor ready); ``DjangoConnectionField``
    is ``todo`` and depends only on that shipped card, so it is ready and unblocked.
    """
    _seed_board()
    _assert_graphql_data(
        """
        query {
          allCards(orderBy: [{ number: ASC }]) {
            title
            cardId
            slug
            isBlocked
            isReady
          }
        }
        """,
        {
            "allCards": [
                {
                    "title": "Filtering subsystem",
                    "cardId": "DONE-021-0.0.8",
                    "slug": "filtering_subsystem",
                    "isBlocked": False,
                    "isReady": False,
                },
                {
                    "title": "DjangoConnectionField",
                    "cardId": "TODO-ALPHA-024-0.0.8",
                    "slug": "djangoconnectionfield",
                    "isBlocked": False,
                    "isReady": True,
                },
            ],
        },
    )


@pytest.mark.django_db
def test_ready_cards_excludes_a_blocked_todo_card() -> None:
    """A ``todo`` card gated by an unfinished ``blocked_by`` edge is not ``ready``."""
    _seed_board()
    blocked_by = models.CardReferenceKind.objects.create(
        key="blocked_by",
        label="Blocked by",
        order=1,
    )
    blocker = models.Card.objects.get(number=24)  # DjangoConnectionField, still todo
    blocked = models.Card.objects.create(
        title="Blocked feature",
        number=25,
        status=models.Status.objects.get(key="todo"),
        target_version=models.TargetVersion.objects.get(number="0.0.8"),
        priority=models.Priority.objects.get(key="high"),
        relative_size=models.RelativeSize.objects.get(key="m"),
    )
    models.CardReference.objects.create(
        source_card=blocked,
        target_card=blocker,
        kind=blocked_by,
    )

    # ``Blocked feature`` is todo but blocked, so it stays out of ``readyCards``;
    # ``DjangoConnectionField`` (todo, dependency done) remains ready.
    _assert_graphql_data(
        "query { readyCards { title } }",
        {"readyCards": [{"title": "DjangoConnectionField"}]},
    )
    blocked.refresh_from_db()
    assert blocked.is_blocked is True
    assert blocked.is_ready is False
