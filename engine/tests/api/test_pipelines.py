import uuid


def _login(client, user):
    client.post("/auth/login", json={"email": user.email, "password": user.password})


def _connections(client):
    cfg = {"host": "h", "dbname": "d", "user": "u", "password": "p"}
    s = client.post(
        "/connections",
        json={"name": "s", "role": "source", "connector": "postgres", "config": cfg},
    ).json()
    d = client.post(
        "/connections",
        json={"name": "d", "role": "destination", "connector": "postgres", "config": cfg},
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
    _login(client, user)
    s, d = _connections(client)
    r = client.post("/pipelines", json=_payload(s, d))
    assert r.status_code == 201, r.text
    body = r.json()
    assert body["read_strategy"] == "INCREMENTAL"
    assert body["status"] == "ACTIVE"
    assert any(p["id"] == body["id"] for p in client.get("/pipelines").json())
    assert client.get(f"/pipelines/{body['id']}").json()["name"] == "p1"


def test_create_pipeline_rejects_invalid_matrix(client, user):
    _login(client, user)
    s, d = _connections(client)
    # INCREMENTAL + REPLACE is invalid (REPLACE requires FULL_LOAD)
    r = client.post("/pipelines", json=_payload(s, d, write_mode="REPLACE"))
    assert r.status_code == 400
    assert "FULL_LOAD" in r.text


def test_create_pipeline_unknown_connection(client, user):
    _login(client, user)
    s, d = _connections(client)
    r = client.post("/pipelines", json=_payload(str(uuid.uuid4()), d))
    assert r.status_code == 400


def test_validate_endpoint(client, user):
    _login(client, user)
    s, d = _connections(client)
    base = {
        "source_connection_id": s, "destination_connection_id": d,
        "read_strategy": "FULL_LOAD", "write_mode": "MERGE",
        "delete_strategy": "IGNORE", "primary_key_columns": ["id"],
    }
    assert client.post("/pipelines/validate", json=base).json() == {"valid": True, "errors": []}

    bad = client.post("/pipelines/validate", json={**base, "primary_key_columns": []}).json()
    assert bad["valid"] is False
    assert bad["errors"]


def test_delete_pipeline(client, user):
    _login(client, user)
    s, d = _connections(client)
    created = client.post("/pipelines", json=_payload(s, d)).json()
    assert client.delete(f"/pipelines/{created['id']}").status_code == 204
    assert client.get(f"/pipelines/{created['id']}").status_code == 404


def test_pause_and_resume_require_auth(client):
    pid = uuid.uuid4()
    assert client.post(f"/pipelines/{pid}/pause").status_code == 401
    assert client.post(f"/pipelines/{pid}/resume").status_code == 401


def test_pause_then_resume_toggles_status(client, user):
    _login(client, user)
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
    _login(client, user)
    s, d = _connections(client)
    created = client.post("/pipelines", json=_payload(s, d)).json()
    client.post(f"/pipelines/{created['id']}/pause")
    again = client.post(f"/pipelines/{created['id']}/pause")
    assert again.status_code == 200
    assert again.json()["status"] == "PAUSED"


def test_pause_unknown_pipeline_404(client, user):
    _login(client, user)
    assert client.post(f"/pipelines/{uuid.uuid4()}/pause").status_code == 404
    assert client.post(f"/pipelines/{uuid.uuid4()}/resume").status_code == 404


def _make(client):
    s, d = _connections(client)
    return client.post("/pipelines", json=_payload(s, d)).json()


def test_update_requires_auth(client):
    assert client.patch(f"/pipelines/{uuid.uuid4()}", json={"name": "x"}).status_code == 401


def test_update_applies_only_sent_fields(client, user):
    _login(client, user)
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


def test_update_can_change_behaviour(client, user):
    _login(client, user)
    p = _make(client)
    res = client.patch(
        f"/pipelines/{p['id']}",
        json={"read_strategy": "FULL_LOAD", "write_mode": "REPLACE", "read_config": None},
    )
    assert res.status_code == 200
    assert res.json()["read_strategy"] == "FULL_LOAD"
    assert res.json()["write_mode"] == "REPLACE"


def test_update_rejects_matrix_violation(client, user):
    _login(client, user)
    p = _make(client)
    # REPLACE requires FULL_LOAD; the pipeline is INCREMENTAL.
    res = client.patch(f"/pipelines/{p['id']}", json={"write_mode": "REPLACE"})
    assert res.status_code == 400
    assert res.json()["detail"]


def test_update_incremental_requires_cursor(client, user):
    _login(client, user)
    p = _make(client)
    res = client.patch(f"/pipelines/{p['id']}", json={"read_config": None})
    assert res.status_code == 400
    assert "cursor_column" in res.json()["detail"]


def test_update_rejects_empty_primary_key(client, user):
    _login(client, user)
    p = _make(client)
    assert client.patch(f"/pipelines/{p['id']}", json={"primary_key_columns": []}).status_code == 400


def test_update_ignores_locked_route_fields(client, user):
    _login(client, user)
    p = _make(client)
    res = client.patch(f"/pipelines/{p['id']}", json={"stream": "somewhere_else"})
    assert res.status_code == 200
    assert res.json()["stream"] == "orders"


def test_update_duplicate_name_conflicts(client, user):
    _login(client, user)
    s, d = _connections(client)
    client.post("/pipelines", json=_payload(s, d, name="first"))
    second = client.post("/pipelines", json=_payload(s, d, name="second")).json()
    assert client.patch(f"/pipelines/{second['id']}", json={"name": "first"}).status_code == 409


def test_update_unknown_pipeline_404(client, user):
    _login(client, user)
    assert client.patch(f"/pipelines/{uuid.uuid4()}", json={"name": "x"}).status_code == 404


def _mark_running(api_engine, pipeline_id, tenant_id):
    from datetime import datetime, timezone
    from sqlalchemy.orm import Session
    from dataroute.db.models.pipeline_run import PipelineRun
    from dataroute.enums import RunStatus

    with Session(api_engine) as s:
        s.add(PipelineRun(
            id=uuid.uuid4(), tenant_id=tenant_id, pipeline_id=uuid.UUID(pipeline_id),
            status=RunStatus.RUNNING, queued_at=datetime.now(timezone.utc),
        ))
        s.commit()


def test_behaviour_edit_blocked_during_active_run(client, user, api_engine):
    _login(client, user)
    p = _make(client)
    _mark_running(api_engine, p["id"], user.tenant_id)

    res = client.patch(f"/pipelines/{p['id']}", json={"write_mode": "APPEND"})
    assert res.status_code == 409
    assert "in progress" in res.json()["detail"]


def test_name_and_schedule_edit_allowed_during_active_run(client, user, api_engine):
    _login(client, user)
    p = _make(client)
    _mark_running(api_engine, p["id"], user.tenant_id)

    res = client.patch(
        f"/pipelines/{p['id']}",
        json={"name": "renamed mid-run", "schedule_config": {"interval_seconds": 60}},
    )
    assert res.status_code == 200
    assert res.json()["name"] == "renamed mid-run"


def test_noop_behaviour_patch_allowed_during_active_run(client, user, api_engine):
    _login(client, user)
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
    _login(client, user)
    p = _make(client)
    assert p["status"] == "ACTIVE"

    disabled = client.post(f"/pipelines/{p['id']}/disable")
    assert disabled.status_code == 200
    assert disabled.json()["status"] == "DISABLED"

    enabled = client.post(f"/pipelines/{p['id']}/enable")
    assert enabled.status_code == 200
    assert enabled.json()["status"] == "ACTIVE"


def test_disable_from_paused_and_enable_returns_to_active(client, user):
    _login(client, user)
    p = _make(client)
    client.post(f"/pipelines/{p['id']}/pause")

    assert client.post(f"/pipelines/{p['id']}/disable").json()["status"] == "DISABLED"
    # Enable always lands on ACTIVE — it does not restore the previous PAUSED state.
    assert client.post(f"/pipelines/{p['id']}/enable").json()["status"] == "ACTIVE"


def test_disable_is_idempotent(client, user):
    _login(client, user)
    p = _make(client)
    client.post(f"/pipelines/{p['id']}/disable")
    again = client.post(f"/pipelines/{p['id']}/disable")
    assert again.status_code == 200
    assert again.json()["status"] == "DISABLED"


def test_disable_unknown_pipeline_404(client, user):
    _login(client, user)
    assert client.post(f"/pipelines/{uuid.uuid4()}/disable").status_code == 404
    assert client.post(f"/pipelines/{uuid.uuid4()}/enable").status_code == 404


def _run_row(api_engine, pipeline_id, tenant_id, status, claimed=False):
    import uuid as _uuid
    from datetime import datetime, timezone
    from sqlalchemy.orm import Session
    from dataroute.db.models.pipeline_run import PipelineRun
    from dataroute.db.models.run_claim import RunClaim

    with Session(api_engine) as s:
        run = PipelineRun(
            id=_uuid.uuid4(), tenant_id=tenant_id, pipeline_id=pipeline_id,
            status=status, queued_at=datetime.now(timezone.utc), attempt=1,
        )
        s.add(run)
        s.flush()
        if claimed:
            s.add(RunClaim(run_id=run.id, worker_id="w1"))
        s.commit()
        return run.id


def test_delete_pipeline_with_runs_removes_history(client, user, api_engine):
    from sqlalchemy import select
    from sqlalchemy.orm import Session
    from dataroute.db.models.pipeline_run import PipelineRun
    from dataroute.db.models.run_claim import RunClaim

    _login(client, user)
    s, d = _connections(client)
    created = client.post("/pipelines", json=_payload(s, d)).json()
    pid = uuid.UUID(created["id"])
    run_id = _run_row(api_engine, pid, user.tenant_id, "SUCCEEDED", claimed=True)

    assert client.delete(f"/pipelines/{created['id']}").status_code == 204
    assert client.get(f"/pipelines/{created['id']}").status_code == 404

    with Session(api_engine) as sess:
        assert sess.scalars(
            select(PipelineRun).where(PipelineRun.pipeline_id == pid)
        ).all() == []
        assert sess.scalars(select(RunClaim).where(RunClaim.run_id == run_id)).all() == []
