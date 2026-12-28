import uuid
from datetime import datetime, timedelta, timezone

import pytest
from tests.api.conftest import login


def _connections(client):
    cfg = {"host": "h", "dbname": "d", "user": "u", "password": "p"}
    s = client.post(
        "/connections",
        json={"name": "s", "roles": ["source"], "connector": "postgres", "config": cfg},
    ).json()
    d = client.post(
        "/connections",
        json={"name": "d", "roles": ["destination"], "connector": "postgres", "config": {**cfg, "dbname": "dw"}},
    ).json()
    return s["id"], d["id"]


def _payload(s, d, **over):
    base = {
        "name": "p1",
        "source_connection_id": s,
        "destination_connection_id": d,
        "stream": "orders",
        "read_strategy": "INCREMENTAL",
        "write_mode": "MERGE",
        "delete_strategy": "IGNORE",
        "primary_key_columns": ["id"],
        "read_config": {"cursor_column": "updated_at"},
        "schedule_type": "FIXED_INTERVAL",
        "schedule_config": {"interval_seconds": 900},
    }
    base.update(over)
    return base


def test_pipelines_require_auth(client):
    assert client.get("/pipelines").status_code == 401


def test_create_list_get_pipeline(client, user):
    login(client, user)
    s, d = _connections(client)
    r = client.post("/pipelines", json=_payload(s, d))
    assert r.status_code == 201, r.text
    body = r.json()
    assert body["read_strategy"] == "INCREMENTAL"
    assert body["status"] == "ACTIVE"
    assert any(p["id"] == body["id"] for p in client.get("/pipelines").json())
    assert client.get(f"/pipelines/{body['id']}").json()["name"] == "p1"


def test_the_list_filters_by_status_and_by_part_of_a_name(client, user):
    # #273, #290: a caller wanting the paused pipelines, or the ones named for a team, took them all.
    login(client, user)
    s, d = _connections(client)
    ids = {}
    for name, stream in [("Orders EU", "orders"), ("orders_us", "orders_us"), ("refunds 100%", "refunds")]:
        r = client.post("/pipelines", json=_payload(s, d, name=name, stream=stream))
        assert r.status_code == 201, r.text
        ids[name] = r.json()["id"]
    assert client.post(f"/pipelines/{ids['orders_us']}/pause").status_code == 200

    def names(**params):
        r = client.get("/pipelines", params=params)
        assert r.status_code == 200, r.text
        return sorted(p["name"] for p in r.json())

    assert names() == ["Orders EU", "orders_us", "refunds 100%"]
    assert names(status="PAUSED") == ["orders_us"]
    assert names(status="ACTIVE") == ["Orders EU", "refunds 100%"]
    assert names(name="ORDERS") == ["Orders EU", "orders_us"]
    assert names(name="orders", status="ACTIVE") == ["Orders EU"]
    # A wildcard typed is itself, never a pattern.
    assert names(name="100%") == ["refunds 100%"]
    assert names(name="s_u") == ["orders_us"]
    assert names(name="%") == ["refunds 100%"]
    assert client.get("/pipelines", params={"status": "BROKEN"}).status_code == 422
    assert client.get("/pipelines", params={"name": "x" * 256}).status_code == 422
    # Postgres refuses a NUL in a string, which was a 500; SQLite takes one.
    assert client.get("/pipelines", params={"name": "a\x00b"}).status_code == 422


def test_create_pipeline_rejects_invalid_matrix(client, user):
    login(client, user)
    s, d = _connections(client)
    # INCREMENTAL + REPLACE is invalid (REPLACE requires FULL_LOAD)
    r = client.post("/pipelines", json=_payload(s, d, write_mode="REPLACE"))
    assert r.status_code == 400
    assert "FULL_LOAD" in r.text


def test_create_pipeline_unknown_connection(client, user):
    login(client, user)
    s, d = _connections(client)
    r = client.post("/pipelines", json=_payload(str(uuid.uuid4()), d))
    assert r.status_code == 400


def test_validate_endpoint(client, user):
    login(client, user)
    s, d = _connections(client)
    base = {
        "source_connection_id": s,
        "destination_connection_id": d,
        "read_strategy": "FULL_LOAD",
        "write_mode": "MERGE",
        "delete_strategy": "IGNORE",
        "primary_key_columns": ["id"],
    }
    assert client.post("/pipelines/validate", json=base).json() == {"valid": True, "errors": [], "data_loss": []}

    bad = client.post("/pipelines/validate", json={**base, "primary_key_columns": []}).json()
    assert bad["valid"] is False
    assert bad["errors"]


def test_validate_refuses_what_create_refuses(client, user):
    # It skipped create's cursor and schedule checks, so it could pass a body create answered with 400.
    login(client, user)
    s, d = _connections(client)
    base = {k: v for k, v in _payload(s, d).items() if k not in ("name", "stream")}
    assert client.post("/pipelines/validate", json=base).json() == {"valid": True, "errors": [], "data_loss": []}
    cases = [
        ({"read_config": {}}, "read_config.cursor_column is required for INCREMENTAL pipelines"),
        ({"schedule_config": {"interval_seconds": "900"}}, "Invalid schedule_config for FIXED_INTERVAL"),
        ({"schedule_type": "MANUAL"}, "schedule_config must be empty for MANUAL pipelines"),
        ({"schedule_type": None}, "schedule_config needs its schedule_type"),
        ({"max_retries": 10, "retry_delay_seconds": 600}, "With 10 retries and 600 s before the first"),
        (
            {"read_config": {"cursor_column": "updated_at", "columns": ["updated_at"]}},
            "The primary key column id is always copied",
        ),
        (
            {"read_config": {"cursor_column": "updated_at", "columns": ["id"]}},
            "The cursor column updated_at is always copied",
        ),
        (
            {"read_config": {"cursor_column": "updated_at", "columns": ["id", "updated_at", "id"]}},
            "read_config.columns names a column more than once",
        ),
        (
            {"read_config": {"cursor_column": "updated_at", "columns": []}},
            "read_config.columns must be a non-empty list",
        ),
    ]
    for over, error in cases:
        body = {**base, **over}
        r = client.post("/pipelines/validate", json=body).json()
        assert r["valid"] is False and r["errors"][0].startswith(error), (over, r)
        assert client.post("/pipelines", json={**_payload(s, d), **over}).status_code in (400, 422), over


def test_delete_pipeline(client, user, mocker):
    _fake_dest(mocker)
    login(client, user)
    s, d = _connections(client)
    created = client.post("/pipelines", json=_payload(s, d)).json()
    assert client.delete(f"/pipelines/{created['id']}").status_code == 204
    assert client.get(f"/pipelines/{created['id']}").status_code == 404


def test_pause_and_resume_require_auth(client):
    pid = uuid.uuid4()
    assert client.post(f"/pipelines/{pid}/pause").status_code == 401
    assert client.post(f"/pipelines/{pid}/resume").status_code == 401


def test_pause_then_resume_toggles_status(client, user):
    login(client, user)
    s, d = _connections(client)
    created = client.post("/pipelines", json=_payload(s, d)).json()
    assert created["status"] == "ACTIVE"

    paused = client.post(f"/pipelines/{created['id']}/pause")
    assert paused.status_code == 200
    assert paused.json()["status"] == "PAUSED"
    assert client.get(f"/pipelines/{created['id']}").json()["status"] == "PAUSED"

    resumed = client.post(f"/pipelines/{created['id']}/resume")
    assert resumed.status_code == 200
    assert resumed.json()["status"] == "ACTIVE"


def test_pause_is_idempotent(client, user):
    login(client, user)
    s, d = _connections(client)
    created = client.post("/pipelines", json=_payload(s, d)).json()
    client.post(f"/pipelines/{created['id']}/pause")
    again = client.post(f"/pipelines/{created['id']}/pause")
    assert again.status_code == 200
    assert again.json()["status"] == "PAUSED"


def test_pause_unknown_pipeline_404(client, user):
    login(client, user)
    assert client.post(f"/pipelines/{uuid.uuid4()}/pause").status_code == 404
    assert client.post(f"/pipelines/{uuid.uuid4()}/resume").status_code == 404


def _make(client):
    s, d = _connections(client)
    return client.post("/pipelines", json=_payload(s, d)).json()


def test_update_requires_auth(client):
    assert client.patch(f"/pipelines/{uuid.uuid4()}", json={"name": "x"}).status_code == 401


def test_update_applies_only_sent_fields(client, user):
    login(client, user)
    p = _make(client)

    res = client.patch(
        f"/pipelines/{p['id']}",
        json={"name": "renamed", "schedule_config": {"interval_seconds": 3600}},
    )
    assert res.status_code == 200
    body = res.json()
    assert body["name"] == "renamed"
    assert body["schedule_config"] == {"interval_seconds": 3600}
    # untouched fields survive
    assert body["write_mode"] == "MERGE"
    assert body["stream"] == "orders"
    assert body["primary_key_columns"] == ["id"]


def test_update_can_change_behavior(client, user):
    login(client, user)
    p = _make(client)
    res = client.patch(
        f"/pipelines/{p['id']}",
        json={"read_strategy": "FULL_LOAD", "write_mode": "REPLACE", "read_config": None},
    )
    assert res.status_code == 200
    assert res.json()["read_strategy"] == "FULL_LOAD"
    assert res.json()["write_mode"] == "REPLACE"


def test_update_rejects_matrix_violation(client, user):
    login(client, user)
    p = _make(client)
    # REPLACE requires FULL_LOAD; the pipeline is INCREMENTAL.
    res = client.patch(f"/pipelines/{p['id']}", json={"write_mode": "REPLACE"})
    assert res.status_code == 400
    assert res.json()["detail"]


def test_update_incremental_requires_cursor(client, user):
    login(client, user)
    p = _make(client)
    res = client.patch(f"/pipelines/{p['id']}", json={"read_config": None})
    assert res.status_code == 400
    assert "cursor_column" in res.json()["detail"]


def test_update_rejects_empty_primary_key(client, user):
    login(client, user)
    p = _make(client)
    assert client.patch(f"/pipelines/{p['id']}", json={"primary_key_columns": []}).status_code == 400


def test_update_rejects_a_repeated_primary_key_column(client, user):
    login(client, user)
    p = _make(client)
    res = client.patch(f"/pipelines/{p['id']}", json={"primary_key_columns": ["id", "id"]})
    assert res.status_code == 400
    assert "more than once" in res.json()["detail"]


def test_update_duplicate_name_conflicts(client, user):
    login(client, user)
    s, d = _connections(client)
    client.post("/pipelines", json=_payload(s, d, name="first", stream="a"))
    second = client.post("/pipelines", json=_payload(s, d, name="second", stream="b")).json()
    assert client.patch(f"/pipelines/{second['id']}", json={"name": "first"}).status_code == 409


def test_update_unknown_pipeline_404(client, user):
    login(client, user)
    assert client.patch(f"/pipelines/{uuid.uuid4()}", json={"name": "x"}).status_code == 404


def _mark_running(api_engine, pipeline_id, tenant_id):
    from datetime import datetime, timezone

    from sqlalchemy.orm import Session

    from ferryman.db.models.pipeline_run import PipelineRun
    from ferryman.enums import RunStatus

    with Session(api_engine) as s:
        s.add(
            PipelineRun(
                id=uuid.uuid4(),
                tenant_id=tenant_id,
                pipeline_id=uuid.UUID(pipeline_id),
                status=RunStatus.RUNNING,
                queued_at=datetime.now(timezone.utc),
            )
        )
        s.commit()


def test_behavior_edit_blocked_during_active_run(client, user, api_engine):
    login(client, user)
    p = _make(client)
    _mark_running(api_engine, p["id"], user.tenant_id)

    res = client.patch(f"/pipelines/{p['id']}", json={"write_mode": "APPEND"})
    assert res.status_code == 409
    assert "in progress" in res.json()["detail"]


def test_name_and_schedule_edit_allowed_during_active_run(client, user, api_engine):
    login(client, user)
    p = _make(client)
    _mark_running(api_engine, p["id"], user.tenant_id)

    res = client.patch(
        f"/pipelines/{p['id']}",
        json={"name": "renamed mid-run", "schedule_config": {"interval_seconds": 60}},
    )
    assert res.status_code == 200
    assert res.json()["name"] == "renamed mid-run"


def test_noop_behavior_patch_allowed_during_active_run(client, user, api_engine):
    login(client, user)
    p = _make(client)
    _mark_running(api_engine, p["id"], user.tenant_id)

    # Same value as current — nothing actually changes, so the guard must not fire.
    res = client.patch(f"/pipelines/{p['id']}", json={"write_mode": "MERGE"})
    assert res.status_code == 200


def test_disable_and_enable_require_auth(client):
    pid = uuid.uuid4()
    assert client.post(f"/pipelines/{pid}/disable").status_code == 401
    assert client.post(f"/pipelines/{pid}/enable").status_code == 401


def test_disable_from_active_then_enable(client, user):
    login(client, user)
    p = _make(client)
    assert p["status"] == "ACTIVE"

    disabled = client.post(f"/pipelines/{p['id']}/disable")
    assert disabled.status_code == 200
    assert disabled.json()["status"] == "DISABLED"

    enabled = client.post(f"/pipelines/{p['id']}/enable")
    assert enabled.status_code == 200
    assert enabled.json()["status"] == "ACTIVE"


def test_disable_from_paused_and_enable_returns_to_active(client, user):
    login(client, user)
    p = _make(client)
    client.post(f"/pipelines/{p['id']}/pause")

    assert client.post(f"/pipelines/{p['id']}/disable").json()["status"] == "DISABLED"
    # Enable always lands on ACTIVE — it does not restore the previous PAUSED state.
    assert client.post(f"/pipelines/{p['id']}/enable").json()["status"] == "ACTIVE"


def test_disable_is_idempotent(client, user):
    login(client, user)
    p = _make(client)
    client.post(f"/pipelines/{p['id']}/disable")
    again = client.post(f"/pipelines/{p['id']}/disable")
    assert again.status_code == 200
    assert again.json()["status"] == "DISABLED"


def test_disable_unknown_pipeline_404(client, user):
    login(client, user)
    assert client.post(f"/pipelines/{uuid.uuid4()}/disable").status_code == 404
    assert client.post(f"/pipelines/{uuid.uuid4()}/enable").status_code == 404


def _run_row(api_engine, pipeline_id, tenant_id, status, claimed=False):
    import uuid as _uuid
    from datetime import datetime, timezone

    from sqlalchemy.orm import Session

    from ferryman.db.models.pipeline_run import PipelineRun
    from ferryman.db.models.run_claim import RunClaim

    with Session(api_engine) as s:
        run = PipelineRun(
            id=_uuid.uuid4(),
            tenant_id=tenant_id,
            pipeline_id=pipeline_id,
            status=status,
            queued_at=datetime.now(timezone.utc),
            attempt=1,
        )
        s.add(run)
        s.flush()
        if claimed:
            s.add(RunClaim(run_id=run.id, worker_id="w1"))
        s.commit()
        return run.id


def test_delete_pipeline_with_runs_removes_history(client, user, api_engine, mocker):
    from sqlalchemy import select
    from sqlalchemy.orm import Session

    from ferryman.db.models.pipeline_run import PipelineRun
    from ferryman.db.models.run_claim import RunClaim
    from ferryman.db.models.schema_change import SchemaChangeEvent

    _fake_dest(mocker)
    login(client, user)
    s, d = _connections(client)
    created = client.post("/pipelines", json=_payload(s, d)).json()
    pid = uuid.UUID(created["id"])
    run_id = _run_row(api_engine, pid, user.tenant_id, "SUCCEEDED", claimed=True)
    with Session(api_engine) as sess:
        change = [{"column": "c", "change": "added", "to": "text"}]
        sess.add(SchemaChangeEvent(tenant_id=user.tenant_id, pipeline_id=pid, run_id=run_id, changes=change))
        sess.add(SchemaChangeEvent(tenant_id=user.tenant_id, pipeline_id=pid, run_id=None, changes=change))
        sess.commit()

    assert client.delete(f"/pipelines/{created['id']}").status_code == 204
    assert client.get(f"/pipelines/{created['id']}").status_code == 404

    with Session(api_engine) as sess:
        assert sess.scalars(select(PipelineRun).where(PipelineRun.pipeline_id == pid)).all() == []
        assert sess.scalars(select(SchemaChangeEvent)).all() == []
        assert sess.scalars(select(RunClaim).where(RunClaim.run_id == run_id)).all() == []


def test_delete_does_not_bind_one_parameter_per_run(client, user, api_engine, mocker):
    # _delete_rows loaded every run id and built `run_id IN (...)` from them: slow for a long
    # history, and past the driver's bound-parameter limit (SQLite 32766, psycopg2/Postgres
    # 65535) the delete failed outright. The claims are now removed through a subquery.
    from sqlalchemy import event, select
    from sqlalchemy.orm import Session

    from ferryman.db.models.pipeline_run import PipelineRun
    from ferryman.db.models.run_claim import RunClaim

    _fake_dest(mocker)
    login(client, user)
    s, d = _connections(client)
    created = client.post("/pipelines", json=_payload(s, d)).json()
    pid = uuid.UUID(created["id"])
    claimed = [_run_row(api_engine, pid, user.tenant_id, "SUCCEEDED", claimed=True) for _ in range(3)]
    for _ in range(150):
        _run_row(api_engine, pid, user.tenant_id, "SUCCEEDED")

    sizes = []

    def record(conn, cursor, statement, parameters, context, executemany):
        sizes.append(len(parameters))

    event.listen(api_engine, "before_cursor_execute", record)
    try:
        assert client.delete(f"/pipelines/{created['id']}").status_code == 204
    finally:
        event.remove(api_engine, "before_cursor_execute", record)

    assert max(sizes) < 20, f"a statement bound {max(sizes)} parameters"
    with Session(api_engine) as sess:
        assert sess.scalars(select(PipelineRun).where(PipelineRun.pipeline_id == pid)).all() == []
        assert sess.scalars(select(RunClaim).where(RunClaim.run_id.in_(claimed))).all() == []


def _fake_dest(mocker):
    dest = mocker.Mock()
    dest.drop_final_table = mocker.Mock()
    dest.drop_staging_table = mocker.Mock()
    dest.close = mocker.Mock()
    mocker.patch("ferryman.api.pipelines._connected_destination", return_value=dest)
    return dest


def test_delete_blocks_while_a_run_is_active(client, user, api_engine, mocker):
    _fake_dest(mocker)
    login(client, user)
    s, d = _connections(client)
    created = client.post("/pipelines", json=_payload(s, d)).json()
    _run_row(api_engine, uuid.UUID(created["id"]), user.tenant_id, "RUNNING")

    r = client.delete(f"/pipelines/{created['id']}")
    assert r.status_code == 409
    assert "in progress" in r.text
    assert client.get(f"/pipelines/{created['id']}").status_code == 200


def _stopping_run(api_engine, pipeline_id, tenant_id, until):
    # A run canceled while a worker held it: its worker has not let go yet (or never will).
    from sqlalchemy.orm import Session

    from ferryman.db.models.pipeline_run import PipelineRun
    from ferryman.enums import RunStatus

    with Session(api_engine) as s:
        run = PipelineRun(
            id=uuid.uuid4(),
            tenant_id=tenant_id,
            pipeline_id=pipeline_id,
            status=RunStatus.CANCELED,
            releasing_until=until,
            releasing_token=uuid.uuid4(),
        )
        s.add(run)
        s.commit()
        return run.id


def test_delete_waits_for_a_canceled_run_whose_worker_has_not_let_go(client, user, api_engine, mocker):
    # Deleting the run's row would drop its hold on its connections' limits, and its worker may
    # still be writing the table a delete can drop (Copilot's review of #480).
    from datetime import datetime, timedelta, timezone

    _fake_dest(mocker)
    login(client, user)
    s, d = _connections(client)
    created = client.post("/pipelines", json=_payload(s, d)).json()
    run_id = _stopping_run(
        api_engine, uuid.UUID(created["id"]), user.tenant_id, datetime.now(timezone.utc) + timedelta(minutes=5)
    )

    r = client.delete(f"/pipelines/{created['id']}")
    assert r.status_code == 409
    assert "still stopping" in r.json()["detail"]
    # Refused whole: the pipeline is as it was, and the run's row and hold are still there.
    assert client.get(f"/pipelines/{created['id']}").json()["status"] == "ACTIVE"
    from sqlalchemy.orm import Session as _Session

    from ferryman.db.models.pipeline_run import PipelineRun as _Run

    with _Session(api_engine) as session:
        assert session.get(_Run, run_id).releasing_until is not None

    from sqlalchemy.orm import Session

    from ferryman.db.models.pipeline_run import PipelineRun

    with Session(api_engine) as session:
        session.get(PipelineRun, run_id).releasing_until = None
        session.commit()
    assert client.delete(f"/pipelines/{created['id']}").status_code in (200, 204)


def test_delete_does_not_wait_for_a_hold_that_has_run_out(client, user, api_engine, mocker):
    from datetime import datetime, timedelta, timezone

    _fake_dest(mocker)
    login(client, user)
    s, d = _connections(client)
    created = client.post("/pipelines", json=_payload(s, d)).json()
    _stopping_run(
        api_engine, uuid.UUID(created["id"]), user.tenant_id, datetime.now(timezone.utc) - timedelta(seconds=1)
    )

    assert client.delete(f"/pipelines/{created['id']}").status_code in (200, 204)


def test_delete_allowed_when_runs_are_terminal(client, user, api_engine, mocker):
    _fake_dest(mocker)
    login(client, user)
    s, d = _connections(client)
    created = client.post("/pipelines", json=_payload(s, d)).json()
    _run_row(api_engine, uuid.UUID(created["id"]), user.tenant_id, "FAILED")

    assert client.delete(f"/pipelines/{created['id']}").status_code == 204


def test_delete_without_toggle_leaves_the_table(client, user, mocker):
    dest = _fake_dest(mocker)
    login(client, user)
    s, d = _connections(client)
    created = client.post("/pipelines", json=_payload(s, d)).json()

    assert client.delete(f"/pipelines/{created['id']}").status_code == 204
    dest.drop_final_table.assert_not_called()
    dest.drop_staging_table.assert_called_once()


def test_delete_with_toggle_drops_the_table(client, user, mocker):
    dest = _fake_dest(mocker)
    login(client, user)
    s, d = _connections(client)
    created = client.post("/pipelines", json=_payload(s, d)).json()

    r = client.delete(f"/pipelines/{created['id']}?drop_destination_table=true")
    assert r.status_code == 204
    dest.drop_final_table.assert_called_once_with("orders")


def _insert_duplicate(api_engine, pipeline_id, name, **over):
    # The API no longer lets a second pipeline write the same table, but ones made before the
    # rule still exist, and the delete guard is for them.
    from sqlalchemy.orm import Session

    from ferryman.db.models.pipeline import Pipeline

    with Session(api_engine) as session:
        src = session.get(Pipeline, uuid.UUID(pipeline_id))
        values = {c.name: getattr(src, c.name) for c in Pipeline.__table__.columns}
        session.add(Pipeline(**{**values, "id": uuid.uuid4(), "name": name, **over}))
        session.commit()


def test_delete_blocks_when_another_pipeline_shares_the_table(client, user, api_engine, mocker):
    _fake_dest(mocker)
    login(client, user)
    s, d = _connections(client)
    first = client.post("/pipelines", json=_payload(s, d)).json()
    _insert_duplicate(api_engine, first["id"], "p2")

    r = client.delete(f"/pipelines/{first['id']}?drop_destination_table=true")
    assert r.status_code == 409
    assert "p2" in r.text
    assert client.get(f"/pipelines/{first['id']}").status_code == 200


def test_delete_blocks_when_a_pipeline_on_another_connection_to_the_database_shares_the_table(
    client, user, api_engine, mocker
):
    # #129: dropping the table would take that pipeline's rows too.
    _fake_dest(mocker)
    login(client, user)
    s, d = _connections(client)
    again = _dest_with(client, "dw-again")
    first = client.post("/pipelines", json=_payload(s, d)).json()
    _insert_duplicate(api_engine, first["id"], "p2", destination_config_id=uuid.UUID(again))

    r = client.delete(f"/pipelines/{first['id']}?drop_destination_table=true")
    assert r.status_code == 409
    assert "p2 (through dw-again)" in r.text


def test_shared_destination_with_a_different_stream_does_not_block(client, user, mocker):
    _fake_dest(mocker)
    login(client, user)
    s, d = _connections(client)
    first = client.post("/pipelines", json=_payload(s, d)).json()
    client.post("/pipelines", json=_payload(s, d, name="p2", stream="widgets"))

    r = client.delete(f"/pipelines/{first['id']}?drop_destination_table=true")
    assert r.status_code == 204


def test_shared_table_check_ignores_the_toggle_when_off(client, user, mocker):
    _fake_dest(mocker)
    login(client, user)
    s, d = _connections(client)
    first = client.post("/pipelines", json=_payload(s, d)).json()
    client.post("/pipelines", json=_payload(s, d, name="p2"))

    assert client.delete(f"/pipelines/{first['id']}").status_code == 204


def test_failed_table_drop_aborts_the_delete(client, user, mocker):
    dest = _fake_dest(mocker)
    dest.drop_final_table.side_effect = RuntimeError("permission denied")
    login(client, user)
    s, d = _connections(client)
    created = client.post("/pipelines", json=_payload(s, d)).json()

    r = client.delete(f"/pipelines/{created['id']}?drop_destination_table=true")
    assert r.status_code == 502
    assert "permission denied" in r.text
    assert client.get(f"/pipelines/{created['id']}").status_code == 200


def test_failed_staging_drop_still_deletes_and_warns(client, user, mocker):
    dest = _fake_dest(mocker)
    dest.drop_staging_table.side_effect = RuntimeError("gone")
    login(client, user)
    s, d = _connections(client)
    created = client.post("/pipelines", json=_payload(s, d)).json()

    r = client.delete(f"/pipelines/{created['id']}")
    assert r.status_code == 200
    assert "gone" in r.json()["warnings"][0]
    assert client.get(f"/pipelines/{created['id']}").status_code == 404


def test_delete_other_tenant_pipeline_is_404(client, user, mocker):
    _fake_dest(mocker)
    login(client, user)
    assert client.delete(f"/pipelines/{uuid.uuid4()}").status_code == 404


def test_a_delete_of_a_pipeline_whose_source_keeps_no_slots_does_not_touch_it(client, user, mocker):
    _fake_dest(mocker)
    mocker.patch("ferryman.api.pipelines._source_keeps_slots", return_value=False)
    src = mocker.patch("ferryman.api.pipelines._cleanup_slots", return_value=[])
    login(client, user)
    s, d = _connections(client)
    created = client.post("/pipelines", json=_payload(s, d)).json()

    assert client.delete(f"/pipelines/{created['id']}").status_code == 204
    src.assert_not_called()


@pytest.mark.parametrize("ran", [True, False])
def test_deleting_a_pipeline_switched_off_cdc_drops_the_slot_it_left(client, user, mocker, api_engine, ran):
    # The run after the edit would have dropped it, and never comes. Left, it holds the source's WAL.
    from sqlalchemy.orm import Session

    from ferryman.db.models.pipeline import Pipeline
    from ferryman.db.models.pipeline_run import PipelineRun
    from ferryman.enums import RunStatus

    _fake_dest(mocker)
    fake_src = mocker.Mock()
    mocker.patch("ferryman.api.pipelines._connected_source", return_value=fake_src)
    login(client, user)
    s, d = _connections(client)
    cdc = _payload(s, d, read_strategy="CDC", write_mode="MERGE", read_config=None)
    created = client.post("/pipelines", json=cdc).json()
    pid = uuid.UUID(created["id"])
    if ran:
        with Session(api_engine) as db:
            row = db.get(Pipeline, pid)
            db.add(
                PipelineRun(
                    tenant_id=row.tenant_id,
                    pipeline_id=pid,
                    status=RunStatus.SUCCEEDED,
                    checkpoint_data={"lsn": "0/16B3748"},
                )
            )
            db.commit()
    assert client.patch(f"/pipelines/{pid}", json={"read_strategy": "FULL_LOAD"}).status_code == 200
    fake_src.drop_slots = mocker.Mock(return_value={pid.hex: "permission denied"})

    r = client.delete(f"/pipelines/{pid}")

    fake_src.drop_slots.assert_called_once_with([pid.hex])
    # A slot that couldn't be dropped is only a warning for a pipeline known to have had one.
    assert (r.status_code, "permission denied" in r.text) == ((200, True) if ran else (204, False))


def test_cdc_delete_reclaims_the_replication_slot(client, user, mocker):
    _fake_dest(mocker)
    fake_src = mocker.Mock()
    fake_src.drop_slots = mocker.Mock(return_value={})
    fake_src.close = mocker.Mock()
    mocker.patch("ferryman.api.pipelines._connected_source", return_value=fake_src)
    login(client, user)
    s, d = _connections(client)
    created = client.post(
        "/pipelines",
        json=_payload(s, d, read_strategy="CDC", write_mode="MERGE", read_config=None),
    ).json()

    assert client.delete(f"/pipelines/{created['id']}").status_code == 204
    # Only its own slot is named: every other was made by another pipeline, or another deployment.
    fake_src.drop_slots.assert_called_once_with([uuid.UUID(created["id"]).hex])
    fake_src.close.assert_called_once()


def test_create_records_the_pipeline_and_delete_keeps_it(client, user, mocker, api_engine):
    # Its slot is this deployment's to drop, during the delete or by a later run's cleanup when
    # the source was out of reach (#125).
    from sqlalchemy.orm import Session

    from ferryman.db.models.pipeline_slot import PipelineSlot

    _fake_dest(mocker)
    mocker.patch("ferryman.api.pipelines._connected_source", side_effect=RuntimeError("unreachable"))
    login(client, user)
    s, d = _connections(client)
    created = client.post(
        "/pipelines",
        json=_payload(s, d, read_strategy="CDC", write_mode="MERGE", read_config=None),
    ).json()
    pid = uuid.UUID(created["id"])
    with Session(api_engine) as db:
        assert db.get(PipelineSlot, pid) is not None

    assert client.delete(f"/pipelines/{created['id']}").status_code == 200
    with Session(api_engine) as db:
        assert db.get(PipelineSlot, pid) is not None


def test_a_slot_the_source_would_not_drop_is_a_warning(client, user, mocker):
    # The drop failed without raising: the slot stays, holding the source's WAL (#160).
    _fake_dest(mocker)
    fake_src = mocker.Mock()
    mocker.patch("ferryman.api.pipelines._connected_source", return_value=fake_src)
    login(client, user)
    s, d = _connections(client)
    created = client.post(
        "/pipelines",
        json=_payload(s, d, read_strategy="CDC", write_mode="MERGE", read_config=None),
    ).json()
    fake_src.drop_slots = mocker.Mock(
        return_value={
            uuid.UUID(created["id"]).hex: "permission denied to use replication slots",
            "f" * 32: "it is in use",
        }
    )

    r = client.delete(f"/pipelines/{created['id']}")

    assert r.status_code == 200, r.text
    assert r.json()["warnings"] == [
        f"Replication slot for {created['name']} could not be dropped: permission denied to use replication slots"
    ]
    assert client.get(f"/pipelines/{created['id']}").status_code == 404


def test_cdc_delete_keeps_other_tenants_slots(client, user, mocker, api_engine):
    # H-05: only this tenant's CDC pipelines were passed as "keep", so cleanup dropped every
    # other tenant's (inactive, between-runs) slot on the same source database. Another tenant's
    # pipeline is recorded too, so it must still be left out while it reads its slot.
    from sqlalchemy.orm import Session

    from ferryman.db.models.connection import Connection
    from ferryman.db.models.pipeline import Pipeline
    from ferryman.db.models.pipeline_slot import PipelineSlot
    from ferryman.db.models.tenant import Tenant

    with Session(api_engine) as s:
        other = Tenant(id=uuid.uuid4(), name="other")
        sc = Connection(is_source=True, id=uuid.uuid4(), tenant_id=other.id, name="s", connector="postgres", config={})
        dc = Connection(
            is_destination=True, id=uuid.uuid4(), tenant_id=other.id, name="d", connector="postgres", config={}
        )
        theirs = Pipeline(
            id=uuid.uuid4(),
            tenant_id=other.id,
            name="theirs",
            source_config_id=sc.id,
            destination_config_id=dc.id,
            stream="t",
            read_strategy="CDC",
            primary_key_columns=["id"],
            write_mode="MERGE",
            delete_strategy="IGNORE",
            schedule_type="MANUAL",
            status="ACTIVE",
        )
        # In FK order: with no relationship() declared, add_all doesn't order the inserts.
        for row in (other, sc, dc, theirs, PipelineSlot(pipeline_id=theirs.id)):
            s.add(row)
            s.flush()
        s.commit()
        their_hex = theirs.id.hex

    _fake_dest(mocker)
    fake_src = mocker.Mock()
    fake_src.drop_slots = mocker.Mock(return_value={})
    mocker.patch("ferryman.api.pipelines._connected_source", return_value=fake_src)
    login(client, user)
    src, dst = _connections(client)
    created = client.post(
        "/pipelines",
        json=_payload(src, dst, read_strategy="CDC", write_mode="MERGE", read_config=None),
    ).json()

    assert client.delete(f"/pipelines/{created['id']}").status_code == 204
    (hexes,) = fake_src.drop_slots.call_args.args
    assert their_hex not in hexes


def test_slot_cleanup_failure_is_only_a_warning(client, user, mocker):
    _fake_dest(mocker)
    mocker.patch(
        "ferryman.api.pipelines._connected_source",
        side_effect=RuntimeError("source unreachable"),
    )
    login(client, user)
    s, d = _connections(client)
    created = client.post(
        "/pipelines",
        json=_payload(s, d, read_strategy="CDC", write_mode="MERGE", read_config=None),
    ).json()

    r = client.delete(f"/pipelines/{created['id']}")
    assert r.status_code == 200
    assert "source unreachable" in r.json()["warnings"][0]
    assert client.get(f"/pipelines/{created['id']}").status_code == 404


# --- schedule_config validation (H-07) ---


@pytest.mark.parametrize(
    "schedule_type, config",
    [
        ("FIXED_INTERVAL", {"interval_seconds": "1h"}),
        ("FIXED_INTERVAL", {"interval_seconds": "3600"}),
        ("FIXED_INTERVAL", {"interval_seconds": True}),
        ("FIXED_INTERVAL", {"interval_seconds": 0}),
        ("FIXED_INTERVAL", {"interval_seconds": -60}),
        ("FIXED_INTERVAL", {"interval_seconds": 1}),
        ("FIXED_INTERVAL", {"interval_seconds": 59}),
        ("SLA_DRIVEN", {"sla_seconds": 3600, "min_interval_seconds": 59}),
        ("FIXED_INTERVAL", {"interval_seconds": 10**15}),
        ("FIXED_INTERVAL", {"interval": 3600}),
        ("SLA_DRIVEN", {"sla_seconds": None}),
        ("SLA_DRIVEN", {"sla_seconds": 3600, "min_interval_seconds": 0}),
        ("SLA_DRIVEN", {"interval_seconds": 3600}),
        ("MANUAL", {"interval_seconds": 3600}),
        ("TIME_OF_DAY", None),
        ("TIME_OF_DAY", {"times": ["02:00"]}),
        ("TIME_OF_DAY", {"time_zone": "UTC"}),
        ("TIME_OF_DAY", {"times": [], "time_zone": "UTC"}),
        ("TIME_OF_DAY", {"times": ["2:00"], "time_zone": "UTC"}),
        ("TIME_OF_DAY", {"times": ["24:00"], "time_zone": "UTC"}),
        ("TIME_OF_DAY", {"times": ["02:00:30"], "time_zone": "UTC"}),
        ("TIME_OF_DAY", {"times": ["02:00\n"], "time_zone": "UTC"}),
        ("TIME_OF_DAY", {"times": ["02:3\u0660"], "time_zone": "UTC"}),
        ("TIME_OF_DAY", {"times": ["02:30", "02:3\u0660"], "time_zone": "UTC"}),
        ("TIME_OF_DAY", {"times": [120], "time_zone": "UTC"}),
        ("TIME_OF_DAY", {"times": ["02:00", "02:00"], "time_zone": "UTC"}),
        ("TIME_OF_DAY", {"times": [f"{h:02}:{m:02}" for h in range(5) for m in range(5)], "time_zone": "UTC"}),
        ("TIME_OF_DAY", {"times": ["02:00"], "time_zone": "Mars/Olympus"}),
        ("TIME_OF_DAY", {"times": ["02:00"], "time_zone": "../etc/passwd"}),
        ("TIME_OF_DAY", {"times": ["02:00"], "time_zone": "CST"}),
        ("TIME_OF_DAY", {"times": ["02:00"], "time_zone": "UTC", "days": []}),
        ("TIME_OF_DAY", {"times": ["02:00"], "time_zone": "UTC", "days": ["monday"]}),
        ("TIME_OF_DAY", {"times": ["02:00"], "time_zone": "UTC", "days": ["mon", "mon"]}),
        ("TIME_OF_DAY", {"times": ["02:00"], "time_zone": "UTC", "days": None}),
        ("TIME_OF_DAY", {"times": ["02:00"], "time_zone": "UTC", "cron": "0 2 * * *"}),
        ("TIME_OF_DAY", {"times": ["02:00"], "time_zone": "UTC", "interval_seconds": 3600}),
    ],
)
def test_create_rejects_a_bad_schedule_config(client, user, schedule_type, config):
    # One such row used to raise inside the scheduler's tick and kill scheduling for every
    # tenant ("unsupported type for timedelta seconds component: str").
    login(client, user)
    s, d = _connections(client)
    r = client.post("/pipelines", json=_payload(s, d, schedule_type=schedule_type, schedule_config=config))
    assert r.status_code == 400, r.text
    assert "schedule_config" in r.json()["detail"]


@pytest.mark.parametrize(
    "schedule_type, config",
    [
        ("FIXED_INTERVAL", {"interval_seconds": 900}),
        ("FIXED_INTERVAL", {"interval_seconds": 60}),
        ("FIXED_INTERVAL", None),
        ("SLA_DRIVEN", {"sla_seconds": 3600, "min_interval_seconds": 60}),
        ("SLA_DRIVEN", {}),
        ("MANUAL", None),
        ("TIME_OF_DAY", {"times": ["02:00"], "time_zone": "UTC"}),
        ("TIME_OF_DAY", {"times": ["07:00", "23:59", "00:00"], "time_zone": "America/Chicago", "days": ["mon", "fri"]}),
    ],
)
def test_create_accepts_a_valid_schedule_config(client, user, schedule_type, config):
    login(client, user)
    s, d = _connections(client)
    r = client.post("/pipelines", json=_payload(s, d, schedule_type=schedule_type, schedule_config=config))
    assert r.status_code == 201, r.text
    assert r.json()["schedule_config"] == config


def _save_schedule(api_engine, pipeline_id, config):
    from sqlalchemy.orm import Session

    from ferryman.db.models.pipeline import Pipeline

    with Session(api_engine) as s:
        s.get(Pipeline, uuid.UUID(pipeline_id)).schedule_config = config
        s.commit()


def test_a_pipeline_saved_under_the_interval_floor_is_refused_only_when_its_schedule_changes(client, user, api_engine):
    # #516: 1 second was accepted, and ran on every tick of the scheduler. Pipelines saved so
    # before the floor keep running, and keep their other edits.
    login(client, user)
    p = _make(client)
    _save_schedule(api_engine, p["id"], {"interval_seconds": 1})

    renamed = client.patch(f"/pipelines/{p['id']}", json={"name": "renamed"})
    sent_back = client.patch(
        f"/pipelines/{p['id']}", json={"description": "as it was", "schedule_config": {"interval_seconds": 1}}
    )
    changed = client.patch(f"/pipelines/{p['id']}", json={"schedule_config": {"interval_seconds": 30}})
    raised = client.patch(f"/pipelines/{p['id']}", json={"schedule_config": {"interval_seconds": 60}})

    assert (renamed.status_code, sent_back.status_code) == (200, 200)
    assert sent_back.json()["schedule_config"] == {"interval_seconds": 1}
    assert changed.status_code == 400
    assert changed.json()["detail"] == (
        "Invalid schedule_config for FIXED_INTERVAL: interval_seconds: must be at least 60 seconds"
    )
    assert raised.status_code == 200


def test_an_interval_under_the_floor_is_kept_key_by_key_when_the_edit_form_sends_the_schedule_whole(
    client, user, api_engine
):
    # From Copilot's review of #519: the edit form sends the schedule with its defaults filled in,
    # so comparing whole dictionaries refused a rename of a pipeline stored without sla_seconds.
    login(client, user)
    s, d = _connections(client)
    p = client.post("/pipelines", json=_payload(s, d, schedule_type="SLA_DRIVEN", schedule_config={})).json()
    _save_schedule(api_engine, p["id"], {"min_interval_seconds": 30})
    whole = {"sla_seconds": 3600, "min_interval_seconds": 30}

    renamed = client.patch(f"/pipelines/{p['id']}", json={"name": "renamed", "schedule_config": whole})
    lowered = client.patch(f"/pipelines/{p['id']}", json={"schedule_config": {**whole, "min_interval_seconds": 20}})
    moved = client.patch(
        f"/pipelines/{p['id']}",
        json={"schedule_type": "FIXED_INTERVAL", "schedule_config": {"interval_seconds": 30}},
    )

    assert renamed.status_code == 200 and renamed.json()["schedule_config"] == whole
    assert (lowered.status_code, moved.status_code) == (400, 400)


def test_preflight_of_an_existing_pipeline_keeps_its_interval_under_the_floor(client, user, api_engine):
    # From Copilot's review of #519: `ferryman plan` pre-flights an edit with the whole document,
    # so a retries-only edit of such a pipeline was refused for a schedule it didn't change.
    login(client, user)
    p = _make(client)
    s, d = p["source_connection_id"], p["destination_connection_id"]
    _save_schedule(api_engine, p["id"], {"interval_seconds": 1})
    body = {
        k: v for k, v in _payload(s, d, schedule_config={"interval_seconds": 1}).items() if k not in ("name", "stream")
    }

    its_own = client.post("/pipelines/validate", json={**body, "pipeline_id": p["id"]}).json()
    lowered = client.post(
        "/pipelines/validate", json={**body, "pipeline_id": p["id"], "schedule_config": {"interval_seconds": 2}}
    ).json()
    new = client.post("/pipelines/validate", json=body).json()

    assert its_own["valid"] is True, its_own
    assert lowered["valid"] is False and new["valid"] is False
    assert "must be at least 60 seconds" in new["errors"][0]


def test_update_rejects_a_bad_schedule_config(client, user):
    login(client, user)
    s, d = _connections(client)
    created = client.post("/pipelines", json=_payload(s, d)).json()
    r = client.patch(f"/pipelines/{created['id']}", json={"schedule_config": {"interval_seconds": "1h"}})
    assert r.status_code == 400
    assert client.get(f"/pipelines/{created['id']}").json()["schedule_config"] == {"interval_seconds": 900}


def test_update_validates_the_config_against_a_new_schedule_type(client, user):
    login(client, user)
    s, d = _connections(client)
    created = client.post("/pipelines", json=_payload(s, d)).json()
    r = client.patch(f"/pipelines/{created['id']}", json={"schedule_type": "SLA_DRIVEN"})
    assert r.status_code == 400  # the stored {"interval_seconds": 900} isn't an SLA config


def _schedule_since(api_engine, pipeline_id):
    from sqlalchemy.orm import Session

    from ferryman.db.models.pipeline import Pipeline

    with Session(api_engine) as s:
        return s.get(Pipeline, uuid.UUID(pipeline_id)).schedule_since


def test_setting_a_timed_schedule_records_when_and_sending_it_back_unchanged_does_not(client, user, api_engine):
    # Only set times after the schedule was last set are run (#430): the edit form sends the
    # whole schedule back with every save, and a rename must not move that line.
    login(client, user)
    s, d = _connections(client)
    p = client.post("/pipelines", json=_payload(s, d)).json()
    at_two = {"times": ["02:00"], "time_zone": "UTC"}

    assert _schedule_since(api_engine, p["id"]) is None
    switched = client.patch(f"/pipelines/{p['id']}", json={"schedule_type": "TIME_OF_DAY", "schedule_config": at_two})
    first = _schedule_since(api_engine, p["id"])
    renamed = client.patch(
        f"/pipelines/{p['id']}", json={"name": "renamed", "schedule_type": "TIME_OF_DAY", "schedule_config": at_two}
    )
    kept = _schedule_since(api_engine, p["id"])
    changed = client.patch(
        f"/pipelines/{p['id']}", json={"schedule_config": {"times": ["02:00", "14:00"], "time_zone": "UTC"}}
    )

    assert switched.status_code == renamed.status_code == changed.status_code == 200, switched.text
    assert first is not None and kept == first
    assert _schedule_since(api_engine, p["id"]) > first


def test_a_timed_schedule_sent_back_in_the_forms_order_is_not_a_change(client, user, api_engine):
    # The edit form sends the times sorted and leaves out `days` for every day. A schedule made
    # through the API in another order must not count as edited by a rename, which would move
    # the line and drop a run that is overdue.
    login(client, user)
    s, d = _connections(client)
    p = client.post("/pipelines", json=_payload(s, d)).json()
    every_day = ["sun", "mon", "tue", "wed", "thu", "fri", "sat"]
    as_made = {"times": ["14:00", "02:00"], "time_zone": "UTC", "days": every_day}
    client.patch(f"/pipelines/{p['id']}", json={"schedule_type": "TIME_OF_DAY", "schedule_config": as_made})
    first = _schedule_since(api_engine, p["id"])

    renamed = client.patch(
        f"/pipelines/{p['id']}",
        json={"name": "renamed", "schedule_config": {"times": ["02:00", "14:00"], "time_zone": "UTC"}},
    )

    assert renamed.status_code == 200, renamed.text
    assert first is not None and _schedule_since(api_engine, p["id"]) == first


def test_a_timed_pipeline_reports_its_next_set_time(client, user):
    login(client, user)
    s, d = _connections(client)
    config = {"times": ["02:00"], "time_zone": "UTC"}
    p = client.post("/pipelines", json=_payload(s, d, schedule_type="TIME_OF_DAY", schedule_config=config)).json()

    at = datetime.fromisoformat(client.get(f"/pipelines/{p['id']}").json()["next_run"]["at"])

    assert (at.hour, at.minute) == (2, 0)
    assert timedelta(0) < at - datetime.now(timezone.utc) <= timedelta(days=1)


# --- read_config / stream validation on create (M-06) ---


def test_create_requires_a_cursor_column_for_incremental(client, user):
    # Update enforced this but create didn't, so the pipeline was stored and every run
    # ended CONFIG_ERROR (and even a description-only PATCH then failed).
    login(client, user)
    s, d = _connections(client)
    r = client.post("/pipelines", json=_payload(s, d, read_config=None))
    assert r.status_code == 400
    assert "cursor_column" in r.json()["detail"]


def test_create_rejects_an_empty_stream(client, user):
    login(client, user)
    s, d = _connections(client)
    r = client.post("/pipelines", json=_payload(s, d, stream="  "))
    assert r.status_code == 400
    assert "stream" in r.json()["detail"]


# --- delete vs. a run starting mid-delete (M-17) ---


def _status(api_engine, pipeline_id):
    from sqlalchemy.orm import Session

    from ferryman.db.models.pipeline import Pipeline

    with Session(api_engine) as s:
        return s.get(Pipeline, uuid.UUID(pipeline_id)).status.value


def test_delete_disables_the_pipeline_before_touching_the_destination(client, user, api_engine, mocker):
    # Between the "no active run" check and the row delete the scheduler could queue a run
    # and a worker start it, recreating the table this delete just dropped.
    dest = _fake_dest(mocker)
    login(client, user)
    s, d = _connections(client)
    created = client.post("/pipelines", json=_payload(s, d)).json()
    seen = {}
    dest.drop_final_table.side_effect = lambda stream: seen.setdefault("status", _status(api_engine, created["id"]))

    assert client.delete(f"/pipelines/{created['id']}?drop_destination_table=true").status_code == 204
    assert seen["status"] == "DISABLED"


def test_an_aborted_delete_restores_the_pipeline_status(client, user, api_engine, mocker):
    dest = _fake_dest(mocker)
    dest.drop_final_table.side_effect = RuntimeError("permission denied")
    login(client, user)
    s, d = _connections(client)
    created = client.post("/pipelines", json=_payload(s, d)).json()
    assert client.delete(f"/pipelines/{created['id']}?drop_destination_table=true").status_code == 502
    assert _status(api_engine, created["id"]) == "ACTIVE"

    _run_row(api_engine, uuid.UUID(created["id"]), user.tenant_id, "RUNNING")
    assert client.delete(f"/pipelines/{created['id']}").status_code == 409
    assert _status(api_engine, created["id"]) == "ACTIVE"


def test_delete_aborts_if_a_run_started_during_cleanup(client, user, api_engine, mocker):
    dest = _fake_dest(mocker)
    login(client, user)
    s, d = _connections(client)
    created = client.post("/pipelines", json=_payload(s, d)).json()
    dest.drop_staging_table.side_effect = lambda staging: _run_row(
        api_engine, uuid.UUID(created["id"]), user.tenant_id, "CLAIMED", claimed=True
    )
    r = client.delete(f"/pipelines/{created['id']}")
    assert r.status_code == 409, r.text
    assert client.get(f"/pipelines/{created['id']}").status_code == 200


def _set_status(api_engine, pipeline_id, status):
    from sqlalchemy.orm import Session

    from ferryman.db.models.pipeline import Pipeline
    from ferryman.enums import PipelineStatus

    with Session(api_engine) as s:
        s.get(Pipeline, uuid.UUID(pipeline_id)).status = PipelineStatus(status)
        s.commit()


def test_an_unexpected_error_during_delete_restores_the_pipeline_status(client, user, api_engine, mocker):
    # Only HTTPException restored the status; any other error left the pipeline DISABLED
    # (schedule stopped, manual runs refused) although nothing had been deleted.
    _fake_dest(mocker)
    mocker.patch("ferryman.api.pipelines._assert_table_not_shared", side_effect=RuntimeError("db hiccup"))
    login(client, user)
    s, d = _connections(client)
    created = client.post("/pipelines", json=_payload(s, d)).json()
    with pytest.raises(RuntimeError):
        client.delete(f"/pipelines/{created['id']}?drop_destination_table=true")
    assert _status(api_engine, created["id"]) == "ACTIVE"


def test_delete_aborts_if_the_pipeline_was_enabled_during_cleanup(client, user, api_engine, mocker):
    # `enable` is allowed from DISABLED, so a second request could reopen the door mid-delete.
    # The delete must notice, abort, and leave the status the other request set.
    dest = _fake_dest(mocker)
    login(client, user)
    s, d = _connections(client)
    created = client.post("/pipelines", json=_payload(s, d)).json()
    assert client.post(f"/pipelines/{created['id']}/pause").status_code == 200
    dest.drop_staging_table.side_effect = lambda staging: _set_status(api_engine, created["id"], "ACTIVE")
    r = client.delete(f"/pipelines/{created['id']}")
    assert r.status_code == 409, r.text
    assert _status(api_engine, created["id"]) == "ACTIVE"


def test_a_failing_source_close_does_not_fail_a_completed_delete(client, user, mocker):
    _fake_dest(mocker)
    fake_src = mocker.Mock()
    fake_src.drop_slots = mocker.Mock(return_value={})
    fake_src.close = mocker.Mock(side_effect=RuntimeError("connection dropped"))
    mocker.patch("ferryman.api.pipelines._connected_source", return_value=fake_src)
    login(client, user)
    s, d = _connections(client)
    created = client.post(
        "/pipelines",
        json=_payload(s, d, read_strategy="CDC", write_mode="MERGE", read_config=None),
    ).json()
    assert client.delete(f"/pipelines/{created['id']}").status_code in (200, 204)
    assert client.get(f"/pipelines/{created['id']}").status_code == 404


def test_delete_aborts_if_the_pipeline_was_enabled_while_the_destination_was_closing(client, user, api_engine, mocker):
    # The "was it changed" check ran before dest.close(), which is a network round trip, so an
    # enable landing after it went unnoticed and the delete went on over a re-opened pipeline.
    dest = _fake_dest(mocker)
    login(client, user)
    s, d = _connections(client)
    created = client.post("/pipelines", json=_payload(s, d)).json()
    assert client.post(f"/pipelines/{created['id']}/pause").status_code == 200
    dest.close.side_effect = lambda: _set_status(api_engine, created["id"], "ACTIVE")

    r = client.delete(f"/pipelines/{created['id']}")

    assert r.status_code == 409, r.text
    assert _status(api_engine, created["id"]) == "ACTIVE"
    assert client.get(f"/pipelines/{created['id']}").status_code == 200


def test_delete_of_a_pipeline_removed_meanwhile_is_a_404(client, user, api_engine, mocker):
    from sqlalchemy import delete as sa_delete
    from sqlalchemy.orm import Session

    from ferryman.db.models.pipeline import Pipeline

    dest = _fake_dest(mocker)
    login(client, user)
    s, d = _connections(client)
    created = client.post("/pipelines", json=_payload(s, d)).json()

    def remove_it():
        with Session(api_engine) as other:
            other.execute(sa_delete(Pipeline).where(Pipeline.id == uuid.UUID(created["id"])))
            other.commit()

    dest.close.side_effect = remove_it
    assert client.delete(f"/pipelines/{created['id']}").status_code == 404


def test_a_failure_removing_the_rows_restores_the_pipeline_status(client, user, api_engine, mocker):
    # Only the cleanup was covered by the restore: an error in the final delete left the
    # pipeline DISABLED, with its schedule stopped and nothing deleted.
    _fake_dest(mocker)
    mocker.patch("ferryman.api.pipelines._delete_rows", side_effect=RuntimeError("db down"))
    login(client, user)
    s, d = _connections(client)
    created = client.post("/pipelines", json=_payload(s, d)).json()

    with pytest.raises(RuntimeError):
        client.delete(f"/pipelines/{created['id']}")

    assert _status(api_engine, created["id"]) == "ACTIVE"


def test_status_changes_lock_the_pipeline_row(client, user, mocker):
    # Structural: SQLite ignores FOR UPDATE, so this only pins that set_status asks for the
    # lock. The real blocking is proved against Postgres in test_pipeline_delete_lock.py.
    from sqlalchemy.orm import Session

    from ferryman.db.models.pipeline import Pipeline

    login(client, user)
    s, d = _connections(client)
    created = client.post("/pipelines", json=_payload(s, d)).json()
    get = mocker.spy(Session, "get")

    assert client.post(f"/pipelines/{created['id']}/pause").status_code == 200

    locked = [c for c in get.call_args_list if c.args[1] is Pipeline and c.kwargs.get("with_for_update")]
    assert locked, "set_status read the pipeline without locking it"


@pytest.mark.parametrize(
    "field",
    [
        "name",
        "read_strategy",
        "write_mode",
        "delete_strategy",
        "primary_key_columns",
        "schedule_type",
    ],
)
def test_update_rejects_an_explicit_null_for_a_required_field(client, user, field):
    # L-07: schedule_type=null was a 500 (an unpacking error) and name=null a misleading 409.
    login(client, user)
    p = _make(client)
    r = client.patch(f"/pipelines/{p['id']}", json={field: None})
    assert r.status_code == 422
    assert field in r.text
    assert client.get(f"/pipelines/{p['id']}").json()[field] == p[field]


@pytest.mark.parametrize("action", ["pause", "resume"])
def test_pause_and_resume_cannot_bring_back_a_disabled_pipeline(client, user, action):
    # L-08: pause on a DISABLED pipeline set PAUSED, which allows manual runs again.
    login(client, user)
    p = _make(client)
    client.post(f"/pipelines/{p['id']}/disable")
    r = client.post(f"/pipelines/{p['id']}/{action}")
    assert r.status_code == 409
    assert client.get(f"/pipelines/{p['id']}").json()["status"] == "DISABLED"
    assert client.post(f"/pipelines/{p['id']}/runs").status_code == 409


def test_enable_does_not_unpause_a_paused_pipeline(client, user):
    login(client, user)
    p = _make(client)
    client.post(f"/pipelines/{p['id']}/pause")
    assert client.post(f"/pipelines/{p['id']}/enable").status_code == 409
    assert client.get(f"/pipelines/{p['id']}").json()["status"] == "PAUSED"


def _live_pair(client, live_pg, table_sql):
    import psycopg2

    conn = psycopg2.connect(**live_pg)
    conn.autocommit = True
    with conn.cursor() as cur:
        cur.execute(table_sql)
    conn.close()
    cfg = dict(live_pg)
    src = client.post(
        "/connections",
        json={
            "name": "live-src",
            "roles": ["source"],
            "connector": "postgres",
            "config": cfg,
        },
    ).json()["id"]
    dst = client.post(
        "/connections",
        json={
            "name": "live-dst",
            "roles": ["destination"],
            "connector": "postgres",
            "config": cfg,
        },
    ).json()["id"]
    return src, dst


def _validate(client, src, dst, **over):
    body = {
        "source_connection_id": src,
        "destination_connection_id": dst,
        "read_strategy": "FULL_LOAD",
        "write_mode": "MERGE",
        "delete_strategy": "IGNORE",
        "primary_key_columns": ["id"],
        "stream": "people",
        "target_config": {"table": "people_copy"},
    } | over
    return client.post("/pipelines/validate", json=body).json()


def test_preflight_checks_the_source_key_against_the_live_table(client, user, live_pg):
    # UX-05: pre-flight only checked the strategy matrix, so a non-unique primary key
    # "passed" and the first run ended CONFIG_ERROR.
    login(client, user)
    src, dst = _live_pair(client, live_pg, "CREATE TABLE people (id int PRIMARY KEY, name text)")
    assert _validate(client, src, dst) == {"valid": True, "errors": [], "data_loss": []}
    bad = _validate(client, src, dst, primary_key_columns=["name"])
    assert bad["valid"] is False
    assert "no PRIMARY KEY or UNIQUE constraint covers them" in bad["errors"][0]


def test_preflight_reports_a_missing_table_and_cursor(client, user, live_pg):
    login(client, user)
    src, dst = _live_pair(client, live_pg, "CREATE TABLE people (id int PRIMARY KEY, name text)")
    assert "not found" in _validate(client, src, dst, stream="nobody")["errors"][0]
    bad = _validate(client, src, dst, read_strategy="INCREMENTAL", read_config={"cursor_column": "updated_at"})
    assert "cursor_column 'updated_at' does not exist" in bad["errors"][0]


def test_preflight_checks_cdc_prerequisites(client, user, live_pg):
    # The CDC pipeline in the UX review "passed" against a server with wal_level=replica
    # and failed on its first run.
    login(client, user)
    src, dst = _live_pair(client, live_pg, "CREATE TABLE people (id int PRIMARY KEY, name text)")
    bad = _validate(client, src, dst, read_strategy="CDC")
    assert bad["valid"] is False
    assert "wal_level" in bad["errors"][0]


def test_preflight_reports_an_unreachable_source(client, user):
    login(client, user)
    cfg = {"host": "127.0.0.1", "port": 1, "dbname": "d", "user": "u", "password": "p"}
    src = client.post(
        "/connections", json={"name": "down", "roles": ["source"], "connector": "postgres", "config": cfg}
    ).json()["id"]
    dst = client.post(
        "/connections",
        json={"name": "down-dst", "roles": ["destination"], "connector": "postgres", "config": {**cfg, "dbname": "dw"}},
    ).json()["id"]
    bad = _validate(client, src, dst)
    assert bad["valid"] is False
    assert bad["errors"][0].startswith("Could not check the source:")


# UX-11: the Pipelines list couldn't show which pipelines were failing without a runs request
# per pipeline, so each pipeline carries its latest run.
def test_pipelines_carry_their_latest_run(client, user, api_engine):
    from datetime import datetime, timedelta, timezone

    from sqlalchemy.orm import Session

    from ferryman.db.models.pipeline_run import PipelineRun
    from ferryman.enums import RunStatus

    login(client, user)
    s, d = _connections(client)
    busy = client.post("/pipelines", json=_payload(s, d, name="busy", stream="busy_t")).json()
    client.post("/pipelines", json=_payload(s, d, name="idle", stream="idle_t")).json()
    now = datetime.now(timezone.utc)
    with Session(api_engine) as session:
        for minutes, status in ((30, RunStatus.SUCCEEDED), (5, RunStatus.FAILED)):
            session.add(
                PipelineRun(
                    id=uuid.uuid4(),
                    tenant_id=user.tenant_id,
                    pipeline_id=uuid.UUID(busy["id"]),
                    status=status,
                    attempt=1,
                    queued_at=now - timedelta(minutes=minutes),
                )
            )
        session.commit()

    listed = {p["name"]: p for p in client.get("/pipelines").json()}
    assert listed["busy"]["last_run"]["status"] == "FAILED"
    assert listed["busy"]["last_run"]["queued_at"] is not None
    assert listed["idle"]["last_run"] is None
    assert client.get(f"/pipelines/{busy['id']}").json()["last_run"]["status"] == "FAILED"


def _add_run(api_engine, user, pipeline_id, status, queued_at, completed_at=None, attempt=1, checkpoint_data=None):
    from sqlalchemy.orm import Session

    from ferryman.db.models.pipeline_run import PipelineRun
    from ferryman.enums import RunStatus

    with Session(api_engine) as session:
        session.add(
            PipelineRun(
                id=uuid.uuid4(),
                tenant_id=user.tenant_id,
                pipeline_id=uuid.UUID(pipeline_id),
                status=RunStatus(status),
                attempt=attempt,
                queued_at=queued_at,
                completed_at=completed_at,
                checkpoint_data=checkpoint_data,
            )
        )
        session.commit()


def test_a_scheduled_pipeline_reports_when_it_runs_next(client, user, api_engine):
    from datetime import datetime, timedelta, timezone

    login(client, user)
    s, d = _connections(client)
    p = client.post("/pipelines", json=_payload(s, d)).json()
    done = datetime(2030, 1, 1, 12, 0, tzinfo=timezone.utc)
    _add_run(api_engine, user, p["id"], "SUCCEEDED", done - timedelta(minutes=1), done)

    got = client.get(f"/pipelines/{p['id']}").json()["next_run"]

    assert got == {"at": "2030-01-01T12:15:00+00:00", "attempt": 1, "kind": "scheduled"}


def test_a_pipeline_that_never_ran_is_due_at_its_creation(client, user):
    login(client, user)
    s, d = _connections(client)
    p = client.post("/pipelines", json=_payload(s, d)).json()

    got = client.get(f"/pipelines/{p['id']}").json()["next_run"]

    assert got["kind"] == "scheduled" and got["attempt"] == 1 and got["at"]


def test_a_failed_run_with_retries_left_reports_the_retry(client, user, api_engine):
    from datetime import datetime, timezone

    login(client, user)
    s, d = _connections(client)
    p = client.post("/pipelines", json=_payload(s, d)).json()
    failed = datetime(2030, 1, 1, 12, 0, 7, tzinfo=timezone.utc)
    _add_run(api_engine, user, p["id"], "FAILED", failed, failed, attempt=2)

    got = client.get(f"/pipelines/{p['id']}").json()["next_run"]

    # defaults: 60 s retry delay, doubled per attempt already made
    assert got == {"at": "2030-01-01T12:02:07+00:00", "attempt": 3, "kind": "retry"}


def test_next_run_is_listed_with_the_pipelines(client, user):
    login(client, user)
    s, d = _connections(client)
    client.post("/pipelines", json=_payload(s, d))

    assert client.get("/pipelines").json()[0]["next_run"]["kind"] == "scheduled"


def test_there_is_no_next_run_for_a_paused_manual_or_running_pipeline(client, user, api_engine):
    from datetime import datetime, timezone

    login(client, user)
    s, d = _connections(client)
    paused = client.post("/pipelines", json=_payload(s, d, name="paused", stream="paused_t")).json()
    _set_status(api_engine, paused["id"], "PAUSED")
    client.post(
        "/pipelines", json=_payload(s, d, name="manual", stream="manual_t", schedule_type="MANUAL", schedule_config={})
    ).json()
    busy = client.post("/pipelines", json=_payload(s, d, name="busy", stream="busy_t")).json()
    _add_run(api_engine, user, busy["id"], "RUNNING", datetime(2030, 1, 1, tzinfo=timezone.utc))

    listed = {p["name"]: p["next_run"] for p in client.get("/pipelines").json()}

    assert listed == {"paused": None, "manual": None, "busy": None}


def _source_with(client, name, **config):
    cfg = {"host": "h", "dbname": "d", "user": "u", "password": "p", **config}
    return client.post(
        "/connections",
        json={"name": name, "roles": ["source"], "connector": "postgres", "config": cfg},
    ).json()["id"]


def test_a_pipeline_can_name_a_namespace_its_connection_leaves_unset(client, user):
    login(client, user)
    s, d = _connections(client)

    r = client.post(
        "/pipelines", json=_payload(s, d, read_config={"cursor_column": "updated_at", "namespace": "sales"})
    )

    assert r.status_code == 201
    assert r.json()["read_config"] == {"cursor_column": "updated_at", "namespace": "sales"}


def test_a_pipeline_namespace_that_differs_from_its_connections_is_refused(client, user):
    login(client, user)
    _, d = _connections(client)
    pinned = _source_with(client, "pinned", schema="archive")

    r = client.post(
        "/pipelines", json=_payload(pinned, d, read_config={"cursor_column": "updated_at", "namespace": "sales"})
    )

    assert r.status_code == 400
    assert "archive" in r.json()["detail"] and "sales" in r.json()["detail"]


def test_the_same_namespace_as_the_connections_is_accepted(client, user):
    login(client, user)
    _, d = _connections(client)
    pinned = _source_with(client, "pinned", schema="sales")

    r = client.post(
        "/pipelines", json=_payload(pinned, d, read_config={"cursor_column": "updated_at", "namespace": "sales"})
    )

    assert r.status_code == 201


@pytest.mark.parametrize("bad", ["", "  ", 5, ["a"], None])
def test_a_namespace_must_be_a_non_empty_string(client, user, bad):
    login(client, user)
    s, d = _connections(client)

    r = client.post("/pipelines", json=_payload(s, d, read_config={"cursor_column": "updated_at", "namespace": bad}))

    assert r.status_code == 400
    assert "namespace" in r.json()["detail"]


def test_editing_a_pipeline_without_naming_the_namespace_keeps_it(client, user):
    # The edit form sends read_config with only the cursor; replacing it wholesale would
    # drop the namespace, and the pipeline would start reading the connection's default.
    login(client, user)
    s, d = _connections(client)
    made = client.post(
        "/pipelines", json=_payload(s, d, read_config={"cursor_column": "updated_at", "namespace": "sales"})
    ).json()

    r = client.patch(f"/pipelines/{made['id']}", json={"read_config": {"cursor_column": "id"}})

    assert r.status_code == 200
    assert r.json()["read_config"] == {"cursor_column": "id", "namespace": "sales"}


def test_a_pipelines_namespace_cannot_be_changed(client, user):
    login(client, user)
    s, d = _connections(client)
    made = client.post(
        "/pipelines", json=_payload(s, d, read_config={"cursor_column": "updated_at", "namespace": "sales"})
    ).json()

    r = client.patch(
        f"/pipelines/{made['id']}", json={"read_config": {"cursor_column": "updated_at", "namespace": "archive"}}
    )

    assert r.status_code == 400
    assert "namespace" in r.json()["detail"]


def test_a_namespace_cannot_be_added_to_an_existing_pipeline(client, user):
    login(client, user)
    s, d = _connections(client)
    made = client.post("/pipelines", json=_payload(s, d)).json()

    r = client.patch(
        f"/pipelines/{made['id']}", json={"read_config": {"cursor_column": "updated_at", "namespace": "sales"}}
    )

    assert r.status_code == 400


def test_preflight_looks_for_the_table_in_the_chosen_namespace(client, user, live_pg):
    login(client, user)
    src, dst = _live_pair(
        client,
        live_pg,
        "CREATE SCHEMA sales; CREATE TABLE sales.people (id int PRIMARY KEY, name text)",
    )

    assert _validate(client, src, dst, read_config={"namespace": "sales"}) == {
        "valid": True,
        "errors": [],
        "data_loss": [],
    }
    missing = _validate(client, src, dst)
    assert missing["valid"] is False and "not found" in missing["errors"][0]


def test_preflight_refuses_a_namespace_that_differs_from_the_connections(client, user, live_pg):
    login(client, user)
    src = client.post(
        "/connections",
        json={
            "name": "pinned",
            "roles": ["source"],
            "connector": "postgres",
            "config": {**live_pg, "schema": "public"},
        },
    ).json()["id"]
    dst = client.post(
        "/connections",
        json={
            "name": "wh",
            "roles": ["destination"],
            "connector": "postgres",
            "config": dict(live_pg),
        },
    ).json()["id"]

    got = _validate(client, src, dst, read_config={"namespace": "sales"})

    assert got["valid"] is False
    assert "public" in got["errors"][0] and "sales" in got["errors"][0]


def _dest_with(client, name, **config):
    cfg = {"host": "h", "dbname": "dw", "user": "u", "password": "p", **config}
    return client.post(
        "/connections",
        json={"name": name, "roles": ["destination"], "connector": "postgres", "config": cfg},
    ).json()["id"]


def test_a_pipeline_can_say_where_it_writes(client, user):
    login(client, user)
    s, d = _connections(client)

    r = client.post("/pipelines", json=_payload(s, d, target_config={"namespace": "archive", "table": "orders_copy"}))

    assert r.status_code == 201
    assert r.json()["target_config"] == {"namespace": "archive", "table": "orders_copy"}
    assert client.get("/pipelines").json()[0]["target_config"] == {"namespace": "archive", "table": "orders_copy"}


def test_a_pipeline_without_a_target_has_none(client, user):
    login(client, user)
    s, d = _connections(client)

    assert client.post("/pipelines", json=_payload(s, d)).json()["target_config"] is None


def test_a_target_option_left_out_is_stored_as_the_default_it_was_made_with(client, user):
    # Snowflake's names: a later default never changes how an existing pipeline names its columns.
    login(client, user)
    s, _ = _connections(client)
    cfg = {"account": "myorg-acct", "database": "DW", "warehouse": "WH", "user": "U", "private_key": "k"}
    d = client.post(
        "/connections", json={"name": "sf", "roles": ["destination"], "connector": "snowflake", "config": cfg}
    ).json()["id"]

    r = client.post("/pipelines", json=_payload(s, d, target_config={"table": "ORDERS"}))

    assert r.status_code == 201, r.text
    assert r.json()["target_config"] == {"names": "upper_snake", "table": "ORDERS"}


@pytest.mark.parametrize("bad", [{"unknown": "x"}, {"table": ""}, {"namespace": 5}])
def test_a_target_the_destination_does_not_accept_is_refused(client, user, bad):
    login(client, user)
    s, d = _connections(client)

    r = client.post("/pipelines", json=_payload(s, d, target_config=bad))

    assert r.status_code == 400
    assert "target" in r.json()["detail"]


def test_a_target_namespace_that_differs_from_the_destination_connections_is_refused(client, user):
    login(client, user)
    s, _ = _connections(client)
    pinned = _dest_with(client, "pinned-dst", schema="public")

    r = client.post("/pipelines", json=_payload(s, pinned, target_config={"namespace": "archive"}))

    assert r.status_code == 400
    assert "public" in r.json()["detail"] and "archive" in r.json()["detail"]


def test_two_pipelines_cannot_write_the_same_destination_table(client, user):
    login(client, user)
    s, d = _connections(client)
    first = client.post("/pipelines", json=_payload(s, d, name="first")).json()

    r = client.post("/pipelines", json=_payload(s, d, name="second"))

    assert r.status_code == 409
    assert "first" in r.json()["detail"]
    assert first["name"] == "first"


def test_the_same_table_name_in_another_namespace_is_a_different_destination_table(client, user):
    login(client, user)
    s, d = _connections(client)
    client.post("/pipelines", json=_payload(s, d, name="a", target_config={"namespace": "sales"}))

    r = client.post("/pipelines", json=_payload(s, d, name="b", target_config={"namespace": "archive"}))

    assert r.status_code == 201


def test_another_table_name_in_the_same_namespace_is_fine(client, user):
    login(client, user)
    s, d = _connections(client)
    client.post("/pipelines", json=_payload(s, d, name="a"))

    r = client.post("/pipelines", json=_payload(s, d, name="b", target_config={"table": "orders_2"}))

    assert r.status_code == 201


def test_an_explicit_target_that_equals_an_earlier_pipelines_default_collides(client, user):
    # The first pipeline has no target_config: it writes public.<stream>. Naming that same
    # place explicitly must not slip past the check.
    login(client, user)
    s, d = _connections(client)
    client.post("/pipelines", json=_payload(s, d, name="legacy"))

    r = client.post(
        "/pipelines", json=_payload(s, d, name="explicit", target_config={"namespace": "public", "table": "orders"})
    )

    assert r.status_code == 409
    assert "legacy" in r.json()["detail"]


def test_a_destination_connection_to_another_database_is_a_different_place(client, user):
    login(client, user)
    s, d = _connections(client)
    other = _dest_with(client, "other-dst", dbname="elsewhere")
    client.post("/pipelines", json=_payload(s, d, name="a"))

    assert client.post("/pipelines", json=_payload(s, other, name="b")).status_code == 201


def test_another_connection_to_the_same_database_is_the_same_place(client, user):
    # #129: the check compared only pipelines on one connection, so a second connection to the
    # same database (made per team, or again under another name) let two pipelines write one
    # table. Host case and a port left at its default don't make it another database.
    login(client, user)
    s, d = _connections(client)
    again = _dest_with(client, "dw-again", host=" H ", port=5432)
    assert client.post("/pipelines", json=_payload(s, d, name="a")).status_code == 201

    r = client.post("/pipelines", json=_payload(s, again, name="b"))

    assert (r.status_code, r.json()["detail"]) == (
        409,
        "public.orders is already written by: a (through d). Choose another table or schema.",
    )
    r = client.post("/pipelines/validate", json={k: v for k, v in _payload(s, again, name="b").items() if k != "name"})
    assert r.json()["errors"] == ["public.orders is already written by: a (through d). Choose another table or schema."]


def test_a_connection_fixed_namespace_counts_for_the_collision(client, user):
    login(client, user)
    s, _ = _connections(client)
    pinned = _dest_with(client, "pinned-dst", schema="sales")
    client.post("/pipelines", json=_payload(s, pinned, name="a"))

    r = client.post("/pipelines", json=_payload(s, pinned, name="b", target_config={"namespace": "sales"}))

    assert r.status_code == 409


def test_preflight_reports_a_colliding_target(client, user):
    login(client, user)
    s, d = _connections(client)
    client.post("/pipelines", json=_payload(s, d, name="first", stream="people"))

    got = _validate(client, s, d, target_config=None)

    assert got["valid"] is False and "first" in got["errors"][0]


def test_preflight_reports_a_destination_namespace_that_does_not_exist(client, user, live_pg):
    login(client, user)
    src, dst = _live_pair(client, live_pg, "CREATE TABLE people (id int PRIMARY KEY, name text)")

    missing = _validate(client, src, dst, target_config={"namespace": "nope", "table": "people_copy"})
    present = _validate(client, src, dst, target_config={"namespace": "public", "table": "people_copy"})

    assert missing["valid"] is False
    assert "nope" in missing["errors"][0] and "does not exist" in missing["errors"][0]
    assert present == {"valid": True, "errors": [], "data_loss": []}


def test_a_target_cannot_be_changed_after_the_pipeline_exists(client, user):
    login(client, user)
    s, d = _connections(client)
    made = client.post("/pipelines", json=_payload(s, d, target_config={"namespace": "sales"})).json()

    r = client.patch(f"/pipelines/{made['id']}", json={"name": "renamed", "target_config": {"namespace": "archive"}})

    assert r.status_code == 400
    assert r.json()["detail"] == "The target of an existing pipeline cannot be changed"
    after = client.get(f"/pipelines/{made['id']}").json()
    assert (after["name"], after["target_config"]) == (made["name"], {"namespace": "sales"})


def _sql_server(client):
    cfg = {"server": "h", "database": "dw", "user": "u", "password": "p"}
    return client.post(
        "/connections", json={"name": "mssql", "roles": ["destination"], "connector": "azuresql", "config": cfg}
    ).json()["id"]


def test_a_target_setting_marked_editable_changes_with_an_edit(client, user):
    # SQL Server's lock decides neither where the pipeline writes nor a name.
    login(client, user)
    s, _ = _connections(client)
    made = client.post("/pipelines", json=_payload(s, _sql_server(client), target_config={"table": "t"})).json()
    assert made["target_config"] == {"lock": "automatic", "table": "t"}

    r = client.patch(f"/pipelines/{made['id']}", json={"target_config": {"lock": "table"}})

    assert r.status_code == 200, r.text
    assert r.json()["target_config"] == {"lock": "table", "table": "t"}
    assert client.get(f"/pipelines/{made['id']}").json()["target_config"] == {"lock": "table", "table": "t"}


def test_an_editable_target_setting_is_given_to_a_pipeline_made_before_it(client, user, api_engine):
    from sqlalchemy.orm import Session

    from ferryman.db.models.pipeline import Pipeline

    login(client, user)
    s, _ = _connections(client)
    made = client.post("/pipelines", json=_payload(s, _sql_server(client), target_config={"table": "t"})).json()
    with Session(api_engine) as session:
        session.get(Pipeline, uuid.UUID(made["id"])).target_config = {"table": "t"}
        session.commit()

    r = client.patch(f"/pipelines/{made['id']}", json={"target_config": {"table": "t", "lock": "table"}})

    assert r.status_code == 200, r.text
    assert r.json()["target_config"] == {"table": "t", "lock": "table"}


def test_an_edit_of_an_editable_target_setting_still_cannot_move_the_target(client, user):
    login(client, user)
    s, _ = _connections(client)
    made = client.post("/pipelines", json=_payload(s, _sql_server(client), target_config={"table": "t"})).json()

    r = client.patch(f"/pipelines/{made['id']}", json={"target_config": {"table": "other", "lock": "table"}})

    assert r.status_code == 400
    assert r.json()["detail"] == "The target of an existing pipeline cannot be changed"
    assert client.get(f"/pipelines/{made['id']}").json()["target_config"] == made["target_config"]


def test_an_editable_target_setting_takes_only_a_value_its_destination_offers(client, user):
    login(client, user)
    s, _ = _connections(client)
    made = client.post("/pipelines", json=_payload(s, _sql_server(client), target_config={"table": "t"})).json()

    r = client.patch(f"/pipelines/{made['id']}", json={"target_config": {"lock": "rows"}})

    assert r.status_code == 400
    assert "target invalid" in r.json()["detail"]
    assert client.get(f"/pipelines/{made['id']}").json()["target_config"] == made["target_config"]


def test_an_editable_target_setting_changes_while_a_run_is_in_progress(client, user):
    # Like the schedule: the run under way keeps the destination it was made with.
    login(client, user)
    s, _ = _connections(client)
    made = client.post("/pipelines", json=_payload(s, _sql_server(client), target_config={"table": "t"})).json()
    assert client.post(f"/pipelines/{made['id']}/runs").status_code == 201

    r = client.patch(f"/pipelines/{made['id']}", json={"target_config": {"lock": "table"}})

    assert r.status_code == 200, r.text
    assert r.json()["target_config"]["lock"] == "table"


# #512: PipelineUpdate didn't declare the route, pydantic dropped it, and the edit answered 200
# having changed nothing, where the same attempt through read_config.namespace was refused.
@pytest.mark.parametrize(
    ("field", "value", "what"),
    [
        ("stream", "another_table", "stream"),
        ("stream", None, "stream"),
        ("source_connection_id", str(uuid.uuid4()), "source connection"),
        ("destination_connection_id", str(uuid.uuid4()), "destination connection"),
        ("target_config", {"table": "elsewhere"}, "target"),
    ],
)
def test_an_edit_that_would_move_the_route_is_refused(client, user, field, value, what):
    login(client, user)
    s, d = _connections(client)
    made = client.post("/pipelines", json=_payload(s, d, target_config={"namespace": "sales"})).json()

    r = client.patch(f"/pipelines/{made['id']}", json={"name": "renamed", field: value})

    assert r.status_code == 400
    assert r.json()["detail"] == f"The {what} of an existing pipeline cannot be changed"
    assert client.get(f"/pipelines/{made['id']}").json()["name"] == made["name"]


def test_an_edit_may_send_the_route_back_as_it_is(client, user):
    login(client, user)
    s, d = _connections(client)
    made = client.post("/pipelines", json=_payload(s, d, target_config={"namespace": "sales"})).json()
    route = {f: made[f] for f in ("source_connection_id", "destination_connection_id", "stream", "target_config")}

    r = client.patch(f"/pipelines/{made['id']}", json={"name": "renamed", **route})

    assert r.status_code == 200
    assert r.json()["name"] == "renamed"
    assert {f: r.json()[f] for f in route} == route


def _delete_with_spy(client, mocker, pipeline_id):
    dest = mocker.Mock()
    patched = mocker.patch("ferryman.api.pipelines._connected_destination", return_value=dest)
    r = client.delete(f"/pipelines/{pipeline_id}", params={"drop_destination_table": "true"})
    return r, dest, patched


def test_delete_drops_the_table_the_pipeline_wrote_in_its_target_namespace(client, user, mocker):
    login(client, user)
    s, d = _connections(client)
    made = client.post(
        "/pipelines", json=_payload(s, d, target_config={"namespace": "archive", "table": "orders_copy"})
    ).json()

    r, dest, patched = _delete_with_spy(client, mocker, made["id"])

    assert r.status_code in (200, 204)
    dest.drop_final_table.assert_called_once_with("orders_copy")
    assert patched.call_args.kwargs["namespace"] == "archive"


def test_delete_may_drop_a_table_another_pipeline_shares_the_stream_name_of(client, user, mocker):
    # Same stream, different destination tables: nothing else writes this one.
    login(client, user)
    s, d = _connections(client)
    client.post("/pipelines", json=_payload(s, d, name="a"))
    made = client.post("/pipelines", json=_payload(s, d, name="b", target_config={"table": "orders_2"})).json()

    r, dest, _ = _delete_with_spy(client, mocker, made["id"])

    assert r.status_code in (200, 204)
    dest.drop_final_table.assert_called_once_with("orders_2")


def _unregister_destination(api_engine, connection_id):
    from sqlalchemy.orm import Session

    from ferryman.db.models.connection import Connection

    with Session(api_engine) as session:
        session.get(Connection, uuid.UUID(connection_id)).connector = "no-longer-installed"
        session.commit()


def test_a_pipeline_whose_destination_connector_is_gone_can_still_be_deleted(client, user, api_engine):
    login(client, user)
    s, d = _connections(client)
    made = client.post("/pipelines", json=_payload(s, d)).json()
    _unregister_destination(api_engine, d)

    r = client.delete(f"/pipelines/{made['id']}")

    assert r.status_code == 200
    assert r.json()["warnings"]
    assert client.get(f"/pipelines/{made['id']}").status_code == 404


def test_dropping_the_table_of_a_pipeline_whose_connector_is_gone_fails_and_keeps_it(client, user, api_engine):
    login(client, user)
    s, d = _connections(client)
    made = client.post("/pipelines", json=_payload(s, d)).json()
    _unregister_destination(api_engine, d)

    r = client.delete(f"/pipelines/{made['id']}", params={"drop_destination_table": "true"})

    assert r.status_code == 502
    assert client.get(f"/pipelines/{made['id']}").status_code == 200


def test_a_pipeline_reports_where_it_writes_by_default(client, user):
    login(client, user)
    s, d = _connections(client)

    made = client.post("/pipelines", json=_payload(s, d)).json()

    assert made["writes_to"] == {"namespace": "public", "table": "orders", "separator": "."}
    assert client.get(f"/pipelines/{made['id']}").json()["writes_to"] == {
        "namespace": "public",
        "table": "orders",
        "separator": ".",
    }


def test_a_pipeline_reports_the_target_it_was_given(client, user):
    login(client, user)
    s, d = _connections(client)

    made = client.post(
        "/pipelines", json=_payload(s, d, target_config={"namespace": "archive", "table": "orders_copy"})
    ).json()

    assert made["writes_to"] == {"namespace": "archive", "table": "orders_copy", "separator": "."}


def test_the_connections_own_schema_is_where_it_writes_when_the_target_names_none(client, user):
    login(client, user)
    s, _ = _connections(client)
    pinned = _dest_with(client, "pinned-dst", schema="warehouse")

    made = client.post("/pipelines", json=_payload(s, pinned, target_config={"table": "t"})).json()

    assert made["writes_to"] == {"namespace": "warehouse", "table": "t", "separator": "."}


def test_the_list_reports_it_for_every_pipeline(client, user):
    login(client, user)
    s, d = _connections(client)
    other = _dest_with(client, "other-dst", schema="dst2")
    client.post("/pipelines", json=_payload(s, d, name="a", stream="a_t"))
    client.post("/pipelines", json=_payload(s, other, name="b", stream="b_t"))

    listed = {p["name"]: p["writes_to"] for p in client.get("/pipelines").json()}

    assert listed == {
        "a": {"namespace": "public", "table": "a_t", "separator": "."},
        "b": {"namespace": "dst2", "table": "b_t", "separator": "."},
    }


def test_a_pipeline_whose_destination_connector_is_gone_still_lists(client, user, api_engine):
    login(client, user)
    s, d = _connections(client)
    made = client.post("/pipelines", json=_payload(s, d)).json()
    _unregister_destination(api_engine, d)

    got = client.get(f"/pipelines/{made['id']}")

    assert got.status_code == 200
    assert got.json()["writes_to"] == {"namespace": None, "table": "orders", "separator": "."}


def test_a_pipeline_reports_where_it_reads_by_default(client, user):
    login(client, user)
    s, d = _connections(client)

    made = client.post("/pipelines", json=_payload(s, d)).json()

    assert made["reads_from"] == {"namespace": "public", "table": "orders", "separator": "."}
    assert client.get(f"/pipelines/{made['id']}").json()["reads_from"] == {
        "namespace": "public",
        "table": "orders",
        "separator": ".",
    }


def test_a_pipeline_reports_the_connector_at_each_end(client, user):
    login(client, user)
    s, d = _connections(client)

    made = client.post("/pipelines", json=_payload(s, d)).json()
    listed = client.get("/pipelines").json()

    for got in (made, client.get(f"/pipelines/{made['id']}").json(), listed[0]):
        assert (got["source_connector"], got["destination_connector"]) == ("postgres", "postgres")


def test_a_pipeline_names_the_connection_at_each_end(client, user):
    # A page naming the route can't list connections: pipelines:view doesn't imply
    # connections:view (#138).
    login(client, user)
    s, d = _connections(client)

    made = client.post("/pipelines", json=_payload(s, d)).json()
    listed = client.get("/pipelines").json()

    for got in (made, client.get(f"/pipelines/{made['id']}").json(), listed[0]):
        assert (got["source_connection_name"], got["destination_connection_name"]) == ("s", "d")


def test_a_pipeline_reports_the_namespace_it_was_given_to_read(client, user):
    login(client, user)
    s, d = _connections(client)

    made = client.post(
        "/pipelines", json=_payload(s, d, read_config={"cursor_column": "updated_at", "namespace": "sales"})
    ).json()

    assert made["reads_from"] == {"namespace": "sales", "table": "orders", "separator": "."}


def test_the_source_connections_own_schema_is_where_it_reads(client, user):
    login(client, user)
    _, d = _connections(client)
    pinned = _source_with(client, "pinned", schema="archive")

    made = client.post("/pipelines", json=_payload(pinned, d)).json()

    assert made["reads_from"] == {"namespace": "archive", "table": "orders", "separator": "."}


def test_the_list_reports_where_each_pipeline_reads(client, user):
    login(client, user)
    s, d = _connections(client)
    pinned = _source_with(client, "pinned", schema="archive")
    client.post("/pipelines", json=_payload(s, d, name="a", stream="a_t"))
    client.post("/pipelines", json=_payload(pinned, d, name="b", stream="b_t"))

    listed = {p["name"]: p["reads_from"] for p in client.get("/pipelines").json()}

    assert listed == {
        "a": {"namespace": "public", "table": "a_t", "separator": "."},
        "b": {"namespace": "archive", "table": "b_t", "separator": "."},
    }


def test_a_destination_table_name_over_the_destinations_limit_is_refused(client, user):
    login(client, user)
    s, d = _connections(client)

    r = client.post("/pipelines", json=_payload(s, d, target_config={"table": "t" * 64}))

    assert r.status_code == 400
    assert "64 bytes" in r.json()["detail"] and "63" in r.json()["detail"]


def test_a_delta_folder_the_destination_cant_take_is_refused_on_create(client, user):
    # The source table's name is the folder by default, and isn't checked by target_config.
    login(client, user)
    s, _ = _connections(client)
    lake = client.post(
        "/connections",
        json={
            "name": "lake",
            "roles": ["destination"],
            "connector": "azureblob",
            "config": {"account": "acct", "container": "lake", "sas_token": "sv=1&sig=x"},
        },
    ).json()["id"]

    refused = client.post("/pipelines", json=_payload(s, lake, name="a", stream="my orders"))
    named = client.post(
        "/pipelines", json=_payload(s, lake, name="b", stream="my orders", target_config={"table": "sales/my-orders"})
    )

    assert refused.status_code == 400
    assert "can't be used: use letters, digits" in refused.json()["detail"]
    assert "name the destination table" in refused.json()["detail"]
    assert named.status_code == 201
    # A folder is shown in its container as its path is: lake/sales/my-orders.
    assert named.json()["writes_to"] == {"namespace": "lake", "table": "sales/my-orders", "separator": "/"}


def test_the_limit_counts_bytes_not_characters_in_the_api_too(client, user):
    login(client, user)
    s, d = _connections(client)

    too_long = client.post("/pipelines", json=_payload(s, d, name="a", target_config={"table": "é" * 32}))
    fits = client.post("/pipelines", json=_payload(s, d, name="b", target_config={"table": "é" * 31}))

    assert too_long.status_code == 400
    assert fits.status_code == 201


def test_a_table_of_exactly_the_limit_is_accepted(client, user):
    login(client, user)
    s, d = _connections(client)

    assert client.post("/pipelines", json=_payload(s, d, target_config={"table": "t" * 63})).status_code == 201


def test_a_long_source_table_needs_a_destination_name_that_fits(client, user):
    # A SQL Server table can have 128 characters; Postgres would cut the default (the source
    # name) at 63 and silently merge two long names that share a prefix.
    login(client, user)
    s, d = _connections(client)
    long_stream = "s" * 100

    refused = client.post("/pipelines", json=_payload(s, d, stream=long_stream))
    named = client.post(
        "/pipelines", json=_payload(s, d, name="named", stream=long_stream, target_config={"table": "short_name"})
    )

    assert refused.status_code == 400
    assert "destination" in refused.json()["detail"].lower()
    assert named.status_code == 201
    assert named.json()["reads_from"]["table"] == long_stream


def test_a_destination_schema_over_the_limit_is_refused(client, user):
    login(client, user)
    s, d = _connections(client)

    r = client.post("/pipelines", json=_payload(s, d, target_config={"namespace": "n" * 64}))

    assert r.status_code == 400


def test_preflight_reports_a_name_over_the_limit(client, user):
    login(client, user)
    s, d = _connections(client)

    got = _validate(client, s, d, stream="s" * 100, target_config=None)

    assert got["valid"] is False
    assert "63" in got["errors"][0]


def test_a_pipeline_made_before_the_limit_still_lists(client, user, api_engine):
    # Existing pipelines may already have a name Postgres truncated; they are not touched.
    login(client, user)
    s, d = _connections(client)
    made = client.post("/pipelines", json=_payload(s, d, name="short", stream="short_t")).json()
    from sqlalchemy.orm import Session

    from ferryman.db.models.pipeline import Pipeline

    with Session(api_engine) as session:
        session.get(Pipeline, uuid.UUID(made["id"])).stream = "L" * 100
        session.commit()

    got = client.get(f"/pipelines/{made['id']}")

    assert got.status_code == 200
    assert got.json()["writes_to"]["table"] == "L" * 100


def test_a_pipeline_without_a_time_limit_of_its_own_returns_none(client, user):
    login(client, user)
    s, d = _connections(client)
    body = client.post("/pipelines", json=_payload(s, d)).json()
    assert body["run_timeout_seconds"] is None


def test_a_pipeline_can_be_created_with_its_own_time_limit(client, user):
    login(client, user)
    s, d = _connections(client)
    r = client.post("/pipelines", json=_payload(s, d, run_timeout_seconds=7200))
    assert r.status_code == 201, r.text
    assert client.get(f"/pipelines/{r.json()['id']}").json()["run_timeout_seconds"] == 7200


@pytest.mark.parametrize("value", [59, 30 * 86_400 + 1, "3600", 3600.5, True])
def test_a_time_limit_outside_a_minute_to_30_days_or_not_an_integer_is_refused(client, user, value):
    login(client, user)
    s, d = _connections(client)
    r = client.post("/pipelines", json=_payload(s, d, run_timeout_seconds=value))
    assert r.status_code == 422


def test_a_time_limit_can_be_set_kept_and_cleared_back_to_the_default(client, user):
    login(client, user)
    p = _make(client)
    url = f"/pipelines/{p['id']}"
    assert client.patch(url, json={"run_timeout_seconds": 3600}).json()["run_timeout_seconds"] == 3600
    assert client.patch(url, json={"name": "renamed"}).json()["run_timeout_seconds"] == 3600
    assert client.patch(url, json={"run_timeout_seconds": None}).json()["run_timeout_seconds"] is None


def test_a_time_limit_edit_is_allowed_during_an_active_run(client, user, api_engine):
    # A run already under way keeps the limit it started with, like a schedule edit.
    login(client, user)
    p = _make(client)
    _mark_running(api_engine, p["id"], user.tenant_id)
    res = client.patch(f"/pipelines/{p['id']}", json={"run_timeout_seconds": 600})
    assert res.status_code == 200


# #128: max_retries and retry_delay_seconds were fixed at 3 and 60 s for every pipeline.
def test_a_pipeline_starts_with_three_retries_a_minute_apart(client, user):
    login(client, user)
    s, d = _connections(client)
    body = client.post("/pipelines", json=_payload(s, d)).json()
    assert (body["max_retries"], body["retry_delay_seconds"]) == (3, 60)


def test_a_pipeline_can_be_created_with_its_own_retries(client, user):
    login(client, user)
    s, d = _connections(client)
    r = client.post("/pipelines", json=_payload(s, d, max_retries=0, retry_delay_seconds=300))
    assert r.status_code == 201, r.text
    got = client.get(f"/pipelines/{r.json()['id']}").json()
    assert (got["max_retries"], got["retry_delay_seconds"]) == (0, 300)


@pytest.mark.parametrize(
    "over",
    [
        {"max_retries": -1},
        {"max_retries": 11},
        {"max_retries": "3"},
        {"max_retries": None},
        {"retry_delay_seconds": 0},
        {"retry_delay_seconds": 3601},
        {"retry_delay_seconds": 60.5},
    ],
)
def test_retries_outside_their_bounds_or_not_integers_are_refused(client, user, over):
    login(client, user)
    s, d = _connections(client)
    assert client.post("/pipelines", json=_payload(s, d, **over)).status_code == 422
    p = client.post("/pipelines", json=_payload(s, d)).json()
    assert client.patch(f"/pipelines/{p['id']}", json=over).status_code == 422
    # Pre-flight refuses them too, rather than passing what create and update refuse.
    body = {k: v for k, v in _payload(s, d, **over).items() if k not in ("name", "stream")}
    assert client.post("/pipelines/validate", json=body).status_code == 422


def test_a_last_retry_waiting_more_than_a_day_is_refused(client, user):
    # 600 s doubled nine times is 307,200 s, over three days.
    login(client, user)
    s, d = _connections(client)
    r = client.post("/pipelines", json=_payload(s, d, max_retries=10, retry_delay_seconds=600))
    assert r.status_code == 400
    assert "at most 86400 s (24 hours)" in r.json()["detail"]
    # 3600 s doubled four times is 57,600 s: allowed.
    assert (
        client.post("/pipelines", json=_payload(s, d, name="ok", max_retries=5, retry_delay_seconds=3600)).status_code
        == 201
    )


def test_a_retry_edit_is_checked_against_the_saved_other_half(client, user):
    login(client, user)
    p = _make(client)
    url = f"/pipelines/{p['id']}"
    assert client.patch(url, json={"retry_delay_seconds": 3600}).status_code == 200
    # With the saved 3600 s, ten retries would wait 3600 * 2^9 before the last.
    assert client.patch(url, json={"max_retries": 10}).status_code == 400
    got = client.patch(url, json={"max_retries": 5}).json()
    assert (got["max_retries"], got["retry_delay_seconds"]) == (5, 3600)
    assert client.patch(url, json={"name": "renamed"}).json()["max_retries"] == 5


def test_a_retry_edit_is_allowed_during_an_active_run(client, user, api_engine):
    # Read when a run fails, not by the run under way: like the schedule, not a behavior change.
    login(client, user)
    p = _make(client)
    _mark_running(api_engine, p["id"], user.tenant_id)
    assert client.patch(f"/pipelines/{p['id']}", json={"max_retries": 1, "retry_delay_seconds": 30}).status_code == 200


def _blob_connections(client):
    s = client.post(
        "/connections",
        json={
            "name": "files",
            "roles": ["source"],
            "connector": "azureblob",
            "config": {"account": "acct", "container": "data"},
        },
    ).json()
    _, d = _connections(client)
    return s["id"], d


_CSV = {
    "file_format": "csv",
    "csv_delimiter": "semicolon",
    "csv_header": True,
    "csv_quote": "double",
    "csv_encoding": "utf-8",
}


def test_a_pipeline_keeps_the_read_options_its_source_takes(client, user):
    login(client, user)
    s, d = _blob_connections(client)
    body = _payload(s, d, read_config={"cursor_column": "_file_modified_at", "options": _CSV})
    res = client.post("/pipelines", json=body)
    assert res.status_code == 201, res.text
    assert res.json()["read_config"]["options"] == _CSV


@pytest.mark.parametrize(
    "options, match",
    [
        ({"file_format": "xml"}, "file_format"),
        ({"file_format": "csv", "csv_delimiter": "custom"}, "csv_custom_delimiter"),
    ],
)
def test_read_options_the_source_refuses_are_refused_on_create_and_in_pre_flight(client, user, options, match):
    login(client, user)
    s, d = _blob_connections(client)
    body = _payload(s, d, read_config={"cursor_column": "_file_modified_at", "options": options})
    res = client.post("/pipelines", json=body)
    assert res.status_code == 400
    assert match in res.json()["detail"]
    check = client.post("/pipelines/validate", json=body).json()
    assert check["valid"] is False and match in check["errors"][0]


def test_a_source_that_takes_no_read_options_refuses_them(client, user):
    login(client, user)
    s, d = _connections(client)
    res = client.post("/pipelines", json=_payload(s, d, read_config={"cursor_column": "updated_at", "options": {}}))
    assert res.status_code == 400
    assert "takes no read options" in res.json()["detail"]


def test_read_options_are_fixed_once_the_pipeline_exists(client, user):
    # They decide the columns, as the stream does: changed, the destination would keep the old
    # columns beside the new ones.
    login(client, user)
    s, d = _blob_connections(client)
    p = client.post(
        "/pipelines", json=_payload(s, d, read_config={"cursor_column": "_file_modified_at", "options": _CSV})
    ).json()
    changed = client.patch(
        f"/pipelines/{p['id']}",
        json={"read_config": {"cursor_column": "_file_modified_at", "options": {**_CSV, "csv_delimiter": "tab"}}},
    )
    assert changed.status_code == 400
    assert "file settings" in changed.json()["detail"]
    # The edit form sends read_config without them: they are kept.
    kept = client.patch(f"/pipelines/{p['id']}", json={"read_config": {"cursor_column": "_file_modified_at"}})
    assert kept.status_code == 200, kept.text
    assert kept.json()["read_config"]["options"] == _CSV


def test_a_read_option_marked_editable_changes_on_update_and_the_others_stay_fixed(client, user):
    # How new files are found decides no column, and an existing pipeline must be able to turn
    # the change feed on without being made again, which would read every file again.
    login(client, user)
    s, d = _blob_connections(client)
    p = client.post(
        "/pipelines", json=_payload(s, d, read_config={"cursor_column": "_file_modified_at", "options": _CSV})
    ).json()
    # The edit form sends only what it may change.
    alone = client.patch(
        f"/pipelines/{p['id']}",
        json={"read_config": {"cursor_column": "_file_modified_at", "options": {"file_discovery": "change_feed"}}},
    )
    assert alone.status_code == 200, alone.text
    assert alone.json()["read_config"]["options"] == {**_CSV, "file_discovery": "change_feed"}
    # The whole set, its fixed settings unchanged, is taken too.
    whole = client.patch(
        f"/pipelines/{p['id']}",
        json={"read_config": {"cursor_column": "_file_modified_at", "options": {**_CSV, "file_discovery": "listing"}}},
    )
    assert whole.status_code == 200, whole.text
    assert whole.json()["read_config"]["options"]["file_discovery"] == "listing"
    with_fixed = client.patch(
        f"/pipelines/{p['id']}",
        json={
            "read_config": {
                "cursor_column": "_file_modified_at",
                "options": {"csv_delimiter": "tab", "file_discovery": "listing"},
            }
        },
    )
    assert with_fixed.status_code == 400
    assert "file settings" in with_fixed.json()["detail"]
    unknown = client.patch(
        f"/pipelines/{p['id']}",
        json={"read_config": {"cursor_column": "_file_modified_at", "options": {"file_discovery": "psychic"}}},
    )
    assert unknown.status_code == 400
    assert "file_discovery" in unknown.json()["detail"]


def test_a_pipeline_stops_on_a_type_change_unless_set_to_rebuild(client, user):
    login(client, user)
    s, d = _connections(client)
    stops = client.post("/pipelines", json=_payload(s, d)).json()
    assert stops["type_change"] == "STOP"
    assert stops["columns_not_in_source"] == []
    rebuilds = client.post("/pipelines", json=_payload(s, d, name="p2", stream="o2", type_change="REBUILD"))
    assert rebuilds.status_code == 201
    assert rebuilds.json()["type_change"] == "REBUILD"
    bad = client.post("/pipelines", json=_payload(s, d, name="p3", stream="o3", type_change="ALTER"))
    assert bad.status_code == 400


def test_the_type_change_policy_is_a_behavior_edit(client, user, api_engine):
    # Rebuild changes destination columns, so it is edited like the write mode: not mid-run.
    login(client, user)
    p = _make(client)
    res = client.patch(f"/pipelines/{p['id']}", json={"type_change": "REBUILD"})
    assert res.status_code == 200
    assert res.json()["type_change"] == "REBUILD"
    assert client.patch(f"/pipelines/{p['id']}", json={"type_change": "SOMETIMES"}).status_code == 400
    _mark_running(api_engine, p["id"], user.tenant_id)
    blocked = client.patch(f"/pipelines/{p['id']}", json={"type_change": "STOP"})
    assert blocked.status_code == 409
    # The same value is no change, and passes.
    assert client.patch(f"/pipelines/{p['id']}", json={"type_change": "REBUILD"}).status_code == 200


def test_a_pipeline_writes_no_lineage_column_unless_it_asks_for_one(client, user):
    # #451: opt-in, each on its own.
    login(client, user)
    s, d = _connections(client)
    plain = client.post("/pipelines", json=_payload(s, d)).json()
    assert plain["lineage_columns"] == [] and plain["columns_not_written"] == []
    both = client.post(
        "/pipelines",
        json=_payload(s, d, name="p2", stream="o2", lineage_columns=["run_id", "first_seen_at"]),
    )
    assert both.status_code == 201
    # Stored in one order, whatever order they were sent in.
    assert both.json()["lineage_columns"] == ["first_seen_at", "run_id"]
    bad = client.post("/pipelines", json=_payload(s, d, name="p3", stream="o3", lineage_columns=["row_hash"]))
    assert bad.status_code == 422


def test_the_lineage_columns_are_a_behavior_edit(client, user, api_engine):
    # They change what the next run writes to the table: edited like the write mode, not mid-run.
    login(client, user)
    p = _make(client)
    res = client.patch(f"/pipelines/{p['id']}", json={"lineage_columns": ["run_id"]})
    assert res.status_code == 200
    assert res.json()["lineage_columns"] == ["run_id"]
    _mark_running(api_engine, p["id"], user.tenant_id)
    blocked = client.patch(f"/pipelines/{p['id']}", json={"lineage_columns": []})
    assert blocked.status_code == 409
    assert client.patch(f"/pipelines/{p['id']}", json={"lineage_columns": ["run_id"]}).status_code == 200


def test_pre_flight_checks_the_lineage_choice(client, user):
    login(client, user)
    s, d = _connections(client)
    body = {k: v for k, v in _payload(s, d, lineage_columns=["run_id"]).items() if k not in ("name", "stream")}
    assert client.post("/pipelines/validate", json=body).json()["valid"] is True
    body["lineage_columns"] = ["everything"]
    assert client.post("/pipelines/validate", json=body).status_code == 422


def test_a_pipeline_and_its_runs_show_what_changed_in_the_destination(client, user, api_engine):
    from datetime import datetime, timezone

    from sqlalchemy import update
    from sqlalchemy.orm import Session

    from ferryman.db.models.pipeline import Pipeline
    from ferryman.db.models.pipeline_run import PipelineRun
    from ferryman.enums import RunStatus

    login(client, user)
    p = _make(client)
    changes = [{"column": "legacy", "change": "no_longer_in_source"}]
    with Session(api_engine) as s:
        s.execute(update(Pipeline).where(Pipeline.id == uuid.UUID(p["id"])).values(columns_not_in_source=["legacy"]))
        s.add(
            PipelineRun(
                id=uuid.uuid4(),
                tenant_id=user.tenant_id,
                pipeline_id=uuid.UUID(p["id"]),
                status=RunStatus.SUCCEEDED,
                queued_at=datetime.now(timezone.utc),
                schema_changes=changes,
                source_stats={"documents": 5, "size_kb": 80},
            )
        )
        s.commit()
    assert client.get(f"/pipelines/{p['id']}").json()["columns_not_in_source"] == ["legacy"]
    (run,) = client.get(f"/pipelines/{p['id']}/runs").json()["items"]
    assert run["schema_changes"] == changes
    # And what its source said of the stream's size, as the run kept it.
    assert run["source_stats"] == {"documents": 5, "size_kb": 80}
    assert client.get(f"/runs/{run['id']}").json()["source_stats"] == {"documents": 5, "size_kb": 80}


def test_the_catalog_describes_each_type_change_policy(client, user):
    login(client, user)
    options = client.get("/catalog/options").json()
    assert [o["value"] for o in options["type_change_policies"]] == ["STOP", "REBUILD"]
    assert all(o["description"] for o in options["type_change_policies"])


# --- a connection that is both a source and a destination ---


def _both(client):
    cfg = {"host": "h", "dbname": "d", "user": "u", "password": "p"}
    return client.post(
        "/connections",
        json={
            "name": "both",
            "roles": ["source", "destination"],
            "connector": "postgres",
            "config": cfg,
        },
    ).json()["id"]


def test_a_connection_is_used_only_in_the_roles_it_has(client, user):
    login(client, user)
    s, d = _connections(client)
    r = client.post("/pipelines", json=_payload(d, s))
    assert r.status_code == 400
    assert r.json()["detail"] == "Connection 'd' is not a source"
    r = client.post("/pipelines", json=_payload(s, s))
    assert r.json()["detail"] == "Connection 's' is not a destination"


def test_a_both_connection_can_be_both_ends_of_a_pipeline(client, user):
    login(client, user)
    both = _both(client)
    r = client.post("/pipelines", json=_payload(both, both, target_config={"namespace": "warehouse"}))
    assert r.status_code == 201, r.text
    assert r.json()["reads_from"]["namespace"] == "public"
    assert r.json()["writes_to"]["namespace"] == "warehouse"


@pytest.mark.parametrize("target", [None, {"namespace": "public", "table": "orders"}])
def test_a_pipeline_never_writes_onto_the_table_it_reads(client, user, target):
    # By default the target is the source's namespace and the stream's name: on one connection,
    # the very table the pipeline reads.
    login(client, user)
    both = _both(client)
    r = client.post("/pipelines", json=_payload(both, both, target_config=target))
    assert r.status_code == 400
    assert r.json()["detail"] == ("public.orders is the table this pipeline reads. Choose another table or schema.")
    r = client.post(
        "/pipelines/validate",
        json={
            "source_connection_id": both,
            "destination_connection_id": both,
            "stream": "orders",
            "read_strategy": "FULL_LOAD",
            "write_mode": "REPLACE",
            "delete_strategy": "IGNORE",
            "primary_key_columns": ["id"],
            "target_config": target,
        },
    )
    assert r.json() == {
        "valid": False,
        "errors": [
            "public.orders is the table this pipeline reads. Choose another table or schema.",
        ],
        "data_loss": [],
    }


def test_a_pipeline_never_writes_onto_the_table_it_reads_through_another_connection(client, user):
    # #129: the check ran only when one connection was both ends.
    login(client, user)
    s, _ = _connections(client)
    same = _dest_with(client, "same-db", dbname="d")
    r = client.post("/pipelines", json=_payload(s, same))
    assert (r.status_code, r.json()["detail"]) == (
        400,
        "public.orders is the table this pipeline reads. Choose another table or schema.",
    )
    assert client.post("/pipelines", json=_payload(s, same, target_config={"table": "orders_copy"})).status_code == 201


def test_a_pipeline_without_a_row_cap_returns_none_and_no_backfill(client, user):
    login(client, user)
    body = _make(client)
    assert body["max_rows_per_run"] is None
    assert body["backfill"] is None


def test_an_incremental_pipeline_can_cap_its_rows_per_run(client, user):
    login(client, user)
    s, d = _connections(client)
    r = client.post("/pipelines", json=_payload(s, d, max_rows_per_run=1_000_000))
    assert r.status_code == 201, r.text
    assert client.get(f"/pipelines/{r.json()['id']}").json()["max_rows_per_run"] == 1_000_000


@pytest.mark.parametrize("value", [0, -1, 2**31, "1000", 10.5, True])
def test_a_row_cap_below_one_or_not_an_integer_is_refused(client, user, value):
    login(client, user)
    s, d = _connections(client)
    assert client.post("/pipelines", json=_payload(s, d, max_rows_per_run=value)).status_code == 422


def test_a_row_cap_is_refused_on_a_full_load_on_create_update_and_in_pre_flight(client, user):
    login(client, user)
    s, d = _connections(client)
    body = _payload(s, d, read_strategy="FULL_LOAD", read_config=None, max_rows_per_run=1000)
    res = client.post("/pipelines", json=body)
    assert res.status_code == 400
    assert "INCREMENTAL" in res.json()["detail"]
    check = client.post("/pipelines/validate", json=body).json()
    assert check["valid"] is False and "INCREMENTAL" in check["errors"][0]
    capped = client.post("/pipelines", json=_payload(s, d, max_rows_per_run=1000)).json()
    changed = client.patch(f"/pipelines/{capped['id']}", json={"read_strategy": "FULL_LOAD", "read_config": None})
    assert changed.status_code == 400


def test_a_row_cap_can_be_set_kept_and_cleared(client, user, api_engine):
    # Not a behavior change, as a time limit isn't: allowed during a run, and the next run reads
    # with whatever cap is set then.
    login(client, user)
    p = _make(client)
    url = f"/pipelines/{p['id']}"
    _mark_running(api_engine, p["id"], user.tenant_id)
    assert client.patch(url, json={"max_rows_per_run": 500}).json()["max_rows_per_run"] == 500
    assert client.patch(url, json={"name": "renamed"}).json()["max_rows_per_run"] == 500
    assert client.patch(url, json={"max_rows_per_run": None}).json()["max_rows_per_run"] is None


def test_a_delta_table_cant_be_read_in_capped_runs(client, user):
    login(client, user)
    s, d = _blob_connections(client)
    body = _payload(
        s,
        d,
        read_config={"cursor_column": "_file_modified_at", "options": {"file_format": "delta"}},
        max_rows_per_run=1000,
    )
    res = client.post("/pipelines", json=body)
    assert res.status_code == 400
    assert "Delta" in res.json()["detail"]


def test_a_pipeline_mid_backfill_reports_it_and_its_next_chunk(client, user, api_engine):
    from datetime import datetime, timezone

    from sqlalchemy.orm import Session

    from ferryman.db.models.pipeline import Pipeline

    login(client, user)
    s, d = _connections(client)
    p = client.post("/pipelines", json=_payload(s, d, max_rows_per_run=1000)).json()
    done = datetime(2030, 1, 1, 12, 0, tzinfo=timezone.utc)
    _add_run(
        api_engine,
        user,
        p["id"],
        "SUCCEEDED",
        done,
        done,
        checkpoint_data={
            "cursor_column": "updated_at",
            "cursor_value": "2029-12-31T00:00:00+00:00",
            "resume": {"cursor": "2029-12-31T00:00:00+00:00", "key": [1000]},
            "key_columns": ["id"],
        },
    )
    with Session(api_engine) as session:
        session.get(Pipeline, uuid.UUID(p["id"])).backfill = {"rows": 1000, "since": "2030-01-01T11:00:00+00:00"}
        session.commit()

    got = client.get(f"/pipelines/{p['id']}").json()

    assert got["backfill"] == {"rows": 1000, "since": "2030-01-01T11:00:00+00:00"}
    assert got["next_run"] == {"at": "2030-01-01T12:00:00+00:00", "attempt": 1, "kind": "continue"}


def test_the_schema_is_sampled_to_set_up_and_saved_to_edit(client, user, api_engine, mocker):
    # The wizard's schema and its create check may answer from a sample; the edit form names the
    # pipeline, and gets the columns its last run saved (a folder read from the change feed).
    from datetime import datetime, timezone

    from sqlalchemy.orm import Session

    from ferryman.connectors.base import SourceSchema
    from ferryman.db.models.pipeline_run import PipelineRun
    from ferryman.enums import DiscoveryMode

    seen = []
    fake_src = mocker.Mock()
    fake_src.declares_keys = False

    def discover(stream):
        seen.append((fake_src.discovery_mode, fake_src.discovery_position))
        return SourceSchema(stream=stream, columns={"id": "integer"}, sampled=True)

    fake_src.discover = discover

    def connected(*args, discovery_mode=None, discovery_position=None, **settings):
        fake_src.discovery_mode, fake_src.discovery_position = discovery_mode, discovery_position
        return fake_src

    mocker.patch("ferryman.api.connections._connected_source", side_effect=connected)
    _fake_dest(mocker)
    login(client, user)
    s, d = _connections(client)
    created = client.post("/pipelines", json=_payload(s, d)).json()
    discovery = {"from": "2026-10-29T10:00:00+00:00", "columns": {"id": "integer"}}
    with Session(api_engine) as session:
        session.add(
            PipelineRun(
                id=uuid.uuid4(),
                tenant_id=user.tenant_id,
                pipeline_id=uuid.UUID(created["id"]),
                status="SUCCEEDED",
                queued_at=datetime.now(timezone.utc),
                attempt=1,
                checkpoint_data={"cursor_column": "updated_at", "cursor_value": "x", "discovery": discovery},
            )
        )
        session.commit()

    wizard = client.get(f"/connections/{s}/streams/orders/schema")
    edit = client.get(f"/connections/{s}/streams/orders/schema", params={"pipeline_id": created["id"]})
    other = client.get(f"/connections/{s}/streams/items/schema", params={"pipeline_id": created["id"]})

    assert wizard.status_code == 200 and wizard.json()["sampled"] is True
    assert edit.status_code == 200
    assert seen == [(DiscoveryMode.SAMPLE, None), (DiscoveryMode.SAVED, discovery)]
    assert other.status_code == 400 and "doesn't read this stream" in other.json()["detail"]


def test_the_edit_form_gets_no_saved_columns_from_before_a_move(client, user, api_engine, mocker):
    # They were the old place's (#161): the edit form then reads the folder as a run would.
    from datetime import datetime, timedelta, timezone

    from sqlalchemy.orm import Session

    from ferryman.connectors.base import SourceSchema
    from ferryman.db.models.pipeline import Pipeline
    from ferryman.db.models.pipeline_run import PipelineRun

    seen = []
    fake_src = mocker.Mock()
    fake_src.declares_keys = False

    def discover(stream):
        seen.append(fake_src.discovery_position)
        return SourceSchema(stream=stream, columns={"id": "integer"})

    fake_src.discover = discover

    def connected(*args, discovery_mode=None, discovery_position=None, **settings):
        fake_src.discovery_mode, fake_src.discovery_position = discovery_mode, discovery_position
        return fake_src

    mocker.patch("ferryman.api.connections._connected_source", side_effect=connected)
    _fake_dest(mocker)
    login(client, user)
    s, d = _connections(client)
    created = client.post("/pipelines", json=_payload(s, d)).json()
    now = datetime.now(timezone.utc)
    with Session(api_engine) as session:
        session.add(
            PipelineRun(
                id=uuid.uuid4(),
                tenant_id=user.tenant_id,
                pipeline_id=uuid.UUID(created["id"]),
                status="SUCCEEDED",
                queued_at=now - timedelta(hours=2),
                attempt=1,
                checkpoint_data={
                    "cursor_column": "updated_at",
                    "cursor_value": "x",
                    "discovery": {"from": "2026-10-29T10:00:00+00:00", "columns": {"id": "integer"}},
                },
            )
        )
        session.get(Pipeline, uuid.UUID(created["id"])).moved_at = now - timedelta(hours=1)
        session.commit()

    r = client.get(f"/connections/{s}/streams/orders/schema", params={"pipeline_id": created["id"]})

    assert r.status_code == 200, r.text
    assert seen == [None]


def test_the_create_check_reads_the_source_from_a_sample_as_the_wizard_did(client, user, mocker):
    from ferryman.connectors.base import SourceSchema
    from ferryman.enums import DiscoveryMode

    seen = []
    fake_src = mocker.Mock()
    fake_src.declares_keys = False

    def connected(*args, discovery_mode=None, **settings):
        seen.append(discovery_mode)
        return fake_src

    fake_src.discover.return_value = SourceSchema(stream="orders", columns={"id": "integer"})
    mocker.patch("ferryman.api.pipelines._connected_source", side_effect=connected)
    mocker.patch("ferryman.api.pipelines.validate_source_stream")
    _fake_dest(mocker)
    login(client, user)
    s, d = _connections(client)
    _validate(client, s, d)
    assert seen == [DiscoveryMode.SAMPLE]


@pytest.mark.parametrize("name", ["", "   ", "x" * 256])
def test_a_pipeline_name_is_1_to_255_characters_once_trimmed(client, user, name):
    # A blank name was stored and listed as an empty link; one past 255 was a 500 on Postgres.
    login(client, user)
    s, d = _connections(client)
    assert client.post("/pipelines", json=_payload(s, d, name=name)).status_code == 422
    created = client.post("/pipelines", json=_payload(s, d, name="  orders  "))
    assert created.status_code == 201, created.text
    assert created.json()["name"] == "orders"
    assert client.patch(f"/pipelines/{created.json()['id']}", json={"name": name}).status_code == 422


def test_a_stream_longer_than_its_column_is_refused(client, user):
    login(client, user)
    s, d = _connections(client)
    assert client.post("/pipelines", json=_payload(s, d, stream="x" * 256)).status_code == 422


_CHOSEN = {"cursor_column": "updated_at", "columns": ["id", "name", "updated_at"]}


def test_a_pipeline_copies_the_columns_it_names(client, user):
    login(client, user)
    s, d = _connections(client)
    r = client.post("/pipelines", json=_payload(s, d, read_config=_CHOSEN))
    assert r.status_code == 201, r.text
    assert r.json()["read_config"] == _CHOSEN


def test_an_edit_can_change_the_columns_but_never_drop_the_key(client, user):
    login(client, user)
    s, d = _connections(client)
    p = client.post("/pipelines", json=_payload(s, d)).json()
    r = client.patch(
        f"/pipelines/{p['id']}", json={"read_config": {"cursor_column": "updated_at", "columns": ["name"]}}
    )
    assert r.status_code == 400
    assert r.json()["detail"].startswith("The primary key column id is always copied")
    r = client.patch(f"/pipelines/{p['id']}", json={"read_config": _CHOSEN})
    assert r.status_code == 200, r.text
    assert r.json()["read_config"] == _CHOSEN
    # Every column again, a column the source adds later included.
    r = client.patch(f"/pipelines/{p['id']}", json={"read_config": {"cursor_column": "updated_at"}})
    assert r.json()["read_config"] == {"cursor_column": "updated_at"}


def test_a_pipeline_reading_json_whole_copies_every_column(client, user):
    # Its one data column is the payload: leaving it out would copy only where each row came from.
    login(client, user)
    s, d = _blob_connections(client)
    options = {"file_format": "json", "json_columns": "payload"}
    chosen = {
        "cursor_column": "_file_modified_at",
        "options": options,
        "columns": ["_file", "_file_row", "_file_modified_at"],
    }
    body = _payload(s, d, read_config=chosen, primary_key_columns=["_file", "_file_row"])
    r = client.post("/pipelines", json=body)
    assert r.status_code == 400
    assert "copies every column" in r.json()["detail"]
    body["read_config"] = {"cursor_column": "_file_modified_at", "options": options}
    p = client.post("/pipelines", json=body)
    assert p.status_code == 201, p.text
    r = client.patch(
        f"/pipelines/{p.json()['id']}", json={"read_config": {k: v for k, v in chosen.items() if k != "options"}}
    )
    assert r.status_code == 400
    assert "copies every column" in r.json()["detail"]


@pytest.mark.parametrize("options", ["invalid", ["invalid"]])
def test_a_column_list_with_malformed_read_options_is_refused_not_a_500(client, user, options):
    login(client, user)
    s, d = _blob_connections(client)
    body = _payload(
        s,
        d,
        read_config={
            "cursor_column": "_file_modified_at",
            "options": options,
            "columns": ["_file", "_file_row", "_file_modified_at"],
        },
        primary_key_columns=["_file", "_file_row"],
    )
    assert client.post("/pipelines", json=body).status_code in (400, 422)
    check = client.post("/pipelines/validate", json=body)
    assert check.status_code in (200, 422) and (check.status_code == 422 or check.json()["valid"] is False)


def test_pre_flight_refuses_a_copied_column_longer_than_the_destination_allows(client, user, mocker):
    from ferryman.connectors.base import SourceSchema

    long = "customer_shipping_address_line_two_as_entered_by_the_customer_at_checkout"
    fake_src = mocker.Mock()
    fake_src.declares_keys = False
    fake_src.discover.return_value = SourceSchema(
        stream="orders",
        columns={"id": "integer", "updated_at": "timestamptz", long: "text"},
        not_null={"id"},
        primary_key=["id"],
    )
    mocker.patch("ferryman.api.pipelines._connected_source", return_value=fake_src)
    login(client, user)
    s, d = _connections(client)
    body = {k: v for k, v in _payload(s, d).items() if k != "name"}
    errors = client.post("/pipelines/validate", json=body).json()["errors"]
    assert [e for e in errors if "is 73 bytes; postgres allows 63" in e], errors
    # Left out, it is no problem.
    body["read_config"] = {"cursor_column": "updated_at", "columns": ["id", "updated_at"]}
    errors = client.post("/pipelines/validate", json=body).json()["errors"]
    assert not [e for e in errors if "bytes" in e], errors


def test_pre_flight_refuses_a_column_the_source_does_not_have(client, user, mocker):
    from ferryman.connectors.base import SourceSchema

    fake_src = mocker.Mock()
    fake_src.declares_keys = False
    fake_src.discover.return_value = SourceSchema(
        stream="orders",
        columns={"id": "integer", "updated_at": "timestamptz"},
        not_null={"id"},
        primary_key=["id"],
    )
    mocker.patch("ferryman.api.pipelines._connected_source", return_value=fake_src)
    login(client, user)
    s, d = _connections(client)
    body = {k: v for k, v in _payload(s, d, read_config=_CHOSEN).items() if k != "name"}
    r = client.post("/pipelines/validate", json=body).json()
    assert r["valid"] is False
    assert "orders has no column name" in r["errors"]
    body["read_config"] = {"cursor_column": "updated_at", "columns": ["id", "updated_at"]}
    errors = client.post("/pipelines/validate", json=body).json()["errors"]
    assert not [e for e in errors if "has no column" in e], errors


@pytest.mark.parametrize(
    "over, refusal",
    [
        ({"type_change": "BOGUS"}, "Invalid value: 'BOGUS' is not STOP or REBUILD"),
        ({"type_change": 5}, None),
        ({"stream": " "}, "stream is required"),
        ({"run_timeout_seconds": 5}, None),
    ],
)
def test_preflight_refuses_what_create_refuses(client, user, over, refusal):
    # #271: fields added to create since #134 (type_change, run_timeout_seconds) weren't in
    # pre-flight's model, which ignored them, and a blank stream went on to connect.
    # refusal None: refused by the request model, at both.
    login(client, user)
    s, d = _connections(client)
    body = _payload(s, d, **over)

    created = client.post("/pipelines", json=body)
    checked = client.post("/pipelines/validate", json={k: v for k, v in body.items() if k != "name"})

    if refusal is None:
        assert (created.status_code, checked.status_code) == (422, 422)
    else:
        assert (created.status_code, created.json()["detail"]) == (400, refusal)
        assert checked.json() == {"valid": False, "errors": [refusal], "data_loss": []}


def test_preflight_takes_every_field_create_checks():
    from ferryman.api.schemas import PipelineCreate, PipelineValidateRequest

    # A name clash is the database's to find, and a description is checked by its model alone. An
    # acknowledgement of data loss is what pre-flight answered, accepted: create saves it unchecked.
    assert set(PipelineCreate.model_fields) - set(PipelineValidateRequest.model_fields) == {
        "name",
        "description",
        "acknowledged_data_loss",
    }


def test_each_pipeline_s_latest_run_is_its_own_and_a_tie_goes_to_the_higher_id(client, user, api_engine):
    # #273: read by one probe per pipeline, in the (queued_at, id) order every other reader uses.
    from datetime import datetime, timedelta, timezone

    from sqlalchemy.orm import Session

    from ferryman.db.models.pipeline_run import PipelineRun
    from ferryman.enums import RunStatus

    login(client, user)
    s, d = _connections(client)
    a = client.post("/pipelines", json=_payload(s, d, name="a", stream="a_t")).json()
    b = client.post("/pipelines", json=_payload(s, d, name="b", stream="b_t")).json()
    now = datetime.now(timezone.utc)
    low, high = sorted((uuid.uuid4(), uuid.uuid4()))
    with Session(api_engine) as session:
        session.add_all(
            [
                PipelineRun(
                    id=high,
                    tenant_id=user.tenant_id,
                    pipeline_id=uuid.UUID(a["id"]),
                    status=RunStatus.SUCCEEDED,
                    attempt=1,
                    queued_at=now,
                ),
                PipelineRun(
                    id=low,
                    tenant_id=user.tenant_id,
                    pipeline_id=uuid.UUID(a["id"]),
                    status=RunStatus.FAILED,
                    attempt=1,
                    queued_at=now,
                ),
                PipelineRun(
                    id=uuid.uuid4(),
                    tenant_id=user.tenant_id,
                    pipeline_id=uuid.UUID(b["id"]),
                    status=RunStatus.CANCELED,
                    attempt=1,
                    queued_at=now - timedelta(days=40),
                ),
            ]
        )
        session.commit()

    listed = {p["name"]: p["last_run"] for p in client.get("/pipelines").json()}
    flow = {p["name"]: p["last_run"] for p in client.get("/flow").json()["pipelines"]}

    assert listed["a"]["id"] == str(high) and listed["b"]["status"] == "CANCELED"
    assert flow == listed
    assert client.get(f"/pipelines/{a['id']}").json()["last_run"]["id"] == str(high)


SEVEN_DIGITS = {
    "column": "at",
    "kind": "FRACTION_CUT",
    "from": "timestamp(7) without time zone",
    "to": "timestamp without time zone",
    "key": False,
}


def _lossy_source(mocker, columns):
    from ferryman.connectors.base import SourceSchema

    fake = mocker.Mock()
    fake.declares_keys = False
    fake.discover.return_value = SourceSchema(stream="orders", columns=columns, primary_key=["id"], not_null={"id"})
    fake.has_unique_key.return_value = True
    fake.cdc_prerequisite_problems.return_value = []
    fake.row_cap_problem.return_value = None
    mocker.patch("ferryman.api.pipelines._connected_source", return_value=fake)
    mocker.patch("ferryman.api.pipelines._destination_problem", return_value=None)
    return fake


def test_preflight_names_what_the_destination_holds_less_of(client, user, mocker):
    # #264: a time's seventh digit, which a Postgres destination cuts to six.
    _lossy_source(mocker, {"id": "integer", "at": "timestamp(7) without time zone", "updated_at": "timestamp"})
    login(client, user)
    s, d = _connections(client)
    body = {k: v for k, v in _payload(s, d).items() if k not in ("name", "schedule_config")}
    answer = client.post("/pipelines/validate", json=body).json()
    assert answer == {"valid": True, "errors": [], "data_loss": [SEVEN_DIGITS]}
    # Only the copied columns: one left out loses nothing.
    left_out = client.post(
        "/pipelines/validate",
        json={**body, "read_config": {"cursor_column": "updated_at", "columns": ["id", "updated_at"]}},
    ).json()
    assert left_out["data_loss"] == []


def test_create_saves_who_accepted_the_data_loss_and_audits_it(client, user):
    login(client, user)
    s, d = _connections(client)
    created = client.post("/pipelines", json=_payload(s, d, acknowledged_data_loss=[SEVEN_DIGITS])).json()
    [accepted] = created["data_loss_acknowledged"]
    assert {k: accepted[k] for k in SEVEN_DIGITS} == SEVEN_DIGITS
    assert accepted["by"] == user.email and accepted["at"]
    assert created["data_loss_unacknowledged"] == []
    event = client.get("/audit", params={"action": "pipeline.create"}).json()["items"][0]
    assert event["detail"] == {"data_loss": [{"column": "at", "kind": "FRACTION_CUT", "key": False}]}


def test_create_refuses_a_data_loss_of_no_kind(client, user):
    login(client, user)
    s, d = _connections(client)
    bad = client.post("/pipelines", json=_payload(s, d, acknowledged_data_loss=[{**SEVEN_DIGITS, "kind": "LOST"}]))
    assert bad.status_code == 422


def _found(api_engine, pipeline_id, losses):
    from sqlalchemy.orm import Session

    from ferryman.db.models.pipeline import Pipeline

    with Session(api_engine) as s:
        s.get(Pipeline, uuid.UUID(pipeline_id)).data_loss_unacknowledged = losses
        s.commit()


def test_acknowledging_accepts_exactly_what_the_run_found(client, user, api_engine):
    login(client, user)
    s, d = _connections(client)
    created = client.post("/pipelines", json=_payload(s, d)).json()
    url = f"/pipelines/{created['id']}/data-loss/acknowledge"
    assert client.post(url, json={"losses": [SEVEN_DIGITS]}).status_code == 409  # nothing waiting

    key = {**SEVEN_DIGITS, "key": True}
    _found(api_engine, created["id"], [key])
    # What the caller saw is not what the run found (the column has since joined the key).
    stale = client.post(url, json={"losses": [SEVEN_DIGITS]})
    assert stale.status_code == 409 and "look at the pipeline again" in stale.json()["detail"]

    done = client.post(url, json={"losses": [key]})
    assert done.status_code == 200, done.text
    assert done.json()["data_loss_unacknowledged"] == []
    [accepted] = done.json()["data_loss_acknowledged"]
    assert accepted["key"] is True and accepted["by"] == user.email
    event = client.get("/audit", params={"action": "pipeline.acknowledge_data_loss"}).json()["items"][0]
    assert event["detail"] == {"data_loss": [{"column": "at", "kind": "FRACTION_CUT", "key": True}]}


def test_an_edit_saves_who_accepted_the_data_loss_and_audits_it(client, user, api_engine):
    login(client, user)
    s, d = _connections(client)
    created = client.post("/pipelines", json=_payload(s, d)).json()
    key = {**SEVEN_DIGITS, "key": True}
    _found(api_engine, created["id"], [SEVEN_DIGITS, key])

    edited = client.patch(f"/pipelines/{created['id']}", json={"acknowledged_data_loss": [SEVEN_DIGITS]})
    assert edited.status_code == 200, edited.text
    [accepted] = edited.json()["data_loss_acknowledged"]
    assert {k: accepted[k] for k in SEVEN_DIGITS} == SEVEN_DIGITS
    assert accepted["by"] == user.email and accepted["at"]
    # What a run found and this edit named is no longer waiting; the rest still is.
    assert edited.json()["data_loss_unacknowledged"] == [key]
    event = client.get("/audit", params={"action": "pipeline.update"}).json()["items"][0]
    assert event["detail"] == {
        "fields": ["acknowledged_data_loss"],
        "data_loss": [{"column": "at", "kind": "FRACTION_CUT", "key": False}],
    }

    # Sent again, it keeps its first record and the event names no loss.
    again = client.patch(f"/pipelines/{created['id']}", json={"acknowledged_data_loss": [SEVEN_DIGITS]})
    assert again.json()["data_loss_acknowledged"] == edited.json()["data_loss_acknowledged"]
    event = client.get("/audit", params={"action": "pipeline.update"}).json()["items"][0]
    assert event["detail"] == {"fields": ["acknowledged_data_loss"]}


def test_an_edit_refuses_a_data_loss_of_no_kind(client, user):
    login(client, user)
    s, d = _connections(client)
    created = client.post("/pipelines", json=_payload(s, d)).json()
    bad = client.patch(
        f"/pipelines/{created['id']}", json={"acknowledged_data_loss": [{**SEVEN_DIGITS, "kind": "LOST"}]}
    )
    assert bad.status_code == 422


def _sla_since(api_engine, pipeline_id):
    from sqlalchemy.orm import Session

    from ferryman.db.models.pipeline import Pipeline

    with Session(api_engine) as s:
        return s.get(Pipeline, uuid.UUID(pipeline_id)).sla_since


def test_the_sla_counts_from_a_resume_an_enable_and_a_switch_to_sla_driven(client, user, api_engine):
    # #252: time paused, disabled or on another schedule isn't lateness.
    login(client, user)
    s, d = _connections(client)
    created = client.post("/pipelines", json=_payload(s, d)).json()
    pid = created["id"]
    assert _sla_since(api_engine, pid) is None
    client.patch(f"/pipelines/{pid}", json={"schedule_type": "SLA_DRIVEN", "schedule_config": {"sla_seconds": 3600}})
    switched = _sla_since(api_engine, pid)
    assert switched is not None
    client.patch(f"/pipelines/{pid}", json={"name": "renamed"})
    assert _sla_since(api_engine, pid) == switched  # still SLA_DRIVEN: nothing begins
    client.post(f"/pipelines/{pid}/resume")
    assert _sla_since(api_engine, pid) == switched  # already active
    client.post(f"/pipelines/{pid}/pause")
    client.post(f"/pipelines/{pid}/resume")
    resumed = _sla_since(api_engine, pid)
    assert resumed > switched
    client.post(f"/pipelines/{pid}/disable")
    client.post(f"/pipelines/{pid}/enable")
    assert _sla_since(api_engine, pid) > resumed


def _preflight_without_connecting(mocker):
    mocker.patch("ferryman.api.pipelines._source_stream_problem", return_value=(None, []))
    mocker.patch("ferryman.api.pipelines._destination_problem", return_value=None)


def test_pre_flight_of_an_existing_pipeline_does_not_refuse_it_its_own_table(client, user, mocker):
    # #425: an edit could not be pre-flighted, since the table it writes is "already written" by itself.
    _preflight_without_connecting(mocker)
    login(client, user)
    s, d = _connections(client)
    made = client.post("/pipelines", json=_payload(s, d, name="a")).json()
    body = {k: v for k, v in _payload(s, d).items() if k != "name"}

    assert client.post("/pipelines/validate", json=body).json()["errors"] == [
        "public.orders is already written by: a. Choose another table or schema."
    ]
    own = client.post("/pipelines/validate", json={**body, "pipeline_id": made["id"], "max_retries": 5})
    assert own.json() == {"valid": True, "errors": [], "data_loss": []}


def test_pre_flight_of_an_existing_pipeline_still_refuses_another_s_table(client, user, mocker):
    _preflight_without_connecting(mocker)
    login(client, user)
    s, d = _connections(client)
    client.post("/pipelines", json=_payload(s, d, name="a"))
    other = client.post("/pipelines", json=_payload(s, d, name="b", stream="refunds")).json()
    body = {k: v for k, v in _payload(s, d).items() if k != "name"}

    r = client.post("/pipelines/validate", json={**body, "pipeline_id": other["id"]})
    assert r.json()["errors"] == ["public.orders is already written by: a. Choose another table or schema."]


def test_pre_flight_of_a_pipeline_that_is_not_there_is_404(client, user):
    login(client, user)
    s, d = _connections(client)
    body = {k: v for k, v in _payload(s, d).items() if k != "name"}
    r = client.post("/pipelines/validate", json={**body, "pipeline_id": str(uuid.uuid4())})
    assert r.status_code == 404


def test_a_delete_refused_after_its_table_was_dropped_restarts_from_the_beginning(client, user, api_engine, mocker):
    # The watermark kept is past every row the dropped table held: only later rows came back.
    dest = _fake_dest(mocker)
    login(client, user)
    s, d = _connections(client)
    body = _payload(s, d) | {"read_strategy": "INCREMENTAL", "read_config": {"cursor_column": "updated_at"}}
    created = client.post("/pipelines", json=body).json()
    url = f"/pipelines/{created['id']}"
    dest.drop_staging_table.side_effect = lambda staging: _run_row(
        api_engine, uuid.UUID(created["id"]), user.tenant_id, "CLAIMED", claimed=True
    )

    assert client.delete(f"{url}?drop_destination_table=true").status_code == 409
    restart = client.get(url).json()["restart"]
    assert (restart["from"], restart["because"]) == ("start", "table")
    r = client.delete(f"{url}/restart")
    assert r.status_code == 409 and "may have dropped its destination table" in r.json()["detail"]


def test_a_delete_refused_before_it_drops_anything_sets_no_restart(client, user, api_engine, mocker):
    _fake_dest(mocker)
    login(client, user)
    s, d = _connections(client)
    created = client.post("/pipelines", json=_payload(s, d)).json()
    mocker.patch("ferryman.api.pipelines._connected_destination", side_effect=RuntimeError("unreachable"))
    assert client.delete(f"/pipelines/{created['id']}?drop_destination_table=true").status_code == 502
    assert client.get(f"/pipelines/{created['id']}").json()["restart"] is None


def test_a_run_that_clears_the_restart_before_the_table_is_dropped_does_not_lose_it(client, user, api_engine, mocker):
    # Enabled during the destination work, the pipeline can run and succeed before the drop lands.
    from sqlalchemy.orm import Session

    from ferryman.db.models.pipeline import Pipeline

    dest = _fake_dest(mocker)
    login(client, user)
    s, d = _connections(client)
    body = _payload(s, d) | {"read_strategy": "INCREMENTAL", "read_config": {"cursor_column": "updated_at"}}
    created = client.post("/pipelines", json=body).json()
    url = f"/pipelines/{created['id']}"

    def enabled_and_run(table):
        assert client.post(f"{url}/enable").status_code == 200
        with Session(api_engine) as db:
            row = db.get(Pipeline, uuid.UUID(created["id"]))
            assert row.restart_id is not None
            row.restart_from = row.restart_id = None
            db.commit()

    dest.drop_final_table.side_effect = enabled_and_run
    assert client.delete(f"{url}?drop_destination_table=true").status_code == 409
    left = client.get(url).json()
    assert (left["status"], left["restart"]["because"]) == ("ACTIVE", "table")
