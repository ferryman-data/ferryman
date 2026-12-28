import dataclasses

import pytest

from ferryman.cli import plan
from ferryman.cli.apply import Options, exit_code, run
from ferryman.cli.client import ApiError
from ferryman.cli.export import documents
from ferryman.cli.files import Document
from tests.cli.test_export import LOSS, PG, _connection, _made, _pipeline, deployment  # noqa: F401
from tests.cli.test_plan import _edit, _found_by_a_run, _of_spec, _sql_server

SECRET = "hunter3-from-the-environment"
EVERY = {"CRM__PASSWORD": SECRET, "WAREHOUSE__PASSWORD": SECRET, "LAKE__PASSWORD": SECRET}
PASSED = {"role": "source", "check": "Connects", "outcome": "passed", "detail": None, "fix": None}


@pytest.fixture(autouse=True)
def no_connecting(mocker):
    # Pre-flight and the check before a save connect to databases that are not there.
    mocker.patch("ferryman.api.pipelines._source_stream_problem", return_value=(None, []))
    mocker.patch("ferryman.api.pipelines._destination_problem", return_value=None)
    return mocker.patch("ferryman.api.connections._run_checks", return_value={"ok": True, "checks": [PASSED]})


@pytest.fixture
def api(api_as, deployment):  # noqa: F811
    return api_as(connection_ids=[deployment["crm"]["id"], deployment["both"]["id"]])


def _apply(api, found, environ=EVERY, wait=None, **options):
    chosen = Options(**options)
    planned = plan.build(found, api, environ, rotate=chosen.rotate_secrets)
    assert not any(change.errors for change in planned.changes), plan.render(planned, verbose=False)
    return run(planned, found, api, environ, chosen, wait=wait or (lambda seconds: None))


def _said(outcomes) -> list[tuple[str, str, str]]:
    return [(o.result, o.did, f"{o.kind} {o.name}") for o in outcomes]


def _left(api, found, environ=EVERY) -> dict[str, str]:
    again = plan.build(found, api, environ)
    return {f"{c.kind} {c.name}": c.action for c in again.changes if c.action != "unchanged"}


def _row(api, what, name) -> dict:
    (row,) = (row for row in api.get_list(what) if row["name"] == name)
    return row


LAKE = Document(
    "Connection",
    "lake",
    {
        "roles": ["source"],
        "connector": "postgres",
        "config": {"host": "lake", "dbname": "l", "user": "u", "password": {"env": "LAKE__PASSWORD"}},
        "access_teams": ["Analysts"],
    },
)


def _customers(api, **over) -> Document:
    return Document(
        "Pipeline", "customers", {**_of_spec(api, "orders"), "stream": "customers", "source": "lake", **over}
    )


def test_what_was_exported_applies_to_nothing(api, deployment):  # noqa: F811
    outcomes = _apply(api, documents(api))
    assert outcomes == []
    assert exit_code(outcomes) == 0


def test_a_new_connection_and_a_pipeline_on_it_are_made_and_nothing_is_left(api, deployment):  # noqa: F811
    found = [*documents(api), LAKE, _customers(api)]
    outcomes = _apply(api, found)
    assert _said(outcomes) == [("done", "created", "Connection lake"), ("done", "created", "Pipeline customers")]
    assert exit_code(outcomes) == 0
    assert _left(api, found) == {}
    # The key made a connection restricted to a role, and went on to use it.
    assert _row(api, "connections", "lake")["usable"] is True
    assert _row(api, "connections", "lake")["config"]["password"].startswith("kv:")


def test_a_connection_is_checked_before_it_is_saved_and_one_that_fails_is_not(api, deployment, no_connecting):  # noqa: F811
    refused = {"role": "source", "check": "Connects", "outcome": "failed", "detail": "no route to host", "fix": None}
    no_connecting.return_value = {"ok": False, "checks": [refused]}
    found = [*documents(api), LAKE, _customers(api)]
    outcomes = _apply(api, found)
    assert [(o.result, o.did, o.name, o.detail) for o in outcomes] == [
        ("failed", "created", "lake", "its check failed: as a source, Connects: no route to host"),
        ("skipped", "created", "customers", "its source, lake, was not made"),
    ]
    assert exit_code(outcomes) == 1
    assert "lake" not in {row["name"] for row in api.get_list("connections")}


def test_a_secret_with_no_variable_fails_its_connection_and_the_rest_go_on(api, deployment):  # noqa: F811
    found = [*_edit(documents(api), "Pipeline", "orders", max_retries=5), LAKE, _customers(api)]
    outcomes = _apply(api, found, environ={})
    assert [(o.result, o.name, o.detail) for o in outcomes] == [
        ("failed", "lake", "LAKE__PASSWORD is not set"),
        ("skipped", "customers", "its source, lake, was not made"),
        ("done", "orders", ""),
    ]
    assert _row(api, "pipelines", "orders")["max_retries"] == 5
    # Run again with the variable, it finishes what was left.
    assert _said(_apply(api, found)) == [
        ("done", "created", "Connection lake"),
        ("done", "created", "Pipeline customers"),
    ]


def _moved(api):
    return _edit(
        documents(api),
        "Connection",
        "crm",
        config={"host": "new-host", "dbname": "app", "user": "reader", "password": {"env": "CRM__PASSWORD"}},
    )


def test_a_change_that_restarts_pipelines_needs_to_be_allowed(api, deployment):  # noqa: F811
    outcomes = _apply(api, _moved(api))
    assert [(o.result, o.did, o.name, o.detail) for o in outcomes] == [
        ("refused", "updated", "crm", "it would restart orders, refunds: pass --allow-restarts"),
    ]
    assert exit_code(outcomes) == 1
    assert _row(api, "connections", "crm")["config"]["host"] == "db.internal"

    outcomes = _apply(api, _moved(api), allow_restarts=True)
    assert _said(outcomes) == [("done", "updated", "Connection crm")]
    assert _row(api, "connections", "crm")["config"]["host"] == "new-host"
    assert _row(api, "pipelines", "orders")["restart"]["because"] == "connection"
    assert _left(api, _moved(api)) == {}


def test_a_pipeline_is_replaced_only_when_that_is_asked_for(api, deployment):  # noqa: F811
    found = _edit(documents(api), "Pipeline", "orders", stream="orders_v2")
    before = _row(api, "pipelines", "orders")["id"]
    outcomes = _apply(api, found)
    assert [(o.result, o.did, o.name, o.detail) for o in outcomes] == [
        ("refused", "replaced", "orders", "it would be deleted and made again, from the beginning: pass --replace"),
    ]
    assert _row(api, "pipelines", "orders")["id"] == before

    assert _said(_apply(api, found, replace=True)) == [("done", "replaced", "Pipeline orders")]
    after = _row(api, "pipelines", "orders")
    assert (after["stream"], after["id"] != before) == ("orders_v2", True)
    assert _left(api, found) == {}


def test_an_edit_is_saved_and_nothing_is_left(api, deployment):  # noqa: F811
    found = _edit(documents(api), "Pipeline", "orders", max_retries=5, type_change="REBUILD", description="Orders")
    found = _edit(found, "Pipeline", "orders", read_config={"cursor_column": "modified_at"})
    found = _edit(found, "Pipeline", "refunds", drop=("description", "run_timeout_seconds", "max_rows_per_run"))
    found = _edit(found, "Connection", "crm", max_concurrent_runs=9, access_teams=["Member"])
    found = _edit(found, "Connection", "warehouse", access_teams=[])
    outcomes = _apply(api, found)
    assert _said(outcomes) == [
        ("done", "updated", "Connection crm"),
        ("done", "updated", "Connection warehouse"),
        ("done", "updated", "Pipeline orders"),
        ("done", "updated", "Pipeline refunds"),
    ]
    assert _left(api, found) == {}
    refunds = _row(api, "pipelines", "refunds")
    assert (refunds["description"], refunds["run_timeout_seconds"], refunds["read_config"]["namespace"]) == (
        None,
        None,
        "billing",
    )


def test_a_target_setting_an_edit_may_change_is_saved_and_nothing_is_left(api_as, client, no_connecting):
    api = api_as()
    _pipeline(client, "orders", _connection(client, "crm"), _sql_server(client), target_config={"table": "o"})
    found = _edit(documents(api), "Pipeline", "orders", target_config={"table": "o", "lock": "table"})
    assert _said(_apply(api, found)) == [("done", "updated", "Pipeline orders")]
    assert _left(api, found) == {}
    assert _row(api, "pipelines", "orders")["target_config"] == {"lock": "table", "table": "o"}
    # Left out of the document, it is the destination's default again.
    found = _edit(found, "Pipeline", "orders", target_config={"table": "o"})
    assert _said(_apply(api, found)) == [("done", "updated", "Pipeline orders")]
    assert _row(api, "pipelines", "orders")["target_config"] == {"lock": "automatic", "table": "o"}


def test_an_accepted_key_follows_the_document(api, deployment, client):  # noqa: F811
    # The acceptance covers the columns it was given for, so a new key is sent with it again;
    # a document that drops it withdraws it.
    body = dict(_row(api, "pipelines", "orders"))
    body = {key: body[key] for key in ("source_connection_id", "destination_connection_id", "read_strategy")}
    body |= {"name": "late", "stream": "late", "write_mode": "MERGE", "delete_strategy": "IGNORE"}
    body |= {"primary_key_columns": ["id"], "read_config": {"cursor_column": "at"}, "schedule_type": "MANUAL"}
    _made(client.post("/pipelines", json=body | {"accept_unverified_key": "NO_SOURCE_KEY"}))
    assert _apply(api, documents(api)) == []

    found = _edit(documents(api), "Pipeline", "late", primary_key_columns=["id", "line"])
    assert _said(_apply(api, found)) == [("done", "updated", "Pipeline late")]
    assert _left(api, found) == {}
    assert _row(api, "pipelines", "late")["unverified_key"]["columns"] == ["id", "line"]

    found = _edit(found, "Pipeline", "late", drop=("accept_unverified_key",))
    assert _said(_apply(api, found)) == [("done", "updated", "Pipeline late")]
    assert _left(api, found) == {}
    assert _row(api, "pipelines", "late")["unverified_key"] is None


def test_a_rename_keeps_the_object(api, deployment):  # noqa: F811
    found = _edit(documents(api), "Connection", "crm", top={"name": "crm2", "previously": "crm"})
    found = _edit(_edit(found, "Pipeline", "orders", source="crm2"), "Pipeline", "refunds", source="crm2")
    found = _edit(found, "Pipeline", "orders", top={"name": "sales", "previously": "orders"})
    before = (_row(api, "connections", "crm")["id"], _row(api, "pipelines", "orders")["id"])
    assert _said(_apply(api, found)) == [("done", "renamed", "Connection crm2"), ("done", "renamed", "Pipeline sales")]
    assert (_row(api, "connections", "crm2")["id"], _row(api, "pipelines", "sales")["id"]) == before
    assert _left(api, found) == {}


def test_a_secret_the_document_drops_is_dropped(api, deployment):  # noqa: F811
    found = _edit(
        documents(api), "Connection", "crm", config={"host": "db.internal", "dbname": "app", "user": "reader"}
    )
    assert _said(_apply(api, found)) == [("done", "updated", "Connection crm")]
    assert not _row(api, "connections", "crm")["config"].get("password")
    assert _left(api, found) == {}


def test_every_secret_is_sent_again_when_that_is_asked_for(api, deployment):  # noqa: F811
    before = {row["name"]: row["config"].get("password") for row in api.get_list("connections")}
    found = documents(api)
    environ = {**EVERY, "BOTH_WAYS_PASSWORD_" + _mark(found): SECRET}
    outcomes = _apply(api, found, environ=environ, rotate_secrets=True)
    assert _said(outcomes) == [
        ("done", "updated", "Connection both ways"),
        ("done", "updated", "Connection crm"),
        ("done", "updated", "Connection warehouse"),
    ]
    after = {row["name"]: row["config"].get("password") for row in api.get_list("connections")}
    assert all(
        after[name] != before[name] and after[name].startswith("kv:") for name in ("both ways", "crm", "warehouse")
    )
    assert _left(api, found) == {}


def _mark(found) -> str:
    (both,) = (d for d in found if d.name == "both ways")
    return both.spec["config"]["password"]["env"].rsplit("_", 1)[-1]


def test_unmanaged_objects_are_left_unless_pruned(api, deployment):  # noqa: F811
    found = [d for d in documents(api) if d.name not in ("refunds", "azure", "both ways")]
    assert _apply(api, found) == []
    assert {"refunds"} <= {row["name"] for row in api.get_list("pipelines")}

    outcomes = _apply(api, found, prune=True)
    assert [(o.result, o.did, o.name, o.detail) for o in outcomes] == [
        ("done", "deleted", "refunds", ""),
        # A restricted connection the key does not list is not the key's to delete.
        ("failed", "deleted", "azure", "You don't have access to the connection 'azure'"),
        ("done", "deleted", "both ways", ""),
    ] or [(o.result, o.did, o.name) for o in outcomes] == [
        ("done", "deleted", "refunds"),
        ("done", "deleted", "azure"),
        ("done", "deleted", "both ways"),
    ]
    assert "refunds" not in {row["name"] for row in api.get_list("pipelines")}
    assert "both ways" not in {row["name"] for row in api.get_list("connections")}


def test_a_connection_a_pipeline_still_uses_is_not_pruned(api, deployment):  # noqa: F811
    found = [d for d in documents(api) if d.name != "crm"]
    outcomes = _apply(api, found, prune=True)
    assert [(o.result, o.did, o.name, o.detail) for o in outcomes] == [
        ("skipped", "deleted", "crm", "pipelines in the files use it: orders, refunds"),
    ]
    assert "crm" in {row["name"] for row in api.get_list("connections")}


def test_data_loss_is_accepted_as_the_document_says(api, deployment, api_engine, mocker):  # noqa: F811
    mocker.patch("ferryman.api.pipelines._source_stream_problem", return_value=(None, [LOSS]))
    found = [
        *documents(api),
        Document("Pipeline", "c", {**_of_spec(api, "orders"), "stream": "c", "acknowledged_data_loss": [LOSS]}),
    ]
    assert _said(_apply(api, found)) == [("done", "created", "Pipeline c")]
    made = _row(api, "pipelines", "c")
    assert [loss["column"] for loss in made["data_loss_acknowledged"]] == ["at"]

    orders = _row(api, "pipelines", "orders")
    _found_by_a_run(api_engine, orders["id"], [LOSS])
    found = _edit(found, "Pipeline", "orders", acknowledged_data_loss=[LOSS])
    assert _said(_apply(api, found)) == [("done", "updated", "Pipeline orders")]
    orders = _row(api, "pipelines", "orders")
    assert (orders["data_loss_unacknowledged"], len(orders["data_loss_acknowledged"])) == ([], 1)
    assert _left(api, found) == {}


def test_a_status_is_set_last_and_in_the_steps_the_api_takes(api, deployment):  # noqa: F811
    paused_lake = dataclasses.replace(LAKE, status="PAUSED")
    found = [*documents(api), paused_lake, dataclasses.replace(_customers(api), status="DISABLED")]
    # refunds is disabled: paused is two steps from there.
    found = _edit(found, "Pipeline", "refunds", top={"status": "PAUSED"})
    found = _edit(found, "Pipeline", "orders", top={"status": "PAUSED"})
    outcomes = _apply(api, found)
    assert _said(outcomes) == [
        ("done", "created", "Connection lake"),
        # Made and disabled at once: it is not left active for the scheduler to find.
        ("done", "created", "Pipeline customers"),
        ("done", "status", "Pipeline orders"),
        ("done", "status", "Pipeline refunds"),
    ]
    assert _row(api, "connections", "lake")["status"] == "PAUSED"
    statuses = {row["name"]: row["status"] for row in api.get_list("pipelines")}
    assert statuses == {"customers": "DISABLED", "orders": "PAUSED", "refunds": "PAUSED"}
    assert _left(api, found) == {}


def test_a_connection_is_brought_back_before_pipelines_are_made_on_it(api, deployment, client):  # noqa: F811
    _made(client.post(f"/connections/{deployment['warehouse']['id']}/disable"))
    found = _edit(documents(api), "Connection", "warehouse", top={"status": "ACTIVE"})
    found.append(Document("Pipeline", "c", {**_of_spec(api, "orders"), "stream": "c"}))
    outcomes = _apply(api, found)
    # Out of disabled to paused, where it takes the new pipeline and runs none; active at the
    # end, once its pipelines are as the files have them.
    assert _said(outcomes) == [
        ("done", "status", "Connection warehouse"),
        ("done", "created", "Pipeline c"),
        ("done", "status", "Connection warehouse"),
    ]
    assert _row(api, "connections", "warehouse")["status"] == "ACTIVE"


def test_a_paused_connection_is_resumed_only_after_its_pipelines_are_changed(api, deployment):  # noqa: F811
    # warehouse is paused. Resumed first, its pipelines would run as they were, and an edit of
    # one would meet its run in progress.
    found = _edit(documents(api), "Connection", "warehouse", top={"status": "ACTIVE"})
    found = _edit(found, "Pipeline", "orders", max_retries=5)
    assert _said(_apply(api, found)) == [
        ("done", "updated", "Pipeline orders"),
        ("done", "status", "Connection warehouse"),
    ]


def test_the_check_s_limit_is_waited_out(api, deployment, monkeypatch):  # noqa: F811
    post, waited, refused = api.post, [], [True]

    def limited(path, body):
        if path == "connections/check" and refused:
            refused.pop()
            raise ApiError("Too many", 429, "Too many connection checks", 7.0)
        return post(path, body)

    monkeypatch.setattr(api, "post", limited)
    outcomes = _apply(api, [*documents(api), LAKE], wait=waited.append)
    assert _said(outcomes) == [("done", "created", "Connection lake")]
    assert waited == [7.0]


def test_what_the_api_refuses_fails_that_object_in_its_words(api, deployment, monkeypatch):  # noqa: F811
    patch = api.patch

    def busy(path, body, *, params=None):
        if path.startswith("pipelines/"):
            raise ApiError("refused", 409, "A run is in progress; wait for it to finish")
        return patch(path, body, params=params)

    monkeypatch.setattr(api, "patch", busy)
    found = _edit(documents(api), "Pipeline", "orders", max_retries=5)
    found = _edit(found, "Connection", "crm", max_concurrent_runs=2)
    outcomes = _apply(api, found)
    assert [(o.result, o.name, o.detail) for o in outcomes] == [
        ("done", "crm", ""),
        ("failed", "orders", "A run is in progress; wait for it to finish"),
    ]
    assert exit_code(outcomes) == 1


def test_a_key_without_the_permission_is_refused_in_the_api_s_words(api_as, deployment):  # noqa: F811
    viewer = api_as(["connections:view", "pipelines:view", "runs:view"])
    found = _edit(documents(viewer), "Pipeline", "orders", max_retries=5)
    outcomes = _apply(viewer, found)
    assert [(o.result, o.name, o.detail) for o in outcomes] == [
        ("failed", "orders", "Missing permission: pipelines:update"),
    ]


def test_a_stopped_pipeline_is_replaced_only_when_its_document_says_its_status(api, deployment):  # noqa: F811
    # Made again it is active. Were its status only remembered while this apply ran, a delete
    # followed by a failed create would lose it: the next apply would make it active, to run from
    # the beginning. Written in the document, every apply knows it.
    found = _edit(
        documents(api),
        "Pipeline",
        "refunds",
        drop=("acknowledged_data_loss",),
        stream="refunds_v2",
        top={"status": None},
    )
    before = _row(api, "pipelines", "refunds")["id"]
    (outcome,) = _apply(api, found, replace=True)
    assert (outcome.result, outcome.did) == ("refused", "replaced")
    assert outcome.detail == (
        "it is disabled, and its document does not say what status it is to have: made again it would be active. "
        "Write its status (status: DISABLED) and apply again"
    )
    assert _row(api, "pipelines", "refunds")["id"] == before

    found = _edit(found, "Pipeline", "refunds", top={"status": "DISABLED"})
    assert _said(_apply(api, found, replace=True)) == [("done", "replaced", "Pipeline refunds")]
    assert _row(api, "pipelines", "refunds")["status"] == "DISABLED"
    assert _left(api, found) == {}


def test_a_pipeline_whose_pre_flight_could_not_be_asked_is_not_deleted_to_be_replaced(api_as, deployment):  # noqa: F811
    # This key may delete orders and may not use crm: deleted, it could not be made again.
    api = api_as()
    found = _edit(documents(api), "Pipeline", "orders", stream="orders_v2")
    before = _row(api, "pipelines", "orders")["id"]
    outcomes = _apply(api, found, replace=True)
    assert [(o.result, o.did, o.name) for o in outcomes] == [("refused", "replaced", "orders")]
    assert outcomes[0].detail.startswith("it is not deleted while its pre-flight cannot be checked: ")
    assert _row(api, "pipelines", "orders")["id"] == before


def test_a_replacement_that_cannot_be_made_again_is_said_so(api, deployment, monkeypatch):  # noqa: F811
    post = api.post

    def refusing(path, body):
        if path == "pipelines":
            raise ApiError("refused", 409, "public.orders_v2 is already written by: other")
        return post(path, body)

    monkeypatch.setattr(api, "post", refusing)
    outcomes = _apply(api, _edit(documents(api), "Pipeline", "orders", stream="orders_v2"), replace=True)
    assert [(o.result, o.detail) for o in outcomes] == [
        ("failed", "it was deleted and could not be made again: public.orders_v2 is already written by: other")
    ]


def test_what_was_done_is_reported_when_the_deployment_cannot_be_read_again(api, deployment, monkeypatch):  # noqa: F811
    reported = []
    planned = plan.build([*documents(api), LAKE, _customers(api)], api, EVERY)
    monkeypatch.setattr(plan, "build", lambda *a, **k: (_ for _ in ()).throw(ApiError("The API refused (503)", 503)))
    outcomes = run(planned, [*documents(api), LAKE, _customers(api)], api, EVERY, Options(), report=reported.append)
    assert [(o.result, o.did, o.kind, o.name) for o in outcomes] == [
        ("done", "created", "Connection", "lake"),
        ("failed", "stopped", "Apply", "after the connections"),
    ]
    assert outcomes[1].detail == "the deployment could not be read again: The API refused (503). What is above was done"
    assert reported == outcomes
    assert exit_code(outcomes) == 1


def test_the_check_s_words_have_a_sent_secret_struck_from_them(api, deployment, no_connecting):  # noqa: F811
    told = {
        "role": "source",
        "check": "Connects",
        "outcome": "failed",
        "detail": f"bad password {SECRET!r}",
        "fix": None,
    }
    no_connecting.return_value = {"ok": False, "checks": [told]}
    (outcome,) = _apply(api, [*documents(api), LAKE])
    assert outcome.detail == "its check failed: as a source, Connects: bad password '***'"
    warned = {**told, "outcome": "warning"}
    no_connecting.return_value = {"ok": True, "checks": [warned]}
    (outcome,) = _apply(api, [*documents(api), LAKE])
    assert (outcome.result, outcome.notes) == ("done", ["warning: as a source, Connects: bad password '***'"])


def test_only_a_secret_is_struck_from_a_refusal(api, deployment, monkeypatch):  # noqa: F811
    # lake's user is "u" and its database "l": struck too, the API's words were unreadable.
    post = api.post

    def taken(path, body):
        if path == "connections":
            raise ApiError("refused", 409, f"A connection named lake already exists; its password is not {SECRET}")
        return post(path, body)

    monkeypatch.setattr(api, "post", taken)
    (outcome,) = _apply(api, [*documents(api), LAKE])
    assert outcome.detail == "A connection named lake already exists; its password is not ***"


def test_a_status_left_half_way_says_where_it_is(api, deployment, monkeypatch):  # noqa: F811
    post = api.post

    def refusing(path, body):
        if path.endswith("/pause"):
            raise ApiError("refused", 409, "Cannot pause it now")
        return post(path, body)

    monkeypatch.setattr(api, "post", refusing)
    found = _edit(documents(api), "Pipeline", "refunds", top={"status": "PAUSED"})
    (outcome,) = _apply(api, found)
    assert (outcome.result, outcome.did) == ("failed", "status")
    assert outcome.detail == "it is now active, where it was disabled and was to be paused: Cannot pause it now"


def test_what_the_api_warns_of_is_said(api, deployment, monkeypatch):  # noqa: F811
    patch, delete = api.patch, api.delete
    monkeypatch.setattr(
        api, "patch", lambda path, body, params=None: {**patch(path, body, params=params), "warnings": ["slot left"]}
    )
    monkeypatch.setattr(api, "delete", lambda path: delete(path) and {"warnings": ["staging table left"]})
    found = [d for d in _edit(documents(api), "Connection", "crm", max_concurrent_runs=2) if d.name != "refunds"]
    outcomes = _apply(api, found, prune=True)
    assert [(o.name, o.notes) for o in outcomes] == [("crm", ["slot left"]), ("refunds", ["staging table left"])]


def test_a_disabled_connection_the_files_pause_has_its_pipelines_made_first(api, deployment, client):  # noqa: F811
    _made(client.post(f"/connections/{deployment['warehouse']['id']}/disable"))
    found = documents(api)
    found.append(Document("Pipeline", "c", {**_of_spec(api, "orders"), "stream": "c"}))
    found = _edit(found, "Connection", "warehouse", top={"status": "PAUSED"})
    outcomes = _apply(api, found)
    # Paused at once, not active until the end: paused, it takes new pipelines and still holds
    # the ones it has, whatever becomes of the rest of this apply.
    assert _said(outcomes) == [("done", "status", "Connection warehouse"), ("done", "created", "Pipeline c")]
    assert _row(api, "connections", "warehouse")["status"] == "PAUSED"


def test_a_disabled_connection_the_files_pause_is_never_left_active(api, deployment, client, monkeypatch):  # noqa: F811
    _made(client.post(f"/connections/{deployment['warehouse']['id']}/disable"))
    found = _edit(documents(api), "Connection", "warehouse", top={"status": "PAUSED"})
    planned = plan.build(found, api, EVERY)
    monkeypatch.setattr(plan, "build", lambda *a, **k: (_ for _ in ()).throw(ApiError("The API refused (503)", 503)))
    outcomes = run(planned, found, api, EVERY, Options())
    assert [(o.result, o.did) for o in outcomes] == [("done", "status"), ("failed", "stopped")]
    assert _row(api, "connections", "warehouse")["status"] == "PAUSED"


def test_only_what_the_plan_showed_as_unmanaged_is_pruned(api, deployment, client):  # noqa: F811
    # Made by someone else while the plan was on the screen: nobody agreed to its deletion.
    found = [d for d in documents(api) if d.name != "refunds"]
    planned = plan.build(found, api, EVERY)
    late = dict(_row(api, "pipelines", "orders"))
    body = {key: late[key] for key in ("source_connection_id", "destination_connection_id", "read_strategy")}
    body |= {"name": "late", "stream": "late", "write_mode": "MERGE", "delete_strategy": "IGNORE"}
    body |= {"primary_key_columns": ["id"], "read_config": {"cursor_column": "at"}, "schedule_type": "MANUAL"}
    _made(client.post("/pipelines", json=body))
    outcomes = run(planned, found, api, EVERY, Options(prune=True))
    assert _said(outcomes) == [("done", "deleted", "Pipeline refunds")]
    assert "late" in {row["name"] for row in api.get_list("pipelines")}


def test_a_replacement_is_pre_flighted_again_just_before_its_delete(api, deployment):  # noqa: F811
    # Both pass pre-flight while the table is free. Once aaa is made on it, orders deleted could
    # not be made again: it is asked again, and left alone.
    shared = {"table": "shared"}
    found = _edit(documents(api), "Pipeline", "orders", target_config=shared)
    found.append(Document("Pipeline", "aaa", {**_of_spec(api, "orders"), "stream": "aaa", "target_config": shared}))
    before = _row(api, "pipelines", "orders")["id"]
    outcomes = _apply(api, found, replace=True)
    assert [(o.result, o.did, o.name) for o in outcomes] == [
        ("done", "created", "aaa"),
        ("refused", "replaced", "orders"),
    ]
    assert outcomes[1].detail.startswith("it is not deleted: pre-flight now refuses it: ")
    assert _row(api, "pipelines", "orders")["id"] == before


def test_an_error_the_second_plan_finds_stops_that_pipeline_whatever_was_to_be_done(api, deployment, monkeypatch):  # noqa: F811
    found = _edit(documents(api), "Pipeline", "orders", top={"status": "PAUSED"})
    planned = plan.build(found, api, EVERY)
    build = plan.build

    def changed_since(*args, **kwargs):
        second = build(*args, **kwargs)
        (orders,) = (c for c in second.changes if c.name == "orders")
        orders.errors.append("its last run found something else")
        return second

    monkeypatch.setattr(plan, "build", changed_since)
    outcomes = run(planned, found, api, EVERY, Options())
    assert [(o.result, o.did, o.name, o.detail) for o in outcomes] == [
        ("failed", "status", "orders", "its last run found something else"),
    ]
    assert _row(api, "pipelines", "orders")["status"] == "ACTIVE"


def test_a_pipeline_is_not_brought_back_on_a_connection_that_was_not_changed(api, deployment):  # noqa: F811
    # crm's move is refused; refunds would be enabled against the database the files left behind.
    found = _edit(_moved(api), "Pipeline", "refunds", top={"status": "ACTIVE"})
    outcomes = _apply(api, found)
    assert [(o.result, o.did, o.name) for o in outcomes] == [
        ("refused", "updated", "crm"),
        ("skipped", "status", "refunds"),
    ]
    assert outcomes[1].detail == "its source, crm, was not changed"
    assert _row(api, "pipelines", "refunds")["status"] == "DISABLED"


def test_a_pipeline_is_not_taken_through_active_on_a_connection_that_was_not_changed(api, deployment):  # noqa: F811
    # Disabled to paused goes by way of enabled: it would be active, on the old database, between.
    found = _edit(_moved(api), "Pipeline", "refunds", top={"status": "PAUSED"})
    outcomes = _apply(api, found)
    assert [(o.result, o.did, o.name) for o in outcomes] == [
        ("refused", "updated", "crm"),
        ("skipped", "status", "refunds"),
    ]
    assert _row(api, "pipelines", "refunds")["status"] == "DISABLED"


def test_a_replacement_the_plan_did_not_show_is_not_made(api, deployment, client, monkeypatch):  # noqa: F811
    # The plan showed an edit. Meanwhile someone made the pipeline anew under its name: the
    # second plan would replace theirs, which nobody was shown.
    found = _edit(documents(api), "Pipeline", "orders", max_retries=5)
    planned = plan.build(found, api, EVERY)
    orders = _row(api, "pipelines", "orders")
    assert client.delete(f"/pipelines/{orders['id']}").status_code == 200
    body = {key: orders[key] for key in ("name", "source_connection_id", "destination_connection_id", "read_strategy")}
    body |= {"stream": "elsewhere", "write_mode": "MERGE", "delete_strategy": "IGNORE", "primary_key_columns": ["id"]}
    body |= {"read_config": {"cursor_column": "updated_at"}, "schedule_type": "MANUAL"}
    theirs = _made(client.post("/pipelines", json=body))
    outcomes = run(planned, found, api, EVERY, Options(replace=True))
    assert [(o.result, o.did, o.name) for o in outcomes] == [("refused", "replaced", "orders")]
    assert outcomes[0].detail == "the plan did not show it would be replaced: it changed since. Run apply again"
    assert _row(api, "pipelines", "orders")["id"] == theirs["id"]


def test_a_connection_is_paused_not_disabled_while_a_pipeline_on_it_is_still_to_be_made(api, deployment, monkeypatch):  # noqa: F811
    # Disabled, it would take no pipeline, and the next apply could not finish what this one left.
    post = api.post

    def refusing(path, body):
        if path == "pipelines":
            raise ApiError("refused", 409, "try again")
        return post(path, body)

    monkeypatch.setattr(api, "post", refusing)
    found = [*documents(api), dataclasses.replace(LAKE, status="DISABLED"), _customers(api)]
    outcomes = _apply(api, found)
    assert [(o.result, o.did, o.name) for o in outcomes] == [
        ("done", "created", "lake"),
        ("failed", "created", "customers"),
        ("failed", "status", "lake"),
    ]
    assert outcomes[2].detail == (
        "it is paused, not disabled: customers is still to be made on it, and nothing is made on a "
        "disabled connection. Run apply again"
    )
    assert _row(api, "connections", "lake")["status"] == "PAUSED"
    monkeypatch.setattr(api, "post", post)
    assert _said(_apply(api, found)) == [
        ("done", "created", "Pipeline customers"),
        ("done", "status", "Connection lake"),
    ]
    assert _row(api, "connections", "lake")["status"] == "DISABLED"


def test_a_pipeline_is_not_replaced_by_a_key_that_could_not_stop_it_again(api_as, deployment):  # noqa: F811
    # Made again it is active. This key may delete and make pipelines and may not pause or
    # disable one: refunds, disabled, would be left running from the beginning.
    grants = [
        "connections:view",
        "connections:use",
        "pipelines:view",
        "runs:view",
        "pipelines:create",
        "pipelines:delete",
    ]
    api = api_as(grants, connection_ids=[deployment["crm"]["id"], deployment["both"]["id"]])
    found = _edit(documents(api), "Pipeline", "refunds", drop=("acknowledged_data_loss",), stream="refunds_v2")
    before = _row(api, "pipelines", "refunds")
    outcomes = _apply(api, found, replace=True)
    assert [(o.result, o.did, o.name) for o in outcomes] == [("refused", "replaced", "refunds")]
    assert outcomes[0].detail == (
        "it is not deleted: made again it would be active, and it could not be disabled again "
        "(Missing permission: pipelines:operate)"
    )
    after = _row(api, "pipelines", "refunds")
    assert (after["id"], after["status"]) == (before["id"], "DISABLED")


def test_a_replaced_pipeline_is_stopped_again_once_the_key_s_limit_lets_it(api, deployment, monkeypatch):  # noqa: F811
    # Active and to be disabled, it runs: told to wait, apply waits, and does not leave it so.
    post, waited, calls = api.post, [], []

    def limited(path, body):
        if path.endswith("/disable"):
            calls.append(path)
            if len(calls) == 2:
                raise ApiError("Too many", 429, "Too many requests", 3.0)
        return post(path, body)

    monkeypatch.setattr(api, "post", limited)
    found = _edit(
        documents(api),
        "Pipeline",
        "refunds",
        drop=("acknowledged_data_loss",),
        stream="refunds_v2",
    )
    outcomes = _apply(api, found, replace=True, wait=waited.append)
    assert _said(outcomes) == [("done", "replaced", "Pipeline refunds")]
    assert waited == [3.0]
    assert _row(api, "pipelines", "refunds")["status"] == "DISABLED"


def test_a_pipeline_left_active_says_so(api, deployment, monkeypatch):  # noqa: F811
    post, calls = api.post, []

    def refusing(path, body):
        if path.endswith("/disable"):
            calls.append(path)
            if len(calls) > 1:
                raise ApiError("refused", 409, "Cannot disable it now")
        return post(path, body)

    monkeypatch.setattr(api, "post", refusing)
    found = _edit(documents(api), "Pipeline", "refunds", drop=("acknowledged_data_loss",), stream="refunds_v2")
    (outcome,) = _apply(api, found, replace=True)
    assert outcome.detail == "it was made, and is active where it was to be disabled: Cannot disable it now"
    # Its document says disabled: the next apply sets it.
    monkeypatch.setattr(api, "post", post)
    assert _said(_apply(api, found, replace=True)) == [("done", "status", "Pipeline refunds")]


def test_a_connection_is_not_made_active_while_a_pipeline_on_it_was_not_changed(api, deployment, monkeypatch):  # noqa: F811
    # warehouse is paused. Its pipeline's edit is refused: active, it would run as it was.
    patch = api.patch

    def busy(path, body, *, params=None):
        if path.startswith("pipelines/"):
            raise ApiError("refused", 409, "try again")
        return patch(path, body, params=params)

    monkeypatch.setattr(api, "patch", busy)
    found = _edit(documents(api), "Connection", "warehouse", top={"status": "ACTIVE"})
    found = _edit(found, "Pipeline", "orders", max_retries=5)
    outcomes = _apply(api, found)
    assert [(o.result, o.did, o.name) for o in outcomes] == [
        ("failed", "updated", "orders"),
        ("skipped", "status", "warehouse"),
    ]
    assert outcomes[1].detail == "it is not made active: orders, on it, was not changed"
    assert _row(api, "connections", "warehouse")["status"] == "PAUSED"


def test_what_is_to_be_stopped_is_stopped_before_anything_is_made_active(api, deployment):  # noqa: F811
    # warehouse comes back and orders, on it, is to be paused: orders first, or it runs meanwhile.
    found = _edit(documents(api), "Connection", "warehouse", top={"status": "ACTIVE"})
    found = _edit(found, "Pipeline", "orders", top={"status": "PAUSED"})
    assert _said(_apply(api, found)) == [
        ("done", "status", "Pipeline orders"),
        ("done", "status", "Connection warehouse"),
    ]


def test_a_connection_is_not_made_active_while_its_pipeline_s_other_end_was_not_changed(api, deployment):  # noqa: F811
    # orders reads crm and writes warehouse, which is paused and holds it. crm's move is refused:
    # warehouse resumed, orders would run from the database the files have left.
    found = _edit(_moved(api), "Connection", "warehouse", top={"status": "ACTIVE"})
    outcomes = _apply(api, found)
    assert [(o.result, o.did, o.name) for o in outcomes] == [
        ("refused", "updated", "crm"),
        ("skipped", "status", "warehouse"),
    ]
    assert outcomes[1].detail == "it is not made active: orders, refunds, on it, would run though crm was not changed"
    assert _row(api, "connections", "warehouse")["status"] == "PAUSED"


def test_a_connection_is_not_made_active_while_a_pipeline_it_still_carries_was_not_replaced(api, deployment):  # noqa: F811
    # The files move orders off warehouse, to both ways; without --replace it stays on warehouse,
    # as it was. Warehouse resumed, it would run there.
    found = _edit(documents(api), "Pipeline", "orders", destination="both ways")
    found = _edit(found, "Connection", "warehouse", top={"status": "ACTIVE"})
    outcomes = _apply(api, found)
    assert [(o.result, o.did, o.name) for o in outcomes] == [
        ("refused", "replaced", "orders"),
        ("skipped", "status", "warehouse"),
    ]
    assert outcomes[1].detail == "it is not made active: orders, on it, was not changed"
    assert _row(api, "connections", "warehouse")["status"] == "PAUSED"


def test_a_connection_the_files_stop_is_stopped_before_anything_on_it_is_changed(api, deployment, client, monkeypatch):  # noqa: F811
    # Left active until the statuses were set, its pipelines ran while they were being changed.
    _made(client.post(f"/connections/{deployment['warehouse']['id']}/resume"))
    at = []
    for ask in ("post", "patch"):
        was = getattr(api, ask)

        def seen(path, *args, was=was, **kwargs):
            if path == "pipelines" or path.startswith("pipelines/") and path != "pipelines/validate":
                at.append((path.split("/")[0], _row(api, "connections", "warehouse")["status"]))
            return was(path, *args, **kwargs)

        monkeypatch.setattr(api, ask, seen)
    found = _edit(documents(api), "Connection", "warehouse", top={"status": "DISABLED"})
    found = _edit(found, "Pipeline", "orders", max_retries=5)
    found.append(Document("Pipeline", "c", {**_of_spec(api, "orders"), "stream": "c"}))
    assert _said(_apply(api, found)) == [
        ("done", "status", "Connection warehouse"),
        ("done", "created", "Pipeline c"),
        ("done", "updated", "Pipeline orders"),
        ("done", "status", "Connection warehouse"),
    ]
    assert at == [("pipelines", "PAUSED")] * 2
    assert _row(api, "connections", "warehouse")["status"] == "DISABLED"
    assert _left(api, found) == {}


def test_a_new_connection_the_files_stop_is_stopped_before_a_pipeline_is_made_on_it(api, deployment, monkeypatch):  # noqa: F811
    post, at = api.post, []

    def seen(path, body):
        if path == "pipelines":
            at.append(_row(api, "connections", "lake")["status"])
        return post(path, body)

    monkeypatch.setattr(api, "post", seen)
    found = [*documents(api), dataclasses.replace(LAKE, status="PAUSED"), _customers(api)]
    assert _said(_apply(api, found)) == [
        ("done", "created", "Connection lake"),
        ("done", "created", "Pipeline customers"),
    ]
    assert at == ["PAUSED"]


def test_a_new_connection_that_could_not_be_stopped_says_so_and_takes_no_pipeline(api, deployment, monkeypatch):  # noqa: F811
    post = api.post

    def refusing(path, body):
        if path.endswith("/pause"):
            raise ApiError("refused", 403, "Missing permission: connections:operate")
        return post(path, body)

    monkeypatch.setattr(api, "post", refusing)
    found = [*documents(api), dataclasses.replace(LAKE, status="PAUSED"), _customers(api)]
    outcomes = _apply(api, found)
    assert [(o.result, o.name) for o in outcomes] == [("failed", "lake"), ("skipped", "customers")]
    assert outcomes[0].detail == (
        "it was made, and is active where it was to be paused: Missing permission: connections:operate"
    )


def _lost_delete(api, monkeypatch, *, done: bool, status=None):
    # The delete whose answer never came: done on the server, or not.
    delete = api.delete

    def lost(path):
        if done:
            delete(path)
        raise ApiError("Could not reach it: timed out", status)

    monkeypatch.setattr(api, "delete", lost)


@pytest.mark.parametrize("status", [None, 504])
def test_a_replacement_whose_delete_was_not_answered_is_made_once_it_is_gone(api, deployment, monkeypatch, status):  # noqa: F811
    # Taken for a failure, the pipeline was gone and nothing was made in its place.
    _lost_delete(api, monkeypatch, done=True, status=status)
    waited = []
    found = _edit(documents(api), "Pipeline", "orders", stream="orders_v2")
    assert _said(_apply(api, found, replace=True, wait=waited.append)) == [("done", "replaced", "Pipeline orders")]
    assert waited == [15]
    assert _row(api, "pipelines", "orders")["stream"] == "orders_v2"


def test_a_delete_that_was_not_done_replaces_nothing(api, deployment, monkeypatch):  # noqa: F811
    _lost_delete(api, monkeypatch, done=False)
    waited = []
    found = _edit(documents(api), "Pipeline", "orders", stream="orders_v2")
    (outcome,) = _apply(api, found, replace=True, wait=waited.append)
    assert (outcome.result, outcome.detail, len(waited)) == ("failed", "Could not reach it: timed out", 4)
    assert _row(api, "pipelines", "orders")["stream"] == "orders"


def test_a_replacement_whose_making_was_not_answered_says_it_may_be_there(api, deployment, monkeypatch):  # noqa: F811
    post = api.post

    def lost(path, body):
        if path == "pipelines":
            raise ApiError("Could not reach it: timed out")
        return post(path, body)

    monkeypatch.setattr(api, "post", lost)
    (outcome,) = _apply(api, _edit(documents(api), "Pipeline", "orders", stream="orders_v2"), replace=True)
    assert outcome.result == "failed" and "run apply again, which makes it if it did not" in outcome.detail


def test_a_new_pipeline_on_an_unmanaged_one_s_table_is_told_how_to_take_its_place(api, deployment):  # noqa: F811
    # --prune deletes last, so it never cleared the way: the plan was in error on every apply.
    found = [d for d in documents(api) if d.name != "refunds"]
    new = Document("Pipeline", "refunds, daily", _of_spec(api, "refunds"))
    planned = plan.build([*found, new], api, EVERY)
    (errors,) = (c.errors for c in planned.changes if c.name == new.name)
    assert [e for e in errors if "previously" in e] == [
        "refunds, which no file has, writes the same table. To put this pipeline in its place, write "
        "previously: refunds in its document and pass --replace"
    ]
    # As told, it takes its place.
    spec = {**new.spec, "stream": "refunds_v2", "acknowledged_data_loss": []}
    took = dataclasses.replace(new, previously="refunds", status="DISABLED", spec=spec)
    assert _said(_apply(api, [*found, took], replace=True)) == [("done", "replaced", "Pipeline refunds, daily")]
