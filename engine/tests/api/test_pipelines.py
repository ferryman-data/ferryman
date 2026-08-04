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
