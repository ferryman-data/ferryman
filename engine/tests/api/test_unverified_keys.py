import psycopg2
from tests.api.conftest import login

# A key the source can't prove unique (#580, #581): who may accept it, what the acceptance
# covers, and what the schema answer tells the wizard.
NO_KEY = "NO_SOURCE_KEY"
REPLACES = "REPLACES_SOURCE_KEY"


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
    return {
        "name": "p1",
        "source_connection_id": s,
        "destination_connection_id": d,
        "stream": "orders",
        "read_strategy": "FULL_LOAD",
        "write_mode": "MERGE",
        "delete_strategy": "IGNORE",
        "primary_key_columns": ["region", "number"],
        "schedule_type": "MANUAL",
        "schedule_config": {},
    } | over


def _as_member(client, user, member):
    # An admin makes the connections (a member can't), then the member signs in.
    login(client, user)
    pair = _connections(client)
    client.post("/auth/logout")
    login(client, member)
    return pair


def test_create_records_who_accepted_the_key_and_audits_it(client, user):
    login(client, user)
    s, d = _connections(client)
    created = client.post("/pipelines", json=_payload(s, d, accept_unverified_key=REPLACES))
    assert created.status_code == 201, created.text
    accepted = created.json()["unverified_key"]
    assert accepted["kind"] == REPLACES
    assert accepted["columns"] == ["region", "number"]
    assert accepted["by"] == user.email and accepted["at"]
    event = client.get("/audit", params={"action": "pipeline.create"}).json()["items"][0]
    assert event["detail"] == {"unverified_key": {"kind": REPLACES, "columns": ["region", "number"]}}


def test_a_pipeline_made_without_an_acceptance_has_none(client, user):
    login(client, user)
    s, d = _connections(client)
    created = client.post("/pipelines", json=_payload(s, d)).json()
    assert created["unverified_key"] is None
    assert client.get("/audit", params={"action": "pipeline.create"}).json()["items"][0]["detail"] in (None, {})


def test_a_member_accepts_a_key_where_the_source_has_none(client, user, member):
    s, d = _as_member(client, user, member)
    created = client.post("/pipelines", json=_payload(s, d, accept_unverified_key=NO_KEY))
    assert created.status_code == 201, created.text
    assert created.json()["unverified_key"]["by"] == member.email


def test_a_member_cannot_set_a_source_key_aside(client, user, member):
    s, d = _as_member(client, user, member)
    body = _payload(s, d, accept_unverified_key=REPLACES)
    refused = client.post("/pipelines", json=body)
    assert refused.status_code == 403
    assert "pipelines:override_key" in refused.json()["detail"]
    assert client.post("/pipelines/validate", json=body).status_code == 403
    assert client.get("/pipelines").json() == []


def test_an_unknown_kind_of_acceptance_is_refused(client, user):
    login(client, user)
    s, d = _connections(client)
    assert client.post("/pipelines", json=_payload(s, d, accept_unverified_key="YES")).status_code == 422


def test_a_change_read_takes_no_unverified_key(client, user):
    login(client, user)
    s, d = _connections(client)
    refused = client.post("/pipelines", json=_payload(s, d, read_strategy="CDC", accept_unverified_key=NO_KEY))
    assert refused.status_code == 400
    assert "needs a key the source table declares" in refused.json()["detail"]


def test_a_capped_read_takes_no_unverified_key(client, user):
    # Two rows sharing (cursor, key) could fall either side of a run's end: the next run carries
    # on strictly after that pair and would never read the second.
    login(client, user)
    s, d = _connections(client)
    capped = _payload(
        s,
        d,
        read_strategy="INCREMENTAL",
        read_config={"cursor_column": "updated_at"},
        max_rows_per_run=1000,
        accept_unverified_key=NO_KEY,
    )
    refused = client.post("/pipelines", json=capped)
    assert refused.status_code == 400
    assert "Rows per run needs a key the source table declares" in refused.json()["detail"]
    answer = client.post("/pipelines/validate", json=capped).json()
    assert answer["valid"] is False and "Rows per run" in answer["errors"][0]
    p = client.post("/pipelines", json={**capped, "max_rows_per_run": None})
    assert p.status_code == 201, p.text
    assert client.patch(f"/pipelines/{p.json()['id']}", json={"max_rows_per_run": 1000}).status_code == 400


def test_an_acceptance_is_refused_where_the_source_declares_no_keys(client, user):
    login(client, user)
    s = client.post(
        "/connections",
        json={
            "name": "files",
            "roles": ["source"],
            "connector": "azureblob",
            "config": {"account": "lakeacct", "container": "raw", "sas_token": "sv=1&sig=x"},
        },
    )
    assert s.status_code == 201, s.text
    _, d = _connections(client)
    refused = client.post(
        "/pipelines",
        json=_payload(s.json()["id"], d, stream="orders.csv", accept_unverified_key=NO_KEY),
    )
    assert refused.status_code == 400
    assert "declares no keys" in refused.json()["detail"]


def test_an_edit_keeps_the_acceptance_while_the_key_stands(client, user):
    login(client, user)
    s, d = _connections(client)
    p = client.post("/pipelines", json=_payload(s, d, accept_unverified_key=NO_KEY)).json()
    renamed = client.patch(f"/pipelines/{p['id']}", json={"name": "renamed"}).json()
    assert renamed["unverified_key"] == p["unverified_key"]
    # The same columns in another order are the same key.
    reordered = client.patch(f"/pipelines/{p['id']}", json={"primary_key_columns": ["number", "region"]}).json()
    assert reordered["unverified_key"] == p["unverified_key"]


def test_an_edit_that_changes_the_key_drops_the_acceptance(client, user):
    login(client, user)
    s, d = _connections(client)
    p = client.post("/pipelines", json=_payload(s, d, accept_unverified_key=NO_KEY)).json()
    changed = client.patch(f"/pipelines/{p['id']}", json={"primary_key_columns": ["region"]})
    assert changed.status_code == 200, changed.text
    assert changed.json()["unverified_key"] is None


def test_an_edit_can_accept_the_new_key_and_audits_it(client, user):
    login(client, user)
    s, d = _connections(client)
    p = client.post("/pipelines", json=_payload(s, d)).json()
    changed = client.patch(
        f"/pipelines/{p['id']}", json={"primary_key_columns": ["region"], "accept_unverified_key": REPLACES}
    ).json()
    assert changed["unverified_key"]["columns"] == ["region"]
    assert changed["unverified_key"]["by"] == user.email
    event = client.get("/audit", params={"action": "pipeline.update"}).json()["items"][0]
    assert event["detail"]["unverified_key"] == {"kind": REPLACES, "columns": ["region"]}


def test_an_edit_can_withdraw_the_acceptance(client, user):
    login(client, user)
    s, d = _connections(client)
    p = client.post("/pipelines", json=_payload(s, d, accept_unverified_key=NO_KEY)).json()
    cleared = client.patch(f"/pipelines/{p['id']}", json={"accept_unverified_key": None}).json()
    assert cleared["unverified_key"] is None


def test_a_member_keeps_but_cannot_give_an_override_in_an_edit(client, user, member):
    login(client, user)
    s, d = _connections(client)
    p = client.post("/pipelines", json=_payload(s, d, accept_unverified_key=REPLACES)).json()
    client.post("/auth/logout")
    login(client, member)
    # The stored acceptance sent back is the admin's still: nothing new is given.
    same = client.patch(f"/pipelines/{p['id']}", json={"name": "renamed", "accept_unverified_key": REPLACES})
    assert same.status_code == 200, same.text
    assert same.json()["unverified_key"] == p["unverified_key"]
    # Nor is it the member's acceptance in the audit log: the event names no key.
    event = client.get("/audit", params={"action": "pipeline.update"})
    if event.status_code == 200:
        assert "unverified_key" not in event.json()["items"][0]["detail"]
    # Pre-flight of the pipeline's own settings, as `ferryman plan` asks it, gives nothing new either.
    body = _payload(s, d, accept_unverified_key=REPLACES)
    assert client.post("/pipelines/validate", json={**body, "pipeline_id": p["id"]}).status_code == 200
    assert client.post("/pipelines/validate", json=body).status_code == 403
    other_key = {**body, "pipeline_id": p["id"], "primary_key_columns": ["region"]}
    assert client.post("/pipelines/validate", json=other_key).status_code == 403
    # Other columns are a new override, and the member's to give only with the permission.
    other = client.patch(
        f"/pipelines/{p['id']}", json={"primary_key_columns": ["region"], "accept_unverified_key": REPLACES}
    )
    assert other.status_code == 403
    assert client.get(f"/pipelines/{p['id']}").json()["primary_key_columns"] == ["region", "number"]


# --- against a real PostgreSQL: what the schema answer and pre-flight say ---


def _live_source(client, live_pg, *statements):
    conn = psycopg2.connect(**live_pg)
    conn.autocommit = True
    with conn.cursor() as cur:
        for statement in statements:
            cur.execute(statement)
    conn.close()
    cfg = dict(live_pg)
    src = client.post(
        "/connections", json={"name": "live-src", "roles": ["source"], "connector": "postgres", "config": cfg}
    ).json()["id"]
    dst = client.post(
        "/connections", json={"name": "live-dst", "roles": ["destination"], "connector": "postgres", "config": cfg}
    ).json()["id"]
    return src, dst


ORDERS = (
    "CREATE TABLE orders (id int PRIMARY KEY, region text NOT NULL, number int NOT NULL, "
    "code text, note text, UNIQUE (region, number), UNIQUE (code))"
)


def _schema(client, src, stream):
    r = client.get(f"/connections/{src}/streams/{stream}/schema")
    assert r.status_code == 200, r.text
    return r.json()


def _validate(client, src, dst, **over):
    body = {
        "source_connection_id": src,
        "destination_connection_id": dst,
        "read_strategy": "FULL_LOAD",
        "write_mode": "MERGE",
        "delete_strategy": "IGNORE",
        "primary_key_columns": ["id"],
        "stream": "orders",
        "target_config": {"table": "orders_copy"},
    } | over
    return client.post("/pipelines/validate", json=body)


def test_the_schema_lists_the_keys_a_table_declares(client, user, live_pg):
    login(client, user)
    src, _ = _live_source(client, live_pg, ORDERS)
    schema = _schema(client, src, "orders")
    # The primary key first; the unique key over a nullable column (code) is no key to offer.
    assert schema["unique_keys"] == [
        {"columns": ["id"], "primary": True},
        {"columns": ["region", "number"], "primary": False},
    ]
    assert schema["view"] is False


def test_the_schema_says_a_view_is_a_view_with_no_keys(client, user, live_pg):
    login(client, user)
    src, _ = _live_source(client, live_pg, ORDERS, "CREATE VIEW recent AS SELECT id, region FROM orders")
    schema = _schema(client, src, "recent")
    assert schema["view"] is True
    assert schema["unique_keys"] == []
    assert list(schema["columns"]) == ["id", "region"]


def test_a_table_with_no_key_has_no_keys_and_is_no_view(client, user, live_pg):
    login(client, user)
    src, _ = _live_source(client, live_pg, "CREATE TABLE log (at timestamptz, line text)")
    schema = _schema(client, src, "log")
    assert schema["unique_keys"] == [] and schema["view"] is False


def test_pre_flight_passes_any_declared_key_unasked(client, user, member, live_pg):
    login(client, user)
    src, dst = _live_source(client, live_pg, ORDERS)
    client.post("/auth/logout")
    login(client, member)
    for key in (["id"], ["region", "number"], ["number", "region"]):
        answer = _validate(client, src, dst, primary_key_columns=key).json()
        assert answer["valid"] is True, (key, answer)


def test_pre_flight_asks_for_a_views_key_to_be_accepted(client, user, member, live_pg):
    login(client, user)
    src, dst = _live_source(client, live_pg, ORDERS, "CREATE VIEW recent AS SELECT id, region FROM orders")
    client.post("/auth/logout")
    login(client, member)
    bare = _validate(client, src, dst, stream="recent").json()
    assert bare["valid"] is False
    assert "it is a view" in bare["errors"][0] and "Accept the unverified key" in bare["errors"][0]
    accepted = _validate(client, src, dst, stream="recent", accept_unverified_key=NO_KEY).json()
    assert accepted["valid"] is True, accepted
    # A view never has a change feed to read by a key of its own.
    cdc = _validate(client, src, dst, stream="recent", read_strategy="CDC", accept_unverified_key=NO_KEY).json()
    assert cdc["valid"] is False


def test_pre_flight_refuses_the_lesser_acceptance_on_a_table_with_a_key(client, user, live_pg):
    # NO_SOURCE_KEY is a member's to give, so it can't stand in for the override on a table
    # that declares a key: the source decides which of the two a key needs.
    login(client, user)
    src, dst = _live_source(client, live_pg, ORDERS)
    lesser = _validate(client, src, dst, primary_key_columns=["note"], accept_unverified_key=NO_KEY).json()
    assert lesser["valid"] is False
    assert "pipelines:override_key" in lesser["errors"][0]
    override = _validate(client, src, dst, primary_key_columns=["note"], accept_unverified_key=REPLACES).json()
    assert override["valid"] is True, override


def test_pre_flight_treats_a_nullable_unique_key_as_unverified(client, user, live_pg):
    login(client, user)
    src, dst = _live_source(client, live_pg, ORDERS)
    bare = _validate(client, src, dst, primary_key_columns=["code"]).json()
    assert bare["valid"] is False
    assert "allow NULL" in bare["errors"][0]
