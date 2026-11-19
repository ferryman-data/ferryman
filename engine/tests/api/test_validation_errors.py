from tests.api.conftest import login


def test_a_validation_error_does_not_echo_the_request(client, user):
    # L-12: FastAPI's default 422 returns each error's `input`, so a malformed connection
    # create sent the plaintext password back (into proxy and APM logs).
    login(client, user)
    r = client.post(
        "/connections",
        json={
            "name": ["not a string"],
            "roles": ["source"],
            "connector": "postgres",
            "config": {"host": "h", "password": "PLAINTEXT-SECRET"},
        },
    )
    assert r.status_code == 422
    assert "PLAINTEXT-SECRET" not in r.text
    assert "not a string" not in r.text
    assert r.json()["detail"][0]["loc"] == ["body", "name"]
    assert r.json()["detail"][0]["msg"]


def test_a_password_that_is_too_short_is_not_echoed(client, user):
    login(client, user)
    r = client.post("/users", json={"email": "a@b.co", "password": "tiny-pw"})
    assert r.status_code == 422
    assert "tiny-pw" not in r.text


_HUGE = "99999999999999999999"


def test_an_offset_past_every_page_is_an_empty_page_on_every_paged_list(client, user):
    # #269: offset was clamped only from below, and one past bigint was a 500 from the database.
    # Clamped like the rest of the paging, not refused.
    login(client, user)
    for path in ("/runs", "/audit", "/alerts/deliveries"):
        r = client.get(f"{path}?offset={_HUGE}")
        assert (r.status_code, r.json()["items"]) == (200, []), path


def _pair(client):
    cfg = {"host": "h", "dbname": "d", "user": "u", "password": "p"}
    s = client.post("/connections", json={"name": "s", "roles": ["source"], "connector": "postgres", "config": cfg})
    d = client.post(
        "/connections",
        json={
            "name": "d",
            "roles": ["destination"],
            "connector": "postgres",
            "config": {**cfg, "dbname": "dw"},
        },
    )
    return s.json()["id"], d.json()["id"]


def _pipeline(s, d, **over):
    return {
        "name": "p",
        "source_connection_id": s,
        "destination_connection_id": d,
        "stream": "orders",
        "read_strategy": "FULL_LOAD",
        "write_mode": "MERGE",
        "delete_strategy": "IGNORE",
        "primary_key_columns": ["id"],
        "schedule_type": "MANUAL",
        **over,
    }


def test_a_pipeline_s_names_are_checked_before_they_are_stored(client, user):
    # #269: each of these was a 201 on SQLite; a NUL is a 500 on Postgres, whose driver refuses it.
    login(client, user)
    s, d = _pair(client)
    refused = [
        {"primary_key_columns": [""]},
        {"primary_key_columns": [" "]},
        {"primary_key_columns": ["k" * 256]},
        {"primary_key_columns": ["a\u0000b"]},
        {"stream": "a\u0000b"},
        {"name": "a\u0000b"},
        {"description": "a\u0000b"},
        {"description": "d" * 2001},
    ]
    for over in refused:
        body = _pipeline(s, d, **over)
        assert client.post("/pipelines", json=body).status_code == 422, over
        checked = client.post(
            "/pipelines/validate", json={k: v for k, v in body.items() if k not in ("name", "description")}
        )
        if set(over) - {"name", "description"}:
            assert checked.status_code == 422, over
    assert client.get("/pipelines").json() == []

    # A name the source may really have is kept as sent: a space is part of it.
    kept = client.post("/pipelines", json=_pipeline(s, d, primary_key_columns=[" id"], description="d" * 2000))
    assert (kept.status_code, kept.json()["primary_key_columns"]) == (201, [" id"])
    assert client.patch(f"/pipelines/{kept.json()['id']}", json={"primary_key_columns": [""]}).status_code == 422
    assert client.patch(f"/pipelines/{kept.json()['id']}", json={"description": "d" * 2001}).status_code == 422


def test_a_cursor_column_is_a_column_s_name(client, user):
    # #269: only tested for truth, so 5 and ["a"] were stored as the cursor.
    login(client, user)
    s, d = _pair(client)
    message = "read_config.cursor_column must be a column's name"
    for cursor in (5, ["a"], " ", "a\u0000b", "c" * 256):
        body = _pipeline(s, d, read_strategy="INCREMENTAL", read_config={"cursor_column": cursor})
        r = client.post("/pipelines", json=body)
        assert (r.status_code, r.json()["detail"]) == (400, message), cursor
        checked = client.post("/pipelines/validate", json={k: v for k, v in body.items() if k != "name"})
        assert checked.json() == {"valid": False, "errors": [message], "data_loss": []}, cursor
    made = client.post(
        "/pipelines", json=_pipeline(s, d, read_strategy="INCREMENTAL", read_config={"cursor_column": "at"})
    )
    assert made.status_code == 201
    r = client.patch(f"/pipelines/{made.json()['id']}", json={"read_config": {"cursor_column": 5}})
    assert (r.status_code, r.json()["detail"]) == (400, message)


def test_a_namespace_is_bounded_before_anything_connects(client, user):
    # #269: a new namespace's name was a bare string: empty, 100,000 characters and control
    # characters all reached the connect, and the long one came back whole in the 400.
    login(client, user)
    _, d = _pair(client)
    for name in ("", " ", "n" * 256, "a\u0000b", "a\nb"):
        r = client.post(f"/connections/{d}/namespaces", json={"name": name})
        assert r.status_code == 422, name
        assert len(r.text) < 1000
    long = "n" * 256
    for path in (
        f"/connections/{d}/streams?namespace={long}",
        f"/connections/{d}/stream-folders?namespace={long}",
        f"/connections/{d}/streams/orders/schema?namespace={long}",
        f"/connections/{d}/tables?namespace={long}",
        f"/connections/{d}/table?namespace={long}&name=t",
        f"/connections/{d}/table?namespace=public&name={'t' * 1025}",
    ):
        assert client.get(path).status_code == 422, path
