import dataclasses
import json
import uuid

import pytest
import sqlalchemy as sa
from sqlalchemy.orm import Session

from ferryman.cli.export import PIPELINE_SETTINGS, documents
from ferryman.cli.files import Document
from ferryman.cli.plan import as_json, build, render
from ferryman.db.models.pipeline import Pipeline
from tests.cli.test_export import LOSS, PG, _connection, _made, _named, _pipeline, _store, deployment  # noqa: F401

SECRET = "hunter3-from-the-environment"
EVERY = {"CRM__PASSWORD": SECRET, "WAREHOUSE__PASSWORD": SECRET}


@pytest.fixture(autouse=True)
def no_connecting(mocker):
    # Pre-flight connects to the source and the destination; these databases are not there.
    preflight = mocker.patch("ferryman.api.pipelines._source_stream_problem", return_value=(None, []))
    mocker.patch("ferryman.api.pipelines._destination_problem", return_value=None)
    return preflight


@pytest.fixture
def api(api_as, deployment):  # noqa: F811
    # A key lists the restricted connections it may use when it is made: after they exist.
    return api_as(connection_ids=[deployment["crm"]["id"], deployment["both"]["id"]])


def _edit(found: list[Document], kind: str, name: str, drop=(), top=None, **spec) -> list[Document]:
    out = []
    for document in found:
        if (document.kind, document.name) == (kind, name):
            kept = {k: v for k, v in document.spec.items() if k not in drop}
            document = dataclasses.replace(document, spec={**kept, **spec}, **(top or {}))
        out.append(document)
    return out


def _of(plan, name, kind=None):
    (change,) = (c for c in plan.changes if c.name == name and kind in (None, c.kind))
    return change


def _actions(plan) -> dict[str, str]:
    return {f"{c.kind} {c.name}": c.action for c in plan.changes if c.action != "unchanged"}


def _differences(change) -> dict:
    return {d.setting: (d.old, d.new) for d in change.differences}


def test_what_was_exported_plans_to_nothing(api, deployment, no_connecting):  # noqa: F811
    plan = build(documents(api), api, {})
    assert {c.action for c in plan.changes} == {"unchanged"}
    assert len(plan.changes) == 6
    assert plan.exit_code(strict=True) == 0
    assert all(not (c.differences or c.errors or c.unchecked or c.checks) for c in plan.changes)
    no_connecting.assert_not_called()


def test_a_default_written_out_by_hand_is_no_change(api, deployment):  # noqa: F811
    found = _edit(
        documents(api),
        "Pipeline",
        "orders",
        max_retries=3,
        retry_delay_seconds=60,
        type_change="STOP",
        lineage_columns=[],
        description=None,
        target_config=None,
    )
    found = _edit(found, "Connection", "warehouse", access_teams=None, max_concurrent_runs=None)
    assert _actions(build(found, api, {})) == {}


def test_a_plan_changes_nothing(api, deployment, monkeypatch):  # noqa: F811
    before = documents(api)
    found = _edit(before, "Connection", "crm", config={**PG, "host": "new", "password": {"env": "CRM__PASSWORD"}})
    found = _edit(found, "Pipeline", "orders", max_retries=5)
    found.append(Document("Pipeline", "new", {**before[-2].spec, "stream": "new", "source": "both ways"}))
    sent = []
    ask = api._ask

    def recording(method, path, body=None, params=None):
        sent.append((method, path.split("/")[0], path.rsplit("/", 1)[-1], params))
        return ask(method, path, body, params)

    monkeypatch.setattr(api, "_ask", recording)
    plan = build(found, api, EVERY)
    assert plan.exit_code(strict=True) == 2, render(plan, verbose=True)
    written = [s for s in sent if s[0] != "GET"]
    assert sorted({(m, first, params is not None) for m, first, _, params in written}) == [
        ("PATCH", "connections", True),
        ("POST", "pipelines", False),
    ]
    assert all(last == "validate" for m, _, last, _ in written if m == "POST")
    assert all(params == {"dry_run": "true"} for m, _, _, params in written if m == "PATCH")
    monkeypatch.setattr(api, "_ask", ask)
    assert documents(api) == before


def test_a_new_connection_is_created_and_its_secrets_are_named(api, deployment):  # noqa: F811
    lake = Document(
        "Connection",
        "lake",
        {
            "roles": ["source"],
            "connector": "postgres",
            "config": {"host": "lake", "dbname": "l", "user": "u", "password": {"env": "LAKE__PASSWORD"}},
            "access_teams": ["Analysts"],
        },
    )
    change = _of(build([*documents(api), lake], api, {"LAKE__PASSWORD": SECRET}), "lake")
    assert (change.action, change.errors, change.unchecked) == ("create", [], [])
    assert change.secrets == [{"setting": "password", "variable": "LAKE__PASSWORD", "set": True}]
    unset = _of(build([*documents(api), lake], api, {}), "lake")
    assert unset.secrets == [{"setting": "password", "variable": "LAKE__PASSWORD", "set": False}]
    assert unset.errors == []


def test_a_new_connection_naming_a_team_that_is_not_there_is_an_error(api, deployment):  # noqa: F811
    lake = Document(
        "Connection",
        "lake",
        {"roles": ["source"], "connector": "postgres", "config": {**PG, "password": ""}, "access_teams": ["Gone"]},
    )
    plan = build([*documents(api), lake], api, {})
    assert _of(plan, "lake").errors == ["there is no team named Gone"]
    assert plan.exit_code(strict=False) == 1


def test_a_changed_setting_is_an_update_listing_old_and_new(api, deployment):  # noqa: F811
    found = _edit(documents(api), "Pipeline", "orders", max_retries=5, description="Orders")
    found = _edit(found, "Pipeline", "orders", read_config={"cursor_column": "modified_at"})
    found = _edit(found, "Pipeline", "orders", schedule_config={"interval_seconds": 60})
    change = _of(build(found, api, {}), "orders")
    assert change.action == "update"
    assert _differences(change) == {
        "description": (None, "Orders"),
        "max_retries": (3, 5),
        "read_config.cursor_column": ("updated_at", "modified_at"),
        "schedule_config.interval_seconds": (900, 60),
    }
    assert change.errors == [] and change.unchecked == []


def test_an_update_is_pre_flighted_as_the_pipeline_it_is(api, deployment, monkeypatch):  # noqa: F811
    bodies = []
    post = api.post
    monkeypatch.setattr(api, "post", lambda path, body: bodies.append((path, body)) or post(path, body))
    build(_edit(documents(api), "Pipeline", "orders", max_retries=5, type_change="REBUILD"), api, {})
    ((path, body),) = bodies
    assert path == "pipelines/validate"
    assert body["pipeline_id"] == _by_name(api, "pipelines")["orders"]["id"]
    assert (body["max_retries"], body["stream"], body["schedule_type"]) == (5, "orders", "FIXED_INTERVAL")
    assert not {"name", "description", "acknowledged_data_loss"} & set(body)


def _by_name(api, what) -> dict:
    return {row["name"]: row for row in api.get_list(what)}


def test_what_pre_flight_refuses_is_an_error(api, deployment):  # noqa: F811
    found = _edit(documents(api), "Pipeline", "orders", write_mode="REPLACE")
    change = _of(build(found, api, {}), "orders")
    assert change.action == "update"
    assert change.errors == ["pre-flight: write_mode REPLACE requires read_strategy FULL_LOAD, got INCREMENTAL"]


@pytest.mark.parametrize(
    "over",
    [
        {"stream": "orders_v2"},
        {"target_config": {"table": "orders_copy"}},
        {"read_config": {"cursor_column": "updated_at", "namespace": "sales"}},
        {"source": "both ways"},
        {"destination": "both ways"},
    ],
)
def test_what_the_api_cannot_edit_is_a_replace(api, deployment, over):  # noqa: F811
    change = _of(build(_edit(documents(api), "Pipeline", "orders", **over), api, {}), "orders")
    assert change.action == "replace"
    assert change.differences


def test_only_a_status_is_a_status(api, deployment):  # noqa: F811
    found = _edit(documents(api), "Pipeline", "orders", top={"status": "PAUSED"})
    found = _edit(found, "Connection", "warehouse", top={"status": "ACTIVE"})
    plan = build(found, api, {})
    assert _actions(plan) == {"Pipeline orders": "status", "Connection warehouse": "status"}
    assert _differences(_of(plan, "orders")) == {"status": ("ACTIVE", "PAUSED")}
    assert _differences(_of(plan, "warehouse")) == {"status": ("PAUSED", "ACTIVE")}


def test_a_status_left_out_is_not_managed(api, deployment):  # noqa: F811
    found = _edit(documents(api), "Pipeline", "refunds", top={"status": None})
    assert _actions(build(found, api, {})) == {}


def test_only_a_name_is_a_rename(api, deployment):  # noqa: F811
    found = _edit(documents(api), "Pipeline", "orders", top={"name": "sales", "previously": "orders"})
    plan = build(found, api, {})
    assert _actions(plan) == {"Pipeline sales": "rename"}
    assert _of(plan, "sales").previously == "orders"
    assert _differences(_of(plan, "sales")) == {"name": ("orders", "sales")}


def test_a_rename_already_made_is_no_change(api, deployment):  # noqa: F811
    found = _edit(documents(api), "Pipeline", "orders", top={"previously": "sales"})
    assert _actions(build(found, api, {})) == {}


def test_a_rename_onto_a_name_the_deployment_has_is_an_error(api, deployment):  # noqa: F811
    found = [d for d in documents(api) if d.name != "refunds"]
    found = _edit(found, "Pipeline", "orders", top={"name": "refunds", "previously": "orders"})
    change = _of(build(found, api, {}), "refunds")
    assert change.errors == ["previously: orders and refunds are both pipelines in the deployment; a rename needs one"]


def test_a_renamed_connection_s_pipelines_are_not_replaced(api, deployment):  # noqa: F811
    found = _edit(documents(api), "Connection", "crm", top={"name": "crm2", "previously": "crm"})
    found = _edit(_edit(found, "Pipeline", "orders", source="crm2"), "Pipeline", "refunds", source="crm2")
    plan = build(found, api, {})
    assert _actions(plan) == {"Connection crm2": "rename"}
    assert _of(plan, "crm2").errors == []


def test_a_connection_s_connector_cannot_change(api, deployment):  # noqa: F811
    found = _edit(documents(api), "Connection", "crm", connector="azuresql")
    change = _of(build(found, api, {}), "crm")
    assert change.errors == ["a connection's connector cannot be changed (postgres to azuresql); make a new connection"]


def _moved(api):
    return _edit(
        documents(api),
        "Connection",
        "crm",
        config={"host": "new-host", "dbname": "app", "user": "reader", "password": {"env": "CRM__PASSWORD"}},
    )


def test_a_connection_update_sends_its_secret_again_and_says_what_it_restarts(api, deployment):  # noqa: F811
    change = _of(build(_moved(api), api, EVERY), "crm")
    assert change.action == "update"
    assert _differences(change) == {"config.host": ("db.internal", "new-host")}
    assert change.secrets == [{"setting": "password", "variable": "CRM__PASSWORD", "set": True}]
    assert change.checks == [
        "restarts orders from the beginning",
        "restarts refunds from the beginning",
    ]
    assert change.errors == [] and change.unchecked == []


def test_a_variable_that_is_not_set_leaves_the_restarts_unchecked(api, deployment):  # noqa: F811
    plan = build(_moved(api), api, {})
    change = _of(plan, "crm")
    assert change.secrets == [{"setting": "password", "variable": "CRM__PASSWORD", "set": False}]
    assert change.unchecked == ["what it would restart: CRM__PASSWORD is not set"]
    assert change.errors == []
    assert (plan.exit_code(strict=False), plan.exit_code(strict=True)) == (2, 1)


def test_a_change_that_is_not_a_setting_keeps_the_secret(api, deployment):  # noqa: F811
    change = _of(build(_edit(documents(api), "Connection", "crm", max_concurrent_runs=9), api, {}), "crm")
    assert (change.action, change.secrets, change.unchecked, change.errors) == ("update", [], [], [])
    assert _differences(change) == {"max_concurrent_runs": (4, 9)}


def test_a_secret_added_or_taken_away_is_said_without_a_value(api, deployment):  # noqa: F811
    config = {"host": "db.internal", "dbname": "app", "user": "reader"}
    change = _of(build(_edit(documents(api), "Connection", "crm", config=config), api, {}), "crm")
    assert _differences(change) == {"config.password": ("(a secret)", None)}


def test_roles_and_teams_are_compared_as_sets(api, deployment):  # noqa: F811
    found = _edit(documents(api), "Connection", "crm", access_teams=["Member", "Analysts"])
    found = _edit(found, "Connection", "both ways", roles=["destination", "source"])
    assert _actions(build(found, api, {})) == {}
    change = _of(build(_edit(documents(api), "Connection", "crm", access_teams=["Member"]), api, {}), "crm")
    assert _differences(change) == {"access_teams": (["Analysts", "Member"], ["Member"])}


def test_no_secret_is_in_a_plan(api, deployment):  # noqa: F811
    found = _moved(api)
    found.append(
        Document(
            "Connection",
            "lake",
            {
                "roles": ["source"],
                "connector": "postgres",
                "config": {**PG, "password": {"env": "WAREHOUSE__PASSWORD"}},
            },
        )
    )
    plan = build(found, api, EVERY)
    said = render(plan, verbose=True) + json.dumps(as_json(plan))
    assert SECRET not in said and PG["password"] not in said and "kv:" not in said
    assert "CRM__PASSWORD" in said


def test_a_new_pipeline_is_pre_flighted_and_created(api, deployment):  # noqa: F811
    new = Document("Pipeline", "customers", {**_of_spec(api, "orders"), "stream": "customers"})
    change = _of(build([*documents(api), new], api, {}), "customers")
    assert (change.action, change.errors, change.unchecked) == ("create", [], [])


def _of_spec(api, name) -> dict:
    (spec,) = (d.spec for d in documents(api) if d.name == name)
    return spec


def test_a_new_pipeline_on_a_new_connection_cannot_be_pre_flighted_yet(api, deployment):  # noqa: F811
    lake = Document(
        "Connection", "lake", {"roles": ["source"], "connector": "postgres", "config": {**PG, "password": ""}}
    )
    new = Document("Pipeline", "customers", {**_of_spec(api, "orders"), "stream": "customers", "source": "lake"})
    change = _of(build([*documents(api), lake, new], api, {}), "customers")
    assert (change.action, change.errors) == ("create", [])
    assert change.unchecked == ["pre-flight: its source, lake, does not exist yet"]


def test_a_pipeline_naming_a_connection_nothing_has_is_an_error(api, deployment):  # noqa: F811
    new = Document("Pipeline", "customers", {**_of_spec(api, "orders"), "stream": "customers", "source": "nowhere"})
    change = _of(build([*documents(api), new], api, {}), "customers")
    assert change.errors == ["its source, nowhere, is a connection neither the files nor the deployment has"]


def test_data_loss_on_a_new_pipeline_must_be_accepted_in_its_document(api, deployment, no_connecting):  # noqa: F811
    no_connecting.return_value = (None, [LOSS])
    spec = {**_of_spec(api, "orders"), "stream": "customers"}
    refused = _of(build([*documents(api), Document("Pipeline", "customers", spec)], api, {}), "customers")
    assert refused.errors == [
        "the destination would hold less than the source has; to accept that, write in its document: "
        f"acknowledged_data_loss: {json.dumps([LOSS])}"
    ]
    spec["acknowledged_data_loss"] = [LOSS]
    accepted = _of(build([*documents(api), Document("Pipeline", "customers", spec)], api, {}), "customers")
    assert accepted.errors == []
    assert accepted.checks == ["accepts data loss: at (FRACTION_CUT)"]


def test_a_loss_accepted_that_a_new_pipeline_would_not_have_is_an_error(api, deployment):  # noqa: F811
    spec = {**_of_spec(api, "orders"), "stream": "customers", "acknowledged_data_loss": [LOSS]}
    change = _of(build([*documents(api), Document("Pipeline", "customers", spec)], api, {}), "customers")
    assert change.errors == [
        "its acknowledged_data_loss names losses pre-flight does not find; it must be: acknowledged_data_loss: []"
    ]


def test_an_update_keeps_losses_accepted_before(api, deployment):  # noqa: F811
    # refunds was made with LOSS accepted; pre-flight no longer finds it. An exported file must still plan.
    change = _of(build(_edit(documents(api), "Pipeline", "refunds", max_retries=7), api, {}), "refunds")
    assert (change.action, change.errors) == ("update", [])


def _found_by_a_run(api_engine, pipeline_id, losses):
    with Session(api_engine) as session:
        session.execute(
            sa.update(Pipeline).where(Pipeline.id == uuid.UUID(pipeline_id)).values(data_loss_unacknowledged=losses)
        )
        session.commit()


def test_what_a_run_found_is_said_and_accepted_by_writing_it(api, deployment, api_engine):  # noqa: F811
    orders = _by_name(api, "pipelines")["orders"]
    _found_by_a_run(api_engine, orders["id"], [LOSS])
    said = _of(build(documents(api), api, {}), "orders")
    assert said.action == "unchanged"
    assert said.checks == [
        "its last run found data loss nobody has accepted; to accept it, write in its document: "
        f"acknowledged_data_loss: {json.dumps([LOSS])}"
    ]
    accepted = _of(build(_edit(documents(api), "Pipeline", "orders", acknowledged_data_loss=[LOSS]), api, {}), "orders")
    assert (accepted.action, accepted.errors) == ("update", [])
    assert _differences(accepted) == {
        "acknowledged_data_loss": (None, "accepts what its last run found: at (FRACTION_CUT)")
    }


def test_only_what_a_run_found_can_be_accepted_for_an_existing_pipeline(api, deployment):  # noqa: F811
    change = _of(build(_edit(documents(api), "Pipeline", "orders", acknowledged_data_loss=[LOSS]), api, {}), "orders")
    assert change.errors == [
        "acknowledged_data_loss: for a pipeline that exists, only what its last run found can be accepted, "
        "and it found nothing more"
    ]


def test_an_object_no_file_has_is_unmanaged(api, deployment):  # noqa: F811
    found = [d for d in documents(api) if d.name not in ("refunds", "azure")]
    plan = build(found, api, {})
    assert _actions(plan) == {"Connection azure": "unmanaged", "Pipeline refunds": "unmanaged"}
    assert plan.exit_code(strict=True) == 0


def test_a_target_left_to_its_defaults_is_unchanged(api_as, client):
    api = api_as()
    crm = _connection(client, "crm")
    snow = _made(
        client.post(
            "/connections",
            json={
                "name": "snow",
                "roles": ["destination"],
                "connector": "snowflake",
                "config": {"account": "org-acct", "database": "DW", "warehouse": "WH", "user": "U", "private_key": "k"},
            },
        )
    )
    made = _pipeline(client, "orders", crm, snow)
    assert made["target_config"], "the destination fills in its defaults"
    found = _edit(documents(api), "Pipeline", "orders", drop=("target_config",))
    assert _actions(build(found, api, {})) == {}


def _sql_server(client) -> dict:
    config = {"server": "s.database.windows.net", "database": "d", "user": "u", "password": "p"}
    body = {"name": "sql", "roles": ["destination"], "connector": "azuresql", "config": config}
    return _made(client.post("/connections", json=body))


def test_a_target_setting_an_edit_may_change_is_an_update(api_as, client):
    # SQL Server's lock is x-editable: the API takes it in an edit, so it is no other pipeline.
    api = api_as()
    _pipeline(client, "orders", _connection(client, "crm"), _sql_server(client), target_config={"table": "o"})
    found = _edit(documents(api), "Pipeline", "orders", target_config={"table": "o", "lock": "table"})
    change = _of(build(found, api, {}), "orders")
    assert (change.action, change.errors) == ("update", [])
    assert _differences(change) == {"target_config.lock": ("automatic", "table")}


def test_a_target_setting_an_edit_may_change_does_not_carry_a_fixed_one(api_as, client):
    api = api_as()
    _pipeline(client, "orders", _connection(client, "crm"), _sql_server(client), target_config={"table": "o"})
    found = _edit(documents(api), "Pipeline", "orders", target_config={"table": "other", "lock": "table"})
    change = _of(build(found, api, {}), "orders")
    assert change.action == "replace"
    assert set(_differences(change)) == {"target_config"}


def test_a_view_only_key_gets_the_diff(api_as, deployment):  # noqa: F811
    api = api_as(["connections:view", "pipelines:view", "runs:view"], connection_ids=[deployment["crm"]["id"]])
    found = _edit(_moved(api), "Pipeline", "refunds", type_change="STOP")
    plan = build(found, api, EVERY)
    assert _actions(plan) == {"Connection crm": "update", "Pipeline refunds": "update"}
    assert _of(plan, "crm").unchecked == [
        "what it would restart: the key may not ask (Missing permission: connections:update)"
    ]
    assert _of(plan, "refunds").unchecked == ["pre-flight: its source, crm, is changed by these files"]
    alone = build(_edit(documents(api), "Pipeline", "refunds", type_change="STOP"), api, EVERY)
    assert _of(alone, "refunds").unchecked == [
        "pre-flight: the key may not ask (Missing permission: connections:use, pipelines:create)"
    ]
    assert (plan.exit_code(strict=False), plan.exit_code(strict=True)) == (2, 1)


def test_a_plan_is_one_line_an_object_with_what_differs_under_it(api, deployment):  # noqa: F811
    found = [d for d in _edit(_moved(api), "Pipeline", "orders", max_retries=5) if d.name != "azure"]
    found = _edit(found, "Pipeline", "refunds", top={"status": "ACTIVE"})
    plan = build(found, api, {})
    assert render(plan, verbose=False).splitlines() == [
        "update     Connection crm",
        '    config.host: "db.internal" -> "new-host"',
        "    secret password: sent from CRM__PASSWORD (not set)",
        "    not checked: what it would restart: CRM__PASSWORD is not set",
        "update     Pipeline orders",
        "    max_retries: 3 -> 5",
        "status     Pipeline refunds",
        '    status: "DISABLED" -> "ACTIVE"',
        "unmanaged  Connection azure",
        "Plan: 0 to create, 2 to update, 0 to replace, 0 to rename, 1 to change status; 2 unchanged, 1 unmanaged.",
        "0 in error, 1 not checked.",
    ]
    assert "unchanged  Connection warehouse" in render(plan, verbose=True).splitlines()


def test_a_plan_as_json_is_every_change_and_the_counts(api, deployment):  # noqa: F811
    out = as_json(build(_edit(documents(api), "Pipeline", "orders", max_retries=5), api, {}))
    assert out["summary"] == {
        "create": 0,
        "update": 1,
        "replace": 0,
        "rename": 0,
        "status": 0,
        "unchanged": 5,
        "unmanaged": 0,
        "errors": 0,
        "unchecked": 0,
    }
    (orders,) = (c for c in out["changes"] if c["name"] == "orders")
    assert orders == {
        "kind": "Pipeline",
        "name": "orders",
        "action": "update",
        "previously": None,
        "differences": [{"setting": "max_retries", "old": 3, "new": 5}],
        "secrets": [],
        "checks": [],
        "unchecked": [],
        "errors": [],
        "restarts": [],
        "accepts": [],
    }
    json.dumps(out)


def _options(**options) -> dict:
    return {
        **{setting: None for setting in ("source", "destination", *PIPELINE_SETTINGS)},
        "read_config": {"options": options},
        "schedule_config": {},
    }


@pytest.mark.parametrize(
    "new, editable, differing, replace",
    [
        # As pipelines._kept_namespace takes an edit's options.
        ({"file_format": "csv", "file_discovery": "change_feed"}, {"file_discovery"}, ["file_discovery"], False),
        ({"file_format": "parquet", "file_discovery": "listing"}, {"file_discovery"}, ["file_format"], True),
        ({"file_discovery": "change_feed"}, {"file_discovery"}, ["file_discovery"], False),
        ({}, {"file_discovery"}, [], False),
        ({"file_format": "csv"}, {"file_discovery"}, [], False),
        ({"file_discovery": "listing"}, set(), ["file_format"], True),
        # With nothing an edit may change, options written at all must be the stored ones.
        ({}, set(), ["file_format", "file_discovery"], True),
    ],
)
def test_read_options_are_compared_as_an_edit_takes_them(new, editable, differing, replace):
    from ferryman.cli.plan import _pipeline_differences

    old = _options(file_format="csv", file_discovery="listing")
    found, replaced = _pipeline_differences(_options(**new), old, editable, set())
    assert ([d.setting.rsplit(".", 1)[-1] for d in found], replaced) == (differing, replace)


def test_empty_options_written_where_none_are_stored_are_not_the_same_as_none():
    # The API refuses the edit (options written are not the stored ones, which are none), so it
    # must not plan as unchanged and never be asked.
    from ferryman.cli.plan import _pipeline_differences

    old = {**_options(), "read_config": {}}
    found, replaced = _pipeline_differences(_options(), old, set(), set())
    assert ([(d.setting, d.old, d.new) for d in found], replaced) == ([("read_config.options", None, {})], True)
    assert _pipeline_differences(_options(), old, {"file_discovery"}, set()) == ([], False)


def test_an_edit_s_pre_flight_is_of_the_read_settings_the_api_would_keep(api, deployment, monkeypatch):  # noqa: F811
    # refunds reads namespace billing; a document that leaves it out keeps it, and the pipeline
    # pre-flighted must be the one that will run, not one reading the default schema.
    bodies = []
    post = api.post
    monkeypatch.setattr(api, "post", lambda path, body: bodies.append(body) or post(path, body))
    found = _edit(documents(api), "Pipeline", "refunds", read_config={"cursor_column": "modified_at"})
    change = _of(build(found, api, {}), "refunds")
    assert _differences(change) == {"read_config.cursor_column": ("updated_at", "modified_at")}
    (body,) = bodies
    assert body["read_config"] == {"cursor_column": "modified_at", "namespace": "billing"}


def test_an_edit_that_changes_no_behavior_has_its_settings_checked_without_a_connect(api, deployment, no_connecting):  # noqa: F811
    found = _edit(documents(api), "Pipeline", "orders", schedule_config={"interval_seconds": 0})
    change = _of(build(found, api, {}), "orders")
    assert change.action == "update"
    assert len(change.errors) == 1 and change.errors[0].startswith(
        "pre-flight: Invalid schedule_config for FIXED_INTERVAL"
    )
    no_connecting.assert_not_called()


def test_what_the_api_says_of_a_refused_check_never_holds_a_secret_that_was_sent(api, deployment, monkeypatch):  # noqa: F811
    from ferryman.cli.client import ApiError

    def refusing(path, body, *, params=None):
        raise ApiError("refused", 400, f"postgres config invalid: '{body['config']['password']}' is too short")

    monkeypatch.setattr(api, "patch", refusing)
    change = _of(build(_moved(api), api, EVERY), "crm")
    assert change.errors == ["what it would restart: postgres config invalid: '***' is too short"]


def test_a_connection_keeps_a_cloud_credential_the_key_may_not_give(api_as, deployment):  # noqa: F811
    # Only giving a credential, or changing where its token goes, needs the right to it: a new
    # limit on the connection that already has it is the API's to allow, not the plan's to refuse.
    api = api_as(connection_ids=[deployment["crm"]["id"]])
    found = _edit(documents(api), "Connection", "azure", max_concurrent_runs=2)
    change = _of(build(found, api, {}), "azure")
    assert (change.action, change.errors) == ("update", [])


def test_the_body_a_dropped_secret_is_checked_with_drops_it_when_saved(api, deployment, monkeypatch):  # noqa: F811
    # Left out of an edit, the API keeps a stored secret: plan would then show its removal for ever.
    config = {"host": "db.internal", "dbname": "app", "user": "reader"}
    found = _edit(documents(api), "Connection", "crm", config=config)
    sent = []
    patch = api.patch
    monkeypatch.setattr(
        api, "patch", lambda path, body, params=None: sent.append((path, body)) or patch(path, body, params=params)
    )
    assert _of(build(found, api, {}), "crm").errors == []
    ((path, body),) = sent
    api.patch(path, body)
    assert _actions(build(found, api, {})) == {}


def test_an_edit_that_changes_no_behavior_is_not_pre_flighted(api_as, deployment, no_connecting, client):  # noqa: F811
    # A schedule, a retry or a timeout is saved without a look at either database, and by a key
    # that may not create pipelines; and on a disabled connection, where nothing can be created.
    _made(client.post(f"/connections/{deployment['warehouse']['id']}/disable"))
    api = api_as(["connections:view", "pipelines:view", "runs:view"])
    found = _edit(documents(api), "Pipeline", "orders", max_retries=5, retry_delay_seconds=30, run_timeout_seconds=600)
    found = _edit(found, "Pipeline", "orders", schedule_config={"interval_seconds": 60}, description="Orders")
    change = _of(build(found, api, {}), "orders")
    assert (change.action, change.errors) == ("update", [])
    # Its settings are still asked of the API, which a disabled connection answers for nothing.
    assert change.unchecked == ["pre-flight: its destination, warehouse, is disabled"]
    no_connecting.assert_not_called()


def test_a_behavior_edit_on_a_disabled_connection_is_not_pre_flighted_as_a_create(api, deployment, client):  # noqa: F811
    _made(client.post(f"/connections/{deployment['warehouse']['id']}/disable"))
    change = _of(build(_edit(documents(api), "Pipeline", "orders", type_change="REBUILD"), api, {}), "orders")
    assert (change.action, change.errors) == ("update", [])
    assert change.unchecked == ["pre-flight: its destination, warehouse, is disabled"]


def test_a_loss_pre_flight_finds_for_an_edit_is_said_and_stops_nothing(api, deployment, no_connecting):  # noqa: F811
    # The edit is saved whatever pre-flight finds, and only what a run found can be accepted:
    # an error here could be answered by nothing the document can say.
    no_connecting.return_value = (None, [LOSS])
    change = _of(build(_edit(documents(api), "Pipeline", "orders", type_change="REBUILD"), api, {}), "orders")
    assert change.errors == []
    assert change.checks == [
        "pre-flight finds data loss nobody has accepted: at (FRACTION_CUT). Its next run stops on it, to be accepted then"
    ]


def test_a_change_of_roles_keeps_the_secret(api, deployment):  # noqa: F811
    # Roles are not settings to the API: it takes the stored secret back.
    found = _edit(documents(api), "Connection", "crm", roles=["source", "destination"])
    change = _of(build(found, api, {}), "crm")
    assert (change.action, change.secrets, change.unchecked, change.errors) == ("update", [], [], [])


def test_a_secret_is_struck_from_a_refusal_however_it_is_quoted(api, deployment, monkeypatch):  # noqa: F811
    from ferryman.cli.client import ApiError

    key = "-----BEGIN KEY-----\nabc\\def'ghi\n-----END KEY-----"

    def refusing(path, body, *, params=None):
        sent = body["config"]["password"]
        raise ApiError("refused", 400, f"invalid: {sent!r} and {json.dumps(sent)} and {sent}")

    monkeypatch.setattr(api, "patch", refusing)
    change = _of(build(_moved(api), api, {"CRM__PASSWORD": key}), "crm")
    assert change.errors == ['what it would restart: invalid: "***" and "***" and ***']


def test_strict_counts_a_secret_whose_variable_is_not_set(api, deployment):  # noqa: F811
    lake = Document(
        "Connection",
        "lake",
        {"roles": ["source"], "connector": "postgres", "config": {**PG, "password": {"env": "LAKE__PASSWORD"}}},
    )
    plan = build([*documents(api), lake], api, {})
    assert (plan.exit_code(strict=False), plan.exit_code(strict=True)) == (2, 1)
    assert plan.exit_code(strict=True) == 1
    assert build([*documents(api), lake], api, {"LAKE__PASSWORD": "x"}).exit_code(strict=True) == 2


def test_a_pipeline_on_a_connection_the_files_move_is_not_pre_flighted_against_the_old_one(api, deployment):  # noqa: F811
    found = _moved(api)
    found.append(Document("Pipeline", "customers", {**_of_spec(api, "orders"), "stream": "customers"}))
    change = _of(build(found, api, EVERY), "customers")
    assert (change.action, change.errors) == ("create", [])
    assert change.unchecked == ["pre-flight: its source, crm, is changed by these files"]


def test_a_target_setting_written_as_null_is_not_set(api, deployment):  # noqa: F811
    found = _edit(documents(api), "Pipeline", "orders", target_config={"namespace": None, "table": None})
    assert _actions(build(found, api, {})) == {}


def test_a_fixed_read_setting_left_out_is_kept_as_the_api_keeps_it(api, deployment):  # noqa: F811
    # refunds reads namespace billing. An edit that does not name it keeps it (_kept_namespace).
    found = _edit(documents(api), "Pipeline", "refunds", read_config={"cursor_column": "updated_at"})
    assert _actions(build(found, api, {})) == {}


def test_an_answer_of_another_shape_is_an_error_not_a_crash(api, deployment, monkeypatch):  # noqa: F811
    monkeypatch.setattr(api, "post", lambda path, body: ["not", "an", "answer"])
    monkeypatch.setattr(api, "patch", lambda path, body, params=None: "nor this")
    found = _edit(_moved(api), "Pipeline", "refunds", top={"status": None})
    found.append(
        Document("Pipeline", "customers", {**_of_spec(api, "orders"), "stream": "customers", "source": "both ways"})
    )
    plan = build(found, api, EVERY)
    assert _of(plan, "crm").errors == ["what it would restart: the API's answer was not what was asked for"]
    assert _of(plan, "customers").errors == ["pre-flight: the API's answer was not what was asked for"]


def test_a_pipeline_on_a_connection_whose_roles_the_files_change_is_not_pre_flighted_against_the_old_ones(
    api,
    deployment,  # noqa: F811
):
    # crm is a source only; the files make it a destination too and write a pipeline to it.
    found = _edit(documents(api), "Connection", "crm", roles=["source", "destination"])
    spec = {**_of_spec(api, "orders"), "stream": "customers", "source": "both ways", "destination": "crm"}
    found.append(Document("Pipeline", "customers", spec))
    change = _of(build(found, api, {}), "customers")
    assert (change.action, change.errors) == ("create", [])
    assert change.unchecked == ["pre-flight: its destination, crm, is changed by these files"]


def test_a_schedule_setting_written_as_null_is_not_one_left_out(api, deployment, no_connecting):  # noqa: F811
    # The API refuses a null there; dropped, the file would plan as unchanged and never be asked.
    found = _edit(documents(api), "Pipeline", "orders", schedule_config={"interval_seconds": 900, "jitter": None})
    change = _of(build(found, api, {}), "orders")
    assert change.action == "update"
    assert [d.setting for d in change.differences] == ["schedule_config.jitter"]
    assert len(change.errors) == 1 and change.errors[0].startswith("pre-flight: Invalid schedule_config")


def test_a_null_target_setting_is_not_sent_to_pre_flight(api, deployment, monkeypatch):  # noqa: F811
    bodies = []
    post = api.post
    monkeypatch.setattr(api, "post", lambda path, body: bodies.append(body) or post(path, body))
    found = _edit(
        documents(api), "Pipeline", "orders", type_change="REBUILD", target_config={"namespace": None, "table": None}
    )
    change = _of(build(found, api, {}), "orders")
    assert (change.action, change.errors) == ("update", [])
    assert bodies[0].get("target_config") is None


def test_a_setting_the_new_roles_do_not_declare_does_not_ask_for_the_secret(api_as, client, deployment):  # noqa: F811
    # Azure SQL's page_size is the source's alone. Dropping that role drops the setting, which the
    # API does not count as a setting changed: it compares what the roles asked for declare.
    config = {"server": "s.database.windows.net", "database": "d", "user": "u", "password": "p", "page_size": 500}
    body = {"name": "sql", "roles": ["source", "destination"], "connector": "azuresql", "config": config}
    _made(client.post("/connections", json=body))
    api = api_as()
    kept = {key: value for key, value in _of_spec(api, "sql")["config"].items() if key != "page_size"}
    found = _edit(documents(api), "Connection", "sql", roles=["destination"], config=kept)
    plan = build(found, api, {})
    change = _of(plan, "sql")
    assert set(_differences(change)) == {"roles", "config.page_size"}
    assert (change.secrets, change.unchecked, change.errors) == ([], [], [])
    assert plan.exit_code(strict=True) == 2


def test_a_replacement_shows_the_read_settings_it_would_lose(api, deployment):  # noqa: F811
    # refunds reads namespace billing. An edit that leaves it out keeps it; a replacement is a
    # new pipeline, made from the document alone, and reads the default schema.
    found = _edit(
        documents(api), "Pipeline", "refunds", stream="refunds_v2", read_config={"cursor_column": "updated_at"}
    )
    change = _of(build(found, api, {}), "refunds")
    assert change.action == "replace"
    assert _differences(change)["read_config.namespace"] == ("billing", None)


def test_a_loss_accepted_before_is_not_said_to_be_unaccepted_on_an_edit(api, deployment, no_connecting):  # noqa: F811
    # refunds was made with LOSS accepted. A document that leaves it out withdraws nothing.
    no_connecting.return_value = (None, [LOSS])
    found = _edit(documents(api), "Pipeline", "refunds", drop=("acknowledged_data_loss",), type_change="STOP")
    change = _of(build(found, api, {}), "refunds")
    assert (change.action, change.errors, change.checks) == ("update", [], [])


def test_a_name_written_twice_in_a_list_that_is_a_set_is_no_change(api, deployment):  # noqa: F811
    # The API keeps one of each: compared as written, the update would be planned for ever.
    found = _edit(documents(api), "Connection", "crm", access_teams=["Member", "Analysts", "Member"])
    found = _edit(found, "Connection", "both ways", roles=["source", "destination", "source"])
    found = _edit(found, "Pipeline", "refunds", lineage_columns=["run_id", "run_id"])
    assert _actions(build(found, api, {})) == {}


def test_a_read_setting_written_as_null_is_not_sent(api, deployment, monkeypatch):  # noqa: F811
    bodies = []
    post = api.post
    monkeypatch.setattr(api, "post", lambda path, body: bodies.append(body) or post(path, body))
    read = {"cursor_column": "modified_at", "namespace": None, "columns": None, "options": None}
    change = _of(build(_edit(documents(api), "Pipeline", "orders", read_config=read), api, {}), "orders")
    assert (change.action, change.errors) == ("update", [])
    assert bodies[0]["read_config"] == {"cursor_column": "modified_at"}


def test_a_value_of_another_type_is_not_the_same_value(api, deployment, no_connecting):  # noqa: F811
    # To Python 900 is 900.0 and 1 is True. To the API they are not, and it refuses the wrong one:
    # taken for the same, the file would plan as unchanged and never be asked.
    found = _edit(documents(api), "Pipeline", "orders", schedule_config={"interval_seconds": 900.0})
    found = _edit(found, "Connection", "warehouse", config={**_of_spec(api, "warehouse")["config"], "port": 5433.0})
    plan = build(found, api, EVERY)
    assert _differences(_of(plan, "orders")) == {"schedule_config.interval_seconds": (900, 900.0)}
    assert _of(plan, "orders").errors and _of(plan, "orders").errors[0].startswith(
        "pre-flight: Invalid schedule_config"
    )
    # Shown as the difference it is, for the API to take or refuse (a port of 5433.0 it takes).
    assert _differences(_of(plan, "warehouse", "Connection")) == {"config.port": (5433, 5433.0)}


def test_a_part_of_a_secret_is_struck_from_a_refusal_too(api, deployment, monkeypatch):  # noqa: F811
    from ferryman.cli.client import ApiError

    key = (
        "-----BEGIN PRIVATE KEY-----\nMIIEvQIBADANBgkqhkiG9w0BAQEFAASC\nBKcwggSjAgEAAoIBAQC7\n-----END PRIVATE KEY-----"
    )

    def refusing(path, body, *, params=None):
        raise ApiError("refused", 400, "could not read the key at 'MIIEvQIBADANBgkqhkiG9w0BAQEFAASC'")

    monkeypatch.setattr(api, "patch", refusing)
    change = _of(build(_moved(api), api, {"CRM__PASSWORD": key}), "crm")
    assert change.errors == ["what it would restart: could not read the key at '***'"]


def test_a_setting_the_api_takes_for_the_same_keeps_the_secret(api, deployment):  # noqa: F811
    # 5433 and 5433.0 differ and are shown; to the API's own test of "a setting changed" they
    # are one, so it takes the stored secret back and its variable is not needed.
    config = {**_of_spec(api, "warehouse")["config"], "port": 5433.0}
    plan = build(_edit(documents(api), "Connection", "warehouse", config=config), api, {})
    change = _of(plan, "warehouse", "Connection")
    assert _differences(change) == {"config.port": (5433, 5433.0)}
    assert (change.secrets, change.unchecked, change.errors) == ([], [], [])
    assert plan.exit_code(strict=True) == 2


def test_an_option_written_as_null_is_not_one_left_out():
    # The API merges an editable option over the stored ones as written, null included, and
    # then refuses it: taken for left out, the file would plan as unchanged.
    from ferryman.cli.plan import _pipeline_differences

    old = _options(file_format="csv")
    found, replaced = _pipeline_differences(
        _options(file_format="csv", file_discovery=None), old, {"file_discovery"}, set()
    )
    assert ([(d.setting, d.old, d.new) for d in found], replaced) == (
        [("read_config.options.file_discovery", None, None)],
        False,
    )
    found, replaced = _pipeline_differences(_options(file_format="csv", quote=None), old, {"file_discovery"}, set())
    assert ([d.setting for d in found], replaced) == (["read_config.options.quote"], True)


def test_a_pipeline_on_a_connection_the_files_enable_is_not_pre_flighted_while_it_is_disabled(api, deployment, client):  # noqa: F811
    _made(client.post(f"/connections/{deployment['warehouse']['id']}/disable"))
    found = _edit(documents(api), "Connection", "warehouse", top={"status": "ACTIVE"})
    found.append(Document("Pipeline", "customers", {**_of_spec(api, "orders"), "stream": "customers"}))
    change = _of(build(found, api, {}), "customers")
    assert (change.action, change.errors) == ("create", [])
    assert change.unchecked == ["pre-flight: its destination, warehouse, is disabled until these files are applied"]


def test_two_documents_are_not_one_object(api, deployment):  # noqa: F811
    # The loader refuses this of files; a plan built of documents refuses it too.
    found = documents(api)
    found.append(dataclasses.replace(_of_document(found, "crm"), name="crm2", previously="crm"))
    plan = build(found, api, {})
    assert _of(plan, "crm2").errors == ["crm has another document in these files"]


def _of_document(found, name):
    (document,) = (d for d in found if d.name == name)
    return document


# --- a secret read from a secret store ---

IN_STORE = {"store": "Prod vault", "secret": "crm-password"}


def _crm_config(**over) -> dict:
    return {"host": "db.internal", "dbname": "app", "user": "reader", "password": IN_STORE, **over}


def test_a_secret_moved_to_a_store_is_an_update_that_sends_nothing(api, deployment, client):  # noqa: F811
    _store(client)
    found = _edit(documents(api), "Connection", "crm", config=_crm_config())
    change = _of(build(found, api, {}), "crm")
    assert (change.action, change.secrets, change.errors, change.unchecked) == ("update", [], [], [])
    assert _differences(change) == {"config.password": ("(a secret)", IN_STORE)}


def test_what_names_a_store_s_secret_plans_to_nothing_once_applied(api, deployment, client):  # noqa: F811
    store = _store(client)
    crm = deployment["crm"]
    config = {**PG, "password": _named(store, "crm-password")}
    _made(client.patch(f"/connections/{crm['id']}", json={"name": "crm", "config": config}))
    found = _edit(documents(api), "Connection", "crm", config=_crm_config())
    assert _actions(build(found, api, {})) == {}
    assert _actions(build(documents(api), api, {})) == {}


def test_another_of_the_store_s_secrets_is_no_setting_changed(api, deployment, client):  # noqa: F811
    store = _store(client, allowed_names=["crm-*", "wh-*"])
    crm = deployment["crm"]
    config = {**PG, "password": _named(store, "crm-password")}
    _made(client.patch(f"/connections/{crm['id']}", json={"name": "crm", "config": config}))
    other = {"store": "Prod vault", "secret": "crm-admin"}
    change = _of(build(_edit(documents(api), "Connection", "crm", config=_crm_config(password=other)), api, {}), "crm")
    assert (change.action, change.checks, change.errors) == ("update", [], [])
    assert _differences(change) == {"config.password": (IN_STORE, other)}


def test_a_store_s_secret_replaced_by_a_typed_one_is_sent(api, deployment, client):  # noqa: F811
    store = _store(client)
    crm = deployment["crm"]
    config = {**PG, "password": _named(store, "crm-password")}
    _made(client.patch(f"/connections/{crm['id']}", json={"name": "crm", "config": config}))
    change = _of(build(documents_with_env(api), api, EVERY), "crm")
    assert _differences(change) == {"config.password": (IN_STORE, "(a secret)")}
    assert change.secrets == [{"setting": "password", "variable": "CRM__PASSWORD", "set": True}]
    assert change.errors == []


def test_a_store_s_secret_the_file_no_longer_has_is_dropped(api, deployment, client, monkeypatch):  # noqa: F811
    # Left out of an edit, the API keeps the secret it reads from the store, as it keeps a typed one.
    store = _store(client)
    crm = deployment["crm"]
    config = {**PG, "password": _named(store, "crm-password")}
    _made(client.patch(f"/connections/{crm['id']}", json={"name": "crm", "config": config}))
    found = _edit(
        documents(api), "Connection", "crm", config={"host": "db.internal", "dbname": "app", "user": "reader"}
    )
    sent = []
    patch = api.patch
    monkeypatch.setattr(
        api, "patch", lambda path, body, params=None: sent.append((path, body)) or patch(path, body, params=params)
    )
    change = _of(build(found, api, {}), "crm")
    assert (change.action, change.errors) == ("update", [])
    assert _differences(change) == {"config.password": (IN_STORE, None)}
    ((path, body),) = sent
    assert body["config"]["password"] == ""
    api.patch(path, body)
    assert client.get(f"/connections/{crm['id']}").json()["store_secrets"] == []
    assert _actions(build(found, api, {})) == {}


def documents_with_env(api):
    return _edit(documents(api), "Connection", "crm", config=_crm_config(password={"env": "CRM__PASSWORD"}))


def test_a_store_that_is_not_there_is_an_error(api, deployment):  # noqa: F811
    change = _of(build(_edit(documents(api), "Connection", "crm", config=_crm_config()), api, {}), "crm")
    assert change.errors == ["there is no secret store named Prod vault that this key may name a secret in"]


def test_a_name_the_store_does_not_give_out_is_the_api_s_refusal(api, deployment, client):  # noqa: F811
    _store(client, allowed_names=["wh-*"])
    change = _of(build(_edit(documents(api), "Connection", "crm", config=_crm_config()), api, {}), "crm")
    assert len(change.errors) == 1 and "doesn't give out the secret 'crm-password'" in change.errors[0]
