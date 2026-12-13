"""Live GraphQL HTTP tests for the kanban write surface.

Exercises every kanban mutation over a real ``/graphql/`` request per the
``test_query/README.md`` live-first mandate: each mutation gets a happy path plus a
representative failure path across the three failure classes the surface must map
(illegal status transition, unknown lookup, permission denied). Writes are staff-only
(``IsStaffUser``), so the happy paths log in a staff user via ``force_login`` (the
``test_library_api`` / ``test_products_api`` idiom); the permission-denied path posts
anonymously and asserts a top-level GraphQL error with no board mutation.
"""

from __future__ import annotations

import pytest
from apps.kanban import factories as kf
from apps.kanban import models
from apps.kanban import schema as kanban_schema
from apps.kanban.signals import CARD_STATUS_TRANSITION_ERROR
from apps.products.services import create_users
from config import schema as config_schema
from django.contrib.auth.models import User
from django.test import Client
from django.urls import include, path
from graphql_client import JSONObject, async_schema_view, json_at, json_list, json_object, json_str
from graphql_client import graphql_payload as _graphql_payload

from django_strawberry_framework.testing import AsyncTestClient
from django_strawberry_framework.testing.relay import global_id_for

pytestmark = pytest.mark.urls(__name__)


_async_graphql_view = async_schema_view(lambda: config_schema.schema)


urlpatterns = [
    path("", include("config.urls")),
    path("graphql-kanban-async/", _async_graphql_view),
]


@pytest.fixture(autouse=True)
def _lookups() -> None:
    for key in (
        "backlog",
        "todo",
        "wip",
        "done",
    ):
        kf.make_status(key)
    kf.make_priority("medium")
    kf.make_relative_size("s", order=1)
    kf.make_section("scope")
    kf.make_card_reference_kind("dependency")
    kf.make_card_reference_kind("related")
    kf.make_actor("maintainer")
    kf.make_attempt_outcome("succeeded")
    kf.make_verification_kind("manual")


def _staff_client() -> Client:
    """Authenticate the staff row each caller created through the catalog auth seed."""
    client = Client()
    client.force_login(User.objects.get(username="staff_1"))
    return client


def _card_gid(card: models.Card) -> str:
    return global_id_for(kanban_schema.CardType, card.pk)


def _run(query: str, variables: dict[str, object], *, client: Client) -> JSONObject:
    """POST a mutation and return the parsed payload (top-level and envelope both readable)."""
    return _graphql_payload(query, client=client, variables=variables)


_SET_STATUS = (
    "mutation($d: SetCardStatusFormInput!) { setCardStatus(data: $d) "
    "{ ok errors { field messages codes } } }"
)
_SET_STATUS_WITH_PATH = (
    "mutation($d: SetCardStatusFormInput!) { setCardStatus(data: $d) "
    "{ ok errors { field messages codes path } } }"
)
#: The status signal guard's save-time ``ValidationError`` (a bare message: no field,
#: no code) as the plain-form pipeline maps it: the root ``"__all__"`` bucket.
_ILLEGAL_TODO_TO_DONE_ERRORS = [
    {
        "field": "__all__",
        "messages": [CARD_STATUS_TRANSITION_ERROR.format(old="todo", new="done")],
        "codes": [],
        "path": [],
    },
]


@pytest.mark.django_db
def test_set_card_status_happy_path() -> None:
    create_users(1)
    card = kf.make_card(status=kf.make_status("todo"))
    client = _staff_client()
    payload = _run(
        _SET_STATUS,
        {"d": {"cardId": _card_gid(card), "statusKey": "wip", "actorKey": "maintainer"}},
        client=client,
    )
    assert "errors" not in payload, payload
    assert json_at(payload, "data", "setCardStatus") == {"ok": True, "errors": []}
    card.refresh_from_db()
    assert card.status.key == "wip"
    assert card.transitions.filter(to_status__key="wip").exists()


@pytest.mark.django_db
def test_set_card_status_illegal_transition_returns_envelope() -> None:
    """The status signal guard's save-time ``ValidationError`` is the ``__all__`` envelope.

    The guard raises from a ``pre_save`` receiver inside ``perform_mutate``; the
    plain-form pipeline maps it to ``{ok: false}`` with one root non-field error and
    rolls the write back.
    """
    create_users(1)
    card = kf.make_card(status=kf.make_status("todo"))
    client = _staff_client()
    payload = _run(
        _SET_STATUS_WITH_PATH,
        {"d": {"cardId": _card_gid(card), "statusKey": "done", "actorKey": "maintainer"}},
        client=client,
    )
    assert "errors" not in payload, payload
    envelope = json_object(payload, "data", "setCardStatus")
    assert envelope == {"ok": False, "errors": _ILLEGAL_TODO_TO_DONE_ERRORS}
    card.refresh_from_db()
    assert card.status.key == "todo"


@pytest.mark.django_db
def test_set_card_status_permission_denied_anonymous() -> None:
    card = kf.make_card(status=kf.make_status("todo"))
    payload = _run(
        _SET_STATUS,
        {"d": {"cardId": _card_gid(card), "statusKey": "wip", "actorKey": "maintainer"}},
        client=Client(),
    )
    assert payload["data"] is None
    errors = json_list(payload, "errors")
    assert len(errors) == 1
    assert json_at(errors, 0, "message") == "Not authorized to form SetCardStatus."
    assert json_at(errors, 0, "path") == ["setCardStatus"]
    assert not card.transitions.exists()
    card.refresh_from_db()
    assert card.status.key == "todo"


@pytest.mark.django_db
def test_set_card_status_unknown_lookup_envelope_uses_all_sentinel() -> None:
    """An unknown ``statusKey`` is an in-band ``unknown_lookup`` on ``__all__``."""
    create_users(1)
    card = kf.make_card(status=kf.make_status("todo"))
    client = _staff_client()
    payload = _run(
        _SET_STATUS,
        {"d": {"cardId": _card_gid(card), "statusKey": "nope", "actorKey": "maintainer"}},
        client=client,
    )
    assert "errors" not in payload, payload
    envelope = json_object(payload, "data", "setCardStatus")
    assert envelope == {
        "ok": False,
        "errors": [
            {
                "field": "__all__",
                "codes": ["unknown_lookup"],
                "messages": ["Unknown Status key='nope'. Valid values: backlog, done, todo, wip"],
            },
        ],
    }
    card.refresh_from_db()
    assert card.status.key == "todo"
    assert not card.transitions.exists()


@pytest.mark.django_db
def test_set_card_status_form_errors_key_to_the_input_fields_sent() -> None:
    """A plain-form validation error keys to the GraphQL input field, never the form field.

    ``SetCardStatusForm`` declares ``status_key`` / ``actor_key``; the generated input
    exposes them as ``statusKey`` / ``actorKey``. Blank values fail the form's own
    ``required`` check, and each error comes back under the name the client sent, with
    the matching one-segment ``path``.
    """
    create_users(1)
    card = kf.make_card(status=kf.make_status("todo"))
    client = _staff_client()
    payload = _run(
        (
            "mutation($d: SetCardStatusFormInput!) { setCardStatus(data: $d) { ok "
            "errors { field path codes } } }"
        ),
        {"d": {"cardId": _card_gid(card), "statusKey": "", "actorKey": ""}},
        client=client,
    )
    assert "errors" not in payload, payload
    envelope = json_object(payload, "data", "setCardStatus")
    assert envelope["ok"] is False
    assert sorted(json_list(envelope, "errors"), key=lambda error: json_str(error, "field")) == [
        {"field": "actorKey", "path": ["actorKey"], "codes": ["required"]},
        {"field": "statusKey", "path": ["statusKey"], "codes": ["required"]},
    ]
    card.refresh_from_db()
    assert card.status.key == "todo"


@pytest.mark.django_db
def test_create_card_from_spec_happy_path() -> None:
    create_users(1)
    version = kf.make_target_version("9.9.9")
    client = _staff_client()
    payload = _run(
        (
            "mutation($d: CreateCardFromSpecFormInput!) { createCardFromSpec(data: "
            "$d) { ok errors { field messages } } }"
        ),
        {
            "d": {
                "title": "Live card",
                "targetVersion": version.number,
                "relativeSize": "s",
                "priority": "medium",
            },
        },
        client=client,
    )
    assert "errors" not in payload, payload
    assert json_at(payload, "data", "createCardFromSpec") == {"ok": True, "errors": []}
    assert models.Card.objects.filter(title="Live card").exists()


@pytest.mark.django_db
def test_create_card_from_spec_duplicate_title_envelope() -> None:
    create_users(1)
    version = kf.make_target_version("9.9.9")
    kf.make_card(title="Dup card")
    client = _staff_client()
    payload = _run(
        (
            "mutation($d: CreateCardFromSpecFormInput!) { createCardFromSpec(data: "
            "$d) { ok errors { field messages codes } } }"
        ),
        {"d": {"title": "Dup card", "targetVersion": version.number, "relativeSize": "s"}},
        client=client,
    )
    assert "errors" not in payload, payload
    envelope = json_object(payload, "data", "createCardFromSpec")
    assert envelope["ok"] is False
    assert json_at(envelope, "errors", 0, "codes") == ["duplicate_card_title"]


@pytest.mark.django_db
def test_move_card_number_happy_path() -> None:
    create_users(1)
    kf.make_card(number=1)
    card = kf.make_card(number=2)
    kf.make_card(number=3)
    client = _staff_client()
    payload = _run(
        "mutation($d: MoveCardNumberFormInput!) { moveCardNumber(data: $d) { ok errors { field codes } } }",
        {"d": {"cardId": _card_gid(card), "number": 1}},
        client=client,
    )
    assert "errors" not in payload, payload
    assert json_at(payload, "data", "moveCardNumber", "ok") is True
    card.refresh_from_db()
    assert card.number == 1


@pytest.mark.django_db
def test_move_card_number_out_of_range_envelope() -> None:
    create_users(1)
    card = kf.make_card(number=1)
    client = _staff_client()
    payload = _run(
        "mutation($d: MoveCardNumberFormInput!) { moveCardNumber(data: $d) { ok errors { field codes } } }",
        {"d": {"cardId": _card_gid(card), "number": 99}},
        client=client,
    )
    assert "errors" not in payload, payload
    envelope = json_object(payload, "data", "moveCardNumber")
    assert envelope["ok"] is False
    assert json_at(envelope, "errors", 0, "codes") == ["card_number_out_of_range"]


@pytest.mark.django_db
def test_add_dependency_happy_path() -> None:
    create_users(1)
    dependency = kf.make_card(number=1)
    dependent = kf.make_card(number=2)
    client = _staff_client()
    payload = _run(
        "mutation($d: AddDependencyFormInput!) { addDependency(data: $d) { ok errors { field } } }",
        {"d": {"sourceCardId": _card_gid(dependent), "targetCardId": _card_gid(dependency)}},
        client=client,
    )
    assert "errors" not in payload, payload
    assert json_at(payload, "data", "addDependency", "ok") is True
    assert models.CardReference.objects.filter(
        source_card=dependent,
        target_card=dependency,
        kind__key="dependency",
    ).exists()


@pytest.mark.django_db
def test_add_dependency_invalid_kind_envelope() -> None:
    create_users(1)
    dependency = kf.make_card(number=1)
    dependent = kf.make_card(number=2)
    client = _staff_client()
    payload = _run(
        "mutation($d: AddDependencyFormInput!) { addDependency(data: $d) { ok errors { field codes } } }",
        {
            "d": {
                "sourceCardId": _card_gid(dependent),
                "targetCardId": _card_gid(dependency),
                "kind": "related",
            },
        },
        client=client,
    )
    envelope = json_object(payload, "data", "addDependency")
    assert envelope["ok"] is False
    assert json_at(envelope, "errors", 0, "codes") == ["invalid_dependency_kind"]


@pytest.mark.django_db
def test_remove_dependency_happy_path() -> None:
    create_users(1)
    dependency = kf.make_card(number=1)
    dependent = kf.make_card(number=2)
    kf.make_card_reference(
        source_card=dependent,
        target_card=dependency,
        kind=kf.make_card_reference_kind("dependency"),
    )
    client = _staff_client()
    payload = _run(
        "mutation($d: RemoveDependencyFormInput!) { removeDependency(data: $d) { ok errors { field } } }",
        {"d": {"sourceCardId": _card_gid(dependent), "targetCardId": _card_gid(dependency)}},
        client=client,
    )
    assert "errors" not in payload, payload
    assert json_at(payload, "data", "removeDependency", "ok") is True
    assert not models.CardReference.objects.filter(
        source_card=dependent,
        target_card=dependency,
    ).exists()


@pytest.mark.django_db
def test_set_card_item_complete_happy_path() -> None:
    create_users(1)
    item = kf.make_card_item(section=kf.make_section("scope"), is_complete=False)
    client = _staff_client()
    payload = _run(
        (
            "mutation($d: SetCardItemCompleteFormInput!) { "
            "setCardItemComplete(data: $d) { ok errors { field } } }"
        ),
        {"d": {"itemId": item.pk, "complete": True}},
        client=client,
    )
    assert "errors" not in payload, payload
    assert json_at(payload, "data", "setCardItemComplete", "ok") is True
    item.refresh_from_db()
    assert item.is_complete is True


@pytest.mark.django_db
def test_verify_card_item_happy_path() -> None:
    create_users(1)
    item = kf.make_card_item(section=kf.make_section("scope"))
    client = _staff_client()
    payload = _run(
        "mutation($d: VerifyCardItemFormInput!) { verifyCardItem(data: $d) { ok errors { field } } }",
        {"d": {"itemId": item.pk, "actorKey": "maintainer", "kindKey": "manual"}},
        client=client,
    )
    assert "errors" not in payload, payload
    assert json_at(payload, "data", "verifyCardItem", "ok") is True
    item.refresh_from_db()
    assert item.is_complete is True
    assert item.verified_at is not None
    verification_kind = item.verification_kind
    assert verification_kind is not None
    assert verification_kind.key == "manual"


@pytest.mark.django_db
def test_verify_card_item_unknown_kind_envelope() -> None:
    create_users(1)
    item = kf.make_card_item(section=kf.make_section("scope"))
    client = _staff_client()
    payload = _run(
        "mutation($d: VerifyCardItemFormInput!) { verifyCardItem(data: $d) { ok errors { field codes } } }",
        {"d": {"itemId": item.pk, "actorKey": "maintainer", "kindKey": "nope"}},
        client=client,
    )
    envelope = json_object(payload, "data", "verifyCardItem")
    assert envelope["ok"] is False
    assert json_at(envelope, "errors", 0, "codes") == ["unknown_lookup"]


@pytest.mark.django_db
def test_record_and_finish_work_attempt_happy_path() -> None:
    create_users(1)
    card = kf.make_card()
    client = _staff_client()
    opened = _run(
        "mutation($d: RecordWorkAttemptFormInput!) { recordWorkAttempt(data: $d) { ok errors { field } } }",
        {"d": {"cardId": _card_gid(card), "actorKey": "maintainer", "summary": "attempt"}},
        client=client,
    )
    assert "errors" not in opened, opened
    assert json_at(opened, "data", "recordWorkAttempt", "ok") is True
    attempt = models.WorkAttempt.objects.get(card=card)
    assert attempt.outcome_id is None
    finished = _run(
        "mutation($d: FinishWorkAttemptFormInput!) { finishWorkAttempt(data: $d) { ok errors { field } } }",
        {"d": {"attemptId": attempt.pk, "outcomeKey": "succeeded"}},
        client=client,
    )
    assert "errors" not in finished, finished
    assert json_at(finished, "data", "finishWorkAttempt", "ok") is True
    attempt.refresh_from_db()
    outcome = attempt.outcome
    assert outcome is not None
    assert outcome.key == "succeeded"
    assert attempt.ended_at is not None


@pytest.mark.django_db
def test_finish_work_attempt_unknown_outcome_envelope() -> None:
    create_users(1)
    attempt = kf.make_work_attempt(card=kf.make_card(), actor=kf.make_actor("maintainer"))
    client = _staff_client()
    payload = _run(
        (
            "mutation($d: FinishWorkAttemptFormInput!) { finishWorkAttempt(data: "
            "$d) { ok errors { field codes } } }"
        ),
        {"d": {"attemptId": attempt.pk, "outcomeKey": "nope"}},
        client=client,
    )
    envelope = json_object(payload, "data", "finishWorkAttempt")
    assert envelope["ok"] is False
    assert json_at(envelope, "errors", 0, "codes") == ["unknown_lookup"]


@pytest.mark.django_db
def test_record_decision_happy_path() -> None:
    create_users(1)
    client = _staff_client()
    payload = _run(
        "mutation($d: RecordDecisionFormInput!) { recordDecision(data: $d) { ok errors { field } } }",
        {"d": {"actorKey": "maintainer", "question": "Ship?", "choice": "yes"}},
        client=client,
    )
    assert "errors" not in payload, payload
    assert json_at(payload, "data", "recordDecision", "ok") is True
    assert models.Decision.objects.filter(question="Ship?", card__isnull=True).exists()


@pytest.mark.django_db
def test_set_card_files_predicted_happy_path() -> None:
    create_users(1)
    card = kf.make_card(status=kf.make_status("todo"))
    path = "django_strawberry_framework/mutations_ws3b_live_probe.py"
    client = _staff_client()
    payload = _run(
        "mutation($d: SetCardFilesFormInput!) { setCardFiles(data: $d) { ok errors { field } } }",
        {"d": {"cardId": _card_gid(card), "kind": "predicted", "paths": [path]}},
        client=client,
    )
    assert "errors" not in payload, payload
    assert json_at(payload, "data", "setCardFiles", "ok") is True
    assert card.path_links.filter(path__path=path, kind="predicted").exists()


@pytest.mark.django_db
def test_set_card_files_outside_root_envelope() -> None:
    create_users(1)
    card = kf.make_card(status=kf.make_status("todo"))
    client = _staff_client()
    payload = _run(
        "mutation($d: SetCardFilesFormInput!) { setCardFiles(data: $d) { ok errors { field codes } } }",
        {"d": {"cardId": _card_gid(card), "kind": "predicted", "paths": ["outside/root/foo.py"]}},
        client=client,
    )
    assert "errors" not in payload, payload
    envelope = json_object(payload, "data", "setCardFiles")
    assert envelope["ok"] is False
    assert json_at(envelope, "errors", 0, "codes") == ["tracked_path_outside_roots"]


@pytest.mark.django_db
@pytest.mark.parametrize("bad", [0, False])
def test_set_card_files_rejects_a_falsy_non_list_without_clearing_links(bad: object) -> None:
    create_users(1)
    card = kf.make_card(status=kf.make_status("todo"))
    path = "django_strawberry_framework/mutations_ws3b_live_probe.py"
    client = _staff_client()
    mutation = "mutation($d: SetCardFilesFormInput!) { setCardFiles(data: $d) { ok errors { field codes } } }"
    seeded = _run(
        mutation,
        {"d": {"cardId": _card_gid(card), "kind": "predicted", "paths": [path]}},
        client=client,
    )
    assert json_at(seeded, "data", "setCardFiles", "ok") is True
    payload = _run(
        mutation,
        {"d": {"cardId": _card_gid(card), "kind": "predicted", "paths": bad}},
        client=client,
    )
    assert "errors" not in payload, payload
    envelope = json_object(payload, "data", "setCardFiles")
    assert envelope["ok"] is False
    assert json_at(envelope, "errors", 0, "codes") == ["invalid_tracked_path"]
    assert card.path_links.filter(path__path=path, kind="predicted").exists()


@pytest.mark.django_db
@pytest.mark.parametrize(
    "sent",
    [
        pytest.param(
            '["django_strawberry_framework/mutations_ws3b_live_probe.py"]',
            id="json-text",
        ),
        pytest.param("django_strawberry_framework/mutations_ws3b_live_probe.py", id="one-path"),
    ],
)
def test_set_card_files_reads_a_json_string_as_a_string(sent: str) -> None:
    """A JSON string sent to the plain form's ``forms.JSONField`` reaches the service as a string.

    ``paths`` is ``JSON``, and the field's ``to_python`` parses a string as JSON text, so the
    value is bound as the field's presentation of it, its JSON text: a string whose text is a
    JSON list is the string, never the list it spells, and a path is the string, never "Enter a
    valid JSON." The service refuses a string as no list, and no link is written.
    """
    create_users(1)
    card = kf.make_card(status=kf.make_status("todo"))
    client = _staff_client()
    payload = _run(
        "mutation($d: SetCardFilesFormInput!) { setCardFiles(data: $d) { ok errors { field codes } } }",
        {"d": {"cardId": _card_gid(card), "kind": "predicted", "paths": sent}},
        client=client,
    )
    assert payload == {
        "data": {
            "setCardFiles": {
                "ok": False,
                "errors": [{"field": "__all__", "codes": ["invalid_tracked_path"]}],
            },
        },
    }, payload
    assert not card.path_links.exists()


# An allowlisted package path (constants.py TRACKED_FILE_PATHS) so the strict
# changed-file writer accepts it without a planned-row escape.
_ALLOWLISTED_PATH = "django_strawberry_framework/filters/base.py"


@pytest.mark.django_db
def test_set_card_files_changed_happy_path() -> None:
    create_users(1)
    card = kf.make_card(status=kf.make_status("done"))
    client = _staff_client()
    payload = _run(
        "mutation($d: SetCardFilesFormInput!) { setCardFiles(data: $d) { ok errors { field } } }",
        {"d": {"cardId": _card_gid(card), "kind": "changed", "paths": [_ALLOWLISTED_PATH]}},
        client=client,
    )
    assert "errors" not in payload, payload
    assert json_at(payload, "data", "setCardFiles", "ok") is True
    assert card.path_links.filter(path__path=_ALLOWLISTED_PATH, kind="changed").exists()


@pytest.mark.django_db
def test_set_card_files_unencodable_path_is_field_error_not_a_crash() -> None:
    create_users(1)
    card = kf.make_card(status=kf.make_status("todo"))
    client = _staff_client()
    payload = _run(
        "mutation($d: SetCardFilesFormInput!) { setCardFiles(data: $d) { ok errors { field codes } } }",
        {
            "d": {
                "cardId": _card_gid(card),
                "kind": "predicted",
                "paths": [
                    "django_strawberry_framework/surrogate_ok.py",
                    "django_strawberry_framework/\ud800.py",
                ],
            },
        },
        client=client,
    )
    assert "errors" not in payload, payload
    envelope = json_object(payload, "data", "setCardFiles")
    assert envelope["ok"] is False
    assert envelope["errors"] == [{"field": "paths.1", "codes": ["invalid"]}]
    assert not card.path_links.exists()
    assert not models.TrackedPath.objects.filter(path__contains="surrogate_ok").exists()


@pytest.mark.django_db
def test_set_card_files_changed_on_undone_card_envelope() -> None:
    create_users(1)
    card = kf.make_card(status=kf.make_status("todo"))
    client = _staff_client()
    payload = _run(
        "mutation($d: SetCardFilesFormInput!) { setCardFiles(data: $d) { ok errors { field codes } } }",
        {"d": {"cardId": _card_gid(card), "kind": "changed", "paths": [_ALLOWLISTED_PATH]}},
        client=client,
    )
    assert "errors" not in payload, payload
    envelope = json_object(payload, "data", "setCardFiles")
    assert envelope["ok"] is False
    assert json_at(envelope, "errors", 0, "codes") == ["changed_files_on_undone_card"]
    assert not card.path_links.exists()


@pytest.mark.django_db
def test_create_card_from_spec_number_branch_places_and_shifts() -> None:
    """Passing an explicit ``number`` inserts the card at that slot and shifts neighbours up."""
    create_users(1)
    version = kf.make_target_version("9.9.9")
    kf.make_card(number=1, title="Board one")
    second = kf.make_card(number=2, title="Board two")
    client = _staff_client()
    payload = _run(
        (
            "mutation($d: CreateCardFromSpecFormInput!) { createCardFromSpec(data: "
            "$d) { ok errors { field messages } } }"
        ),
        {
            "d": {
                "title": "Inserted card",
                "targetVersion": version.number,
                "relativeSize": "s",
                "number": 2,
            },
        },
        client=client,
    )
    assert "errors" not in payload, payload
    assert json_at(payload, "data", "createCardFromSpec") == {"ok": True, "errors": []}
    inserted = models.Card.objects.get(title="Inserted card")
    assert inserted.number == 2
    second.refresh_from_db()
    assert second.number == 3


@pytest.fixture
def async_kanban_card() -> tuple[models.Card, User]:
    """Seed lookups, a TODO card, and a staff user, committed so the async view thread sees them.

    ``AsyncTestClient`` posts through Django's in-process async handler, running
    the native async package view and its async mutation pipeline. The worker's
    connection sees committed rows, so a synchronous fixture seeds them under
    ``django_db(transaction=True)`` before the async test begins.
    """
    create_users(1)
    for key in (
        "backlog",
        "todo",
        "wip",
        "done",
    ):
        kf.make_status(key)
    kf.make_priority("medium")
    kf.make_relative_size("s", order=1)
    kf.make_actor("maintainer")
    card = kf.make_card(status=kf.make_status("todo"))
    user = User.objects.get(username="staff_1")
    return (card, user)


@pytest.mark.django_db(transaction=True)
async def test_set_card_status_illegal_transition_async_envelope(
    async_kanban_card: tuple[models.Card, User],
) -> None:
    """Drive one mutation through ``resolve_async``: an illegal transition maps to the envelope.

    The async color of ``test_set_card_status_illegal_transition_returns_envelope``:
    the plain-form pipeline maps the signal guard's save-time ``ValidationError``
    out of ``perform_mutate`` onto the ``{ok: false, errors}`` write envelope
    rather than a top-level GraphQL error.
    """
    card, user = async_kanban_card
    client = AsyncTestClient("/graphql-kanban-async/")
    async with client.login(user):
        res = await client.query(
            _SET_STATUS_WITH_PATH,
            variables={
                "d": {"cardId": _card_gid(card), "statusKey": "done", "actorKey": "maintainer"},
            },
        )
    assert res.data is not None
    assert res.data["setCardStatus"] == {"ok": False, "errors": _ILLEGAL_TODO_TO_DONE_ERRORS}
    assert await models.Card.objects.filter(pk=card.pk, status__key="todo").aexists()
    assert not await models.CardTransition.objects.filter(card_id=card.pk).aexists()


@pytest.mark.django_db(transaction=True)
async def test_set_card_status_unknown_lookup_async_envelope(
    async_kanban_card: tuple[models.Card, User],
) -> None:
    """A ``KanbanServiceError`` on the async transport maps to the ``__all__`` envelope.

    The async color of ``test_set_card_status_unknown_lookup_envelope_uses_all_sentinel``:
    the inherited ``resolve_async`` runs ``_ServiceErrorMixin.resolve_sync`` in one
    ``sync_to_async`` call, so its ``except`` arm turns the service error into the
    write envelope rather than a top-level GraphQL error.
    """
    card, user = async_kanban_card
    client = AsyncTestClient("/graphql-kanban-async/")
    async with client.login(user):
        res = await client.query(
            _SET_STATUS_WITH_PATH,
            variables={
                "d": {"cardId": _card_gid(card), "statusKey": "nope", "actorKey": "maintainer"},
            },
        )
    assert res.errors is None
    assert res.data is not None
    assert res.data["setCardStatus"] == {
        "ok": False,
        "errors": [
            {
                "field": "__all__",
                "messages": ["Unknown Status key='nope'. Valid values: backlog, done, todo, wip"],
                "codes": ["unknown_lookup"],
                "path": [],
            },
        ],
    }
    assert await models.Card.objects.filter(pk=card.pk, status__key="todo").aexists()
    assert not await models.CardTransition.objects.filter(card_id=card.pk).aexists()
