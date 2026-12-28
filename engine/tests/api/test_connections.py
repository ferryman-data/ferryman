import uuid

import pytest
from cryptography.fernet import Fernet
from sqlalchemy.orm import Session
from tests.api.conftest import login, new_user

from ferryman.api import connections as connections_service
from ferryman.api.security import hash_password
from ferryman.db.models.tenant import Tenant
from ferryman.enums import UserRole
from ferryman.errors import PipelineConfigError
from ferryman.secrets import DbSecretResolver

_PG = {
    "name": "prod-pg",
    "roles": ["source"],
    "connector": "postgres",
    "config": {"host": "h", "dbname": "d", "user": "u", "password": "s3cret"},
}


# A destination in another database than _PG's, so a pipeline from one to the other writes
# somewhere other than the table it reads.
_WH = {**_PG, "name": "wh", "roles": ["destination"], "config": {**_PG["config"], "dbname": "dw"}}


def test_connections_require_auth(client):
    assert client.get("/connections").status_code == 401
    assert client.post("/connections", json=_PG).status_code == 401


def test_create_connection_encrypts_secret(client, user):
    login(client, user)
    r = client.post("/connections", json=_PG)
    assert r.status_code == 201, r.text
    body = r.json()
    assert body["roles"] == ["source"]
    assert body["connector"] == "postgres"
    # the x-secret field is replaced with a kv: ref; no plaintext anywhere in the response
    assert body["config"]["password"].startswith("kv:")
    assert "s3cret" not in r.text
    # non-secret fields untouched
    assert body["config"]["host"] == "h"


def test_created_secret_decrypts_via_db_resolver(client, user, api_engine, fernet_key):
    login(client, user)
    body = client.post("/connections", json=_PG).json()
    kv_ref = body["config"]["password"][len("kv:") :]
    with Session(api_engine) as s:
        assert DbSecretResolver(s, Fernet(fernet_key.encode())).resolve(kv_ref, user.tenant_id) == "s3cret"


def test_list_and_get_connection(client, user):
    login(client, user)
    created = client.post("/connections", json=_PG).json()
    listed = client.get("/connections").json()
    assert any(c["id"] == created["id"] for c in listed)
    one = client.get(f"/connections/{created['id']}")
    assert one.status_code == 200
    assert one.json()["name"] == "prod-pg"


def test_create_connection_invalid_config_rejected(client, user):
    login(client, user)
    bad = {**_PG, "config": {"host": "h"}}  # missing required dbname/user
    r = client.post("/connections", json=bad)
    assert r.status_code == 400
    assert "invalid" in r.text.lower()


def test_delete_connection(client, user):
    login(client, user)
    created = client.post("/connections", json=_PG).json()
    assert client.delete(f"/connections/{created['id']}").status_code == 204
    assert client.get(f"/connections/{created['id']}").status_code == 404


def test_get_missing_connection_404(client, user):
    login(client, user)
    assert client.get(f"/connections/{uuid.uuid4()}").status_code == 404


# --- update (PATCH) ---


def test_update_requires_auth(client):
    r = client.patch(f"/connections/{uuid.uuid4()}", json={"name": "x", "config": {}})
    assert r.status_code == 401


def test_update_missing_connection_404(client, user):
    login(client, user)
    r = client.patch(f"/connections/{uuid.uuid4()}", json={"name": "x", "config": _PG["config"]})
    assert r.status_code == 404


def test_update_renames_and_keeps_secret(client, user):
    login(client, user)
    created = client.post("/connections", json=_PG).json()
    kept_secret = created["config"]["password"]  # kv: ref
    r = client.patch(
        f"/connections/{created['id']}",
        json={"name": "renamed", "config": created["config"]},
    )
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["name"] == "renamed"
    # role/connector unchanged; passing the existing kv: ref keeps the same secret
    assert body["roles"] == ["source"]
    assert body["connector"] == "postgres"
    assert body["config"]["password"] == kept_secret


def test_update_changing_settings_requires_reentering_the_secret(client, user):
    # Otherwise anyone who can edit a connection points its host at a server they run and
    # receives the stored password on the next /test or run.
    login(client, user)
    created = client.post("/connections", json=_PG).json()
    r = client.patch(
        f"/connections/{created['id']}",
        json={"name": _PG["name"], "config": {**created["config"], "host": "attacker.example"}},
    )
    assert r.status_code == 400
    assert "re-enter" in r.json()["detail"]
    assert client.get(f"/connections/{created['id']}").json()["config"]["host"] == "h"


def test_update_settings_with_a_reentered_secret(client, user):
    login(client, user)
    created = client.post("/connections", json=_PG).json()
    r = client.patch(
        f"/connections/{created['id']}",
        json={"name": _PG["name"], "config": {**created["config"], "host": "h2", "password": "s3cret"}},
    )
    assert r.status_code == 200, r.text
    assert r.json()["config"]["host"] == "h2"
    assert r.json()["config"]["password"] != created["config"]["password"]


def test_update_treats_unset_empty_and_null_alike(client, user):
    # The SPA drops empty optionals, so a stored null/"" comes back omitted.
    login(client, user)
    created = client.post("/connections", json={**_PG, "config": {**_PG["config"], "schema": ""}}).json()
    config = {k: v for k, v in created["config"].items() if k != "schema"}
    r = client.patch(f"/connections/{created['id']}", json={"name": _PG["name"], "config": config})
    assert r.status_code == 200, r.text


def test_update_ignores_undeclared_keys(client, user, api_engine):
    # The SPA only sends schema-declared fields; an extra key on a row stored before the
    # schemas rejected undeclared keys must not read as a settings change on a rename.
    from sqlalchemy import update

    from ferryman.db.models.connection import Connection

    login(client, user)
    created = client.post("/connections", json=_PG).json()
    with Session(api_engine) as s:
        s.execute(
            update(Connection)
            .where(Connection.id == uuid.UUID(created["id"]))
            .values(config={**created["config"], "legacy": "x"})
        )
        s.commit()
    config = dict(created["config"])
    r = client.patch(f"/connections/{created['id']}", json={"name": "renamed", "config": config})
    assert r.status_code == 200, r.text


def test_update_keeps_existing_secret_decryptable(client, user, api_engine, fernet_key):
    login(client, user)
    created = client.post("/connections", json=_PG).json()
    updated = client.patch(
        f"/connections/{created['id']}",
        json={"name": "renamed", "config": created["config"]},
    ).json()
    kv_ref = updated["config"]["password"][len("kv:") :]
    with Session(api_engine) as s:
        assert DbSecretResolver(s, Fernet(fernet_key.encode())).resolve(kv_ref, user.tenant_id) == "s3cret"


def test_update_replaces_secret_with_new_plaintext(client, user, api_engine, fernet_key):
    login(client, user)
    created = client.post("/connections", json=_PG).json()
    old_ref = created["config"]["password"]
    r = client.patch(
        f"/connections/{created['id']}",
        json={"name": _PG["name"], "config": {**created["config"], "password": "newpw"}},
    )
    assert r.status_code == 200, r.text
    new_ref = r.json()["config"]["password"]
    assert new_ref.startswith("kv:")
    assert new_ref != old_ref
    assert "newpw" not in r.text
    with Session(api_engine) as s:
        resolver = DbSecretResolver(s, Fernet(fernet_key.encode()))
        assert resolver.resolve(new_ref[len("kv:") :], user.tenant_id) == "newpw"


def _other_tenant_client(api_engine, new_client):
    with Session(api_engine) as s:
        t = Tenant(id=uuid.uuid4(), name="other")
        s.add(t)
        s.flush()
        new_user(
            s,
            tenant_id=t.id,
            email="other@x.com",
            password_hash=hash_password("pw"),
            role=UserRole.ADMIN,
        )
        s.commit()
    c = new_client()
    c.post("/auth/login", json={"email": "other@x.com", "password": "pw"})
    return c


def _with_password(ref):
    return {**_PG, "config": {**_PG["config"], "password": ref}}


def test_create_rejects_another_tenants_secret_ref(client, user, api_engine, new_client):
    other = _other_tenant_client(api_engine, new_client)
    their_ref = other.post("/connections", json=_PG).json()["config"]["password"]
    login(client, user)
    r = client.post("/connections", json=_with_password(their_ref))
    assert r.status_code == 400
    assert "secret reference" in r.text


def test_create_rejects_any_secret_ref(client, user):
    # A ref can only ever come from this connection's own stored value; on create there is none.
    login(client, user)
    own_ref = client.post("/connections", json=_PG).json()["config"]["password"]
    r = client.post("/connections", json={**_with_password(own_ref), "name": "copy"})
    assert r.status_code == 400


def test_update_rejects_a_ref_copied_from_another_connection(client, user):
    login(client, user)
    admin_conn = client.post("/connections", json=_PG).json()
    mine = client.post("/connections", json={**_PG, "name": "mine"}).json()
    r = client.patch(
        f"/connections/{mine['id']}",
        json={"name": "mine", "config": {**mine["config"], "password": admin_conn["config"]["password"]}},
    )
    assert r.status_code == 400


def test_secret_ref_in_a_non_secret_field_is_never_decrypted(client, user):
    # host = another connection's password ref: before the fix /test answered
    # 'could not translate host name "s3cret"'.
    login(client, user)
    victim = client.post("/connections", json=_PG).json()
    probe = client.post(
        "/connections",
        json={
            **_PG,
            "name": "probe",
            "config": {**_PG["config"], "host": victim["config"]["password"], "password": "x"},
        },
    )
    assert probe.status_code == 201, probe.text
    probe_id = probe.json()["id"]
    r = client.post(f"/connections/{probe_id}/test")
    assert r.json()["ok"] is False
    assert "s3cret" not in r.text
    assert "s3cret" not in client.get(f"/connections/{probe_id}/streams").text


def test_update_invalid_config_rejected(client, user):
    login(client, user)
    created = client.post("/connections", json=_PG).json()
    r = client.patch(
        f"/connections/{created['id']}",
        json={"name": "x", "config": {"host": "h"}},  # missing required dbname/user
    )
    assert r.status_code == 400
    assert "invalid" in r.text.lower()


# --- 2d-2: live endpoints (test / streams / schema) ---


def test_test_endpoint_reports_failure(client, user):
    # exercises the full path incl. secret resolution: stored kv password is decrypted,
    # then the connect to an unreachable host fails -> ok:false (not a 500).
    login(client, user)
    down = {
        "name": "down",
        "roles": ["source"],
        "connector": "postgres",
        "config": {"host": "127.0.0.1", "port": 1, "dbname": "d", "user": "u", "password": "pw"},
    }
    created = client.post("/connections", json=down).json()
    r = client.post(f"/connections/{created['id']}/test")
    assert r.status_code == 200
    body = r.json()
    assert body["ok"] is False
    assert body["error"]


def test_streams_is_source_only(client, user):
    login(client, user)
    dest = {
        "name": "wh",
        "roles": ["destination"],
        "connector": "postgres",
        "config": {"host": "h", "dbname": "d", "user": "u", "password": "pw"},
    }
    created = client.post("/connections", json=dest).json()
    assert client.get(f"/connections/{created['id']}/streams").status_code == 400


def test_streams_and_schema_live(client, user, live_pg):
    import psycopg2

    conn = psycopg2.connect(**live_pg)
    conn.autocommit = True
    with conn.cursor() as cur:
        cur.execute("CREATE TABLE widgets (id int PRIMARY KEY, name text NOT NULL)")
    conn.close()

    login(client, user)
    created = client.post(
        "/connections",
        json={"name": "live", "roles": ["source"], "connector": "postgres", "config": dict(live_pg)},
    ).json()

    streams = client.get(f"/connections/{created['id']}/streams").json()
    assert "widgets" in streams["streams"]

    sch = client.get(f"/connections/{created['id']}/streams/widgets/schema").json()
    assert sch["columns"]["id"] == "integer"
    assert "name" in sch["not_null"]


def _live_exec(live_pg, *statements):
    import psycopg2

    conn = psycopg2.connect(**live_pg)
    conn.autocommit = True
    with conn.cursor() as cur:
        for sql in statements:
            cur.execute(sql)
    conn.close()


def _live_conn(client, live_pg, role="source", name="live", **extra):
    return client.post(
        "/connections",
        json={
            "name": name,
            "roles": [role],
            "connector": "postgres",
            "config": {**live_pg, **extra},
        },
    ).json()["id"]


def test_namespaces_of_a_destination_can_be_listed(client, user, live_pg):
    _live_exec(live_pg, "CREATE SCHEMA warehouse")
    login(client, user)
    dst = _live_conn(client, live_pg, role="destination", name="wh")

    assert client.get(f"/connections/{dst}/namespaces").json() == {"namespaces": ["public", "warehouse"]}


def test_namespaces_of_a_destination_are_read_through_the_namespace_only_connect(client, user, live_pg, mocker):
    from ferryman.connectors.destinations.postgres import PostgresDestination

    ns_only = mocker.spy(PostgresDestination, "connect_for_namespaces")
    plain = mocker.spy(PostgresDestination, "connect")
    login(client, user)
    dst = _live_conn(client, live_pg, role="destination", name="wh")

    client.get(f"/connections/{dst}/namespaces")
    client.post(f"/connections/{dst}/namespaces", json={"name": "sales"})

    assert ns_only.call_count == 2
    plain.assert_not_called()


def test_a_namespace_can_be_created_on_a_destination(client, user, live_pg):
    login(client, user)
    dst = _live_conn(client, live_pg, role="destination", name="wh")

    r = client.post(f"/connections/{dst}/namespaces", json={"name": "sales"})

    assert r.status_code == 201
    assert r.json() == {"namespaces": ["public", "sales"]}
    again = client.post(f"/connections/{dst}/namespaces", json={"name": "sales"})
    assert again.status_code == 201
    assert again.json() == {"namespaces": ["public", "sales"]}


@pytest.mark.parametrize("bad", ["", "   ", "pg_catalog", "information_schema", "a" * 64])
def test_a_reserved_or_unusable_namespace_name_is_refused(client, user, live_pg, bad):
    login(client, user)
    dst = _live_conn(client, live_pg, role="destination", name="wh")

    r = client.post(f"/connections/{dst}/namespaces", json={"name": bad})

    # A blank one is refused by the request's model, before anything connects (#269).
    assert r.status_code == (400 if bad.strip() else 422)
    assert client.get(f"/connections/{dst}/namespaces").json() == {"namespaces": ["public"]}


def test_a_source_cannot_have_a_namespace_created(client, user, live_pg):
    login(client, user)
    src = _live_conn(client, live_pg)

    r = client.post(f"/connections/{src}/namespaces", json={"name": "sales"})

    assert r.status_code == 400


def test_a_destination_that_cannot_create_namespaces_says_so(client, user, live_pg, mocker):
    from ferryman.connectors.destinations.postgres import PostgresDestination

    mocker.patch.object(PostgresDestination, "namespace_creatable", False)
    login(client, user)
    dst = _live_conn(client, live_pg, role="destination", name="wh")

    r = client.post(f"/connections/{dst}/namespaces", json={"name": "sales"})

    assert r.status_code == 400
    assert "cannot create" in r.json()["detail"]


def test_creating_a_namespace_needs_a_login(client, live_pg):
    assert client.post(f"/connections/{uuid.uuid4()}/namespaces", json={"name": "x"}).status_code == 401


def _live_pipeline(client, src, dst, stream, name, read_config=None):
    r = client.post(
        "/pipelines",
        json={
            "name": name,
            "source_connection_id": src,
            "destination_connection_id": dst,
            "stream": stream,
            "read_strategy": "FULL_LOAD",
            "write_mode": "MERGE",
            "delete_strategy": "IGNORE",
            "primary_key_columns": ["id"],
            "schedule_type": "MANUAL",
            "read_config": read_config,
        },
    )
    assert r.status_code == 201, r.text
    return r.json()


def test_namespaces_lists_the_schemas_a_source_has(client, user, live_pg):
    _live_exec(live_pg, "CREATE SCHEMA sales", "CREATE SCHEMA archive")
    login(client, user)
    src = _live_conn(client, live_pg)

    got = client.get(f"/connections/{src}/namespaces").json()

    assert got == {"namespaces": ["archive", "public", "sales"]}


def test_streams_are_scoped_to_the_chosen_namespace(client, user, live_pg):
    _live_exec(
        live_pg,
        "CREATE SCHEMA sales",
        "CREATE SCHEMA archive",
        "CREATE TABLE sales.orders (id int PRIMARY KEY)",
        "CREATE TABLE archive.old_orders (id int PRIMARY KEY)",
    )
    login(client, user)
    src = _live_conn(client, live_pg)

    sales = client.get(f"/connections/{src}/streams", params={"namespace": "sales"}).json()
    archive = client.get(f"/connections/{src}/streams", params={"namespace": "archive"}).json()

    assert sales["streams"] == ["orders"]
    assert archive["streams"] == ["old_orders"]


def test_a_connection_with_its_own_namespace_lists_that_one(client, user, live_pg):
    _live_exec(
        live_pg,
        "CREATE SCHEMA sales",
        "CREATE TABLE sales.orders (id int PRIMARY KEY)",
    )
    login(client, user)
    src = _live_conn(client, live_pg, schema="sales")

    assert client.get(f"/connections/{src}/streams").json()["streams"] == ["orders"]
    same = client.get(f"/connections/{src}/streams", params={"namespace": "sales"})
    assert same.json()["streams"] == ["orders"]


def test_a_namespace_that_differs_from_the_connections_is_refused(client, user, live_pg):
    login(client, user)
    src = _live_conn(client, live_pg, schema="sales")

    r = client.get(f"/connections/{src}/streams", params={"namespace": "archive"})

    assert r.status_code == 400
    assert "sales" in r.json()["detail"] and "archive" in r.json()["detail"]


def test_a_streams_columns_are_read_from_the_chosen_namespace(client, user, live_pg):
    _live_exec(
        live_pg,
        "CREATE SCHEMA sales",
        "CREATE TABLE sales.orders (id int PRIMARY KEY, total numeric NOT NULL)",
    )
    login(client, user)
    src = _live_conn(client, live_pg)

    r = client.get(f"/connections/{src}/streams/orders/schema", params={"namespace": "sales"})

    assert r.json()["columns"]["total"] == "numeric"
    assert "total" in r.json()["not_null"]


def test_a_streams_schema_carries_the_sources_own_primary_key(client, user, live_pg):
    _live_exec(
        live_pg,
        "CREATE TABLE keyed (a int, b int, note text, PRIMARY KEY (b, a))",
        "CREATE TABLE unkeyed (a int, note text)",
    )
    login(client, user)
    src = _live_conn(client, live_pg)

    keyed = client.get(f"/connections/{src}/streams/keyed/schema").json()
    unkeyed = client.get(f"/connections/{src}/streams/unkeyed/schema").json()

    assert keyed["primary_key"] == ["b", "a"]
    assert unkeyed["primary_key"] == []


def test_a_stream_name_with_a_slash_reaches_its_schema(client, user, live_pg):
    # A folder of files is "sales/2026"; a table may be named so too. The route took only a
    # name without one, so such a stream's schema answered 404.
    _live_exec(live_pg, 'CREATE TABLE "eu/orders" (id int PRIMARY KEY)')
    login(client, user)
    src = _live_conn(client, live_pg)

    r = client.get(f"/connections/{src}/streams/eu%2Forders/schema")

    assert r.status_code == 200, r.text
    assert r.json()["stream"] == "eu/orders"
    assert r.json()["primary_key"] == ["id"]
    assert r.json()["cursor_columns"] is None
    assert r.json()["cdc"] is True


def test_a_streams_schema_takes_the_read_options_a_pipeline_would_give(client, user, live_pg):
    # A folder's columns depend on its file settings, so the wizard asks with them; a source
    # that takes none refuses them, and text that isn't a JSON object is refused before connecting.
    _live_exec(live_pg, "CREATE TABLE plain (id int PRIMARY KEY)")
    login(client, user)
    src = _live_conn(client, live_pg)

    took_none = client.get(f"/connections/{src}/streams/plain/schema", params={"options": '{"file_format": "csv"}'})
    not_json = client.get(f"/connections/{src}/streams/plain/schema", params={"options": "{nope"})
    without = client.get(f"/connections/{src}/streams/plain/schema")

    assert took_none.status_code == 400 and "takes no read options" in took_none.json()["detail"]
    assert not_json.status_code == 400 and "JSON object" in not_json.json()["detail"]
    assert without.json()["read_options"] is None


def test_read_options_longer_than_any_source_takes_are_refused(client, user):
    login(client, user)
    r = client.get(f"/connections/{uuid.uuid4()}/streams/plain/schema", params={"options": "x" * 4097})
    assert r.status_code == 422


def test_streams_report_which_ones_already_have_a_pipeline(client, user, live_pg):
    _live_exec(
        live_pg,
        "CREATE SCHEMA sales",
        "CREATE SCHEMA archive",
        "CREATE TABLE sales.orders (id int PRIMARY KEY)",
        "CREATE TABLE sales.items (id int PRIMARY KEY)",
        "CREATE TABLE archive.orders (id int PRIMARY KEY)",
    )
    login(client, user)
    src = _live_conn(client, live_pg)
    dst = _live_conn(client, live_pg, role="destination", name="wh")
    made = _live_pipeline(client, src, dst, "orders", "sales-orders", {"namespace": "sales"})

    sales = client.get(f"/connections/{src}/streams", params={"namespace": "sales"}).json()
    archive = client.get(f"/connections/{src}/streams", params={"namespace": "archive"}).json()

    assert sales["streams"] == ["items", "orders"]
    assert sales["pipelines"] == {"orders": {"id": made["id"], "name": "sales-orders"}}
    assert archive["pipelines"] == {}


def test_a_pipeline_without_a_namespace_counts_as_the_connections_default(client, user, live_pg):
    _live_exec(
        live_pg,
        "CREATE SCHEMA sales",
        "CREATE TABLE people (id int PRIMARY KEY)",
        "CREATE TABLE sales.orders (id int PRIMARY KEY)",
    )
    login(client, user)
    open_src = _live_conn(client, live_pg, name="open")
    sales_src = _live_conn(client, live_pg, name="pinned", schema="sales")
    dst = _live_conn(client, live_pg, role="destination", name="wh", dbname="dw")
    _live_pipeline(client, open_src, dst, "people", "legacy-people")
    _live_pipeline(client, sales_src, dst, "orders", "legacy-orders")

    public = client.get(f"/connections/{open_src}/streams", params={"namespace": "public"}).json()
    pinned = client.get(f"/connections/{sales_src}/streams").json()

    assert set(public["pipelines"]) == {"people"}
    assert set(pinned["pipelines"]) == {"orders"}


def test_another_connections_pipelines_do_not_count(client, user, live_pg):
    _live_exec(live_pg, "CREATE TABLE people (id int PRIMARY KEY)")
    login(client, user)
    one = _live_conn(client, live_pg, name="one")
    two = _live_conn(client, live_pg, name="two")
    dst = _live_conn(client, live_pg, role="destination", name="wh", dbname="dw")
    _live_pipeline(client, one, dst, "people", "p-one")

    assert client.get(f"/connections/{two}/streams", params={"namespace": "public"}).json()["pipelines"] == {}


def _pipeline_using(client, source_id, dest_id, name="uses-it"):
    r = client.post(
        "/pipelines",
        json={
            "name": name,
            "source_connection_id": source_id,
            "destination_connection_id": dest_id,
            "stream": "orders",
            "read_strategy": "FULL_LOAD",
            "write_mode": "MERGE",
            "delete_strategy": "IGNORE",
            "primary_key_columns": ["id"],
            "schedule_type": "MANUAL",
        },
    )
    assert r.status_code == 201, r.text


def test_delete_refuses_a_connection_pipelines_use(client, user):
    # M-05: the FK violation surfaced as a raw 500 on Postgres (SQLite tests don't enforce
    # FKs, so the suite never saw it), while the SPA dialog promised the pipelines would
    # merely "stop working".
    login(client, user)
    src = client.post("/connections", json=_PG).json()
    dst = client.post("/connections", json=_WH).json()
    _pipeline_using(client, src["id"], dst["id"])

    for conn in (src, dst):
        r = client.delete(f"/connections/{conn['id']}")
        assert r.status_code == 409, r.text
        assert "uses-it" in r.json()["detail"]
        assert client.get(f"/connections/{conn['id']}").status_code == 200


def test_a_connection_names_the_pipelines_that_use_it(client, user):
    # #287: which pipelines a delete or an edit involves was learned only from the refusal.
    login(client, user)
    src = client.post("/connections", json=_PG).json()
    dst = client.post("/connections", json=_WH).json()
    idle = client.post("/connections", json={**_PG, "name": "idle"}).json()
    assert src["pipelines"] == [] and idle["pipelines"] == []
    _pipeline_using(client, src["id"], dst["id"], name="b-second")
    _pipeline_using_stream(client, src["id"], dst["id"], "a-first", "customers")

    listed = {c["name"]: [p["name"] for p in c["pipelines"]] for c in client.get("/connections").json()}
    assert listed == {"prod-pg": ["a-first", "b-second"], "wh": ["a-first", "b-second"], "idle": []}
    one = client.get(f"/connections/{src['id']}").json()
    assert [p["name"] for p in one["pipelines"]] == ["a-first", "b-second"]
    assert set(one["pipelines"][0]) == {"id", "name"}


def test_a_connection_names_no_pipeline_to_someone_who_may_not_view_pipelines(client, user, new_client, api_engine):
    # None, never an empty list: "no pipeline uses it" would be a claim they can't check.
    from tests.api.test_connection_access import _user_with_role

    login(client, user)
    src = client.post("/connections", json=_PG).json()
    dst = client.post("/connections", json=_WH).json()
    _pipeline_using(client, src["id"], dst["id"])
    role = client.post("/roles", json={"name": "browsers", "permissions": ["connections:view"]})
    assert role.status_code == 201, role.text
    browser = new_client()
    login(browser, _user_with_role(api_engine, user.tenant_id, role.json()["id"], "browser@b.com"))

    assert [c["pipelines"] for c in browser.get("/connections").json()] == [None, None]
    assert browser.get(f"/connections/{src['id']}").json()["pipelines"] is None


def _pipeline_using_stream(client, source_id, dest_id, name, stream):
    r = client.post(
        "/pipelines",
        json={
            "name": name,
            "source_connection_id": source_id,
            "destination_connection_id": dest_id,
            "stream": stream,
            "read_strategy": "FULL_LOAD",
            "write_mode": "MERGE",
            "delete_strategy": "IGNORE",
            "primary_key_columns": ["id"],
            "schedule_type": "MANUAL",
        },
    )
    assert r.status_code == 201, r.text


def test_delete_maps_a_racing_reference_to_409(client, user, api_engine, mocker):
    # A pipeline created between the check and the delete hits the FK instead.
    from sqlalchemy import event

    @event.listens_for(api_engine, "connect")
    def _fk(dbapi_conn, _):  # noqa: ARG001
        dbapi_conn.execute("PRAGMA foreign_keys=ON")

    with api_engine.connect() as conn:
        conn.exec_driver_sql("PRAGMA foreign_keys=ON")
    login(client, user)
    src = client.post("/connections", json=_PG).json()
    dst = client.post("/connections", json=_WH).json()
    _pipeline_using(client, src["id"], dst["id"])
    mocker.patch("ferryman.api.connections._pipelines_using", return_value=[])
    r = client.delete(f"/connections/{src['id']}")
    assert r.status_code == 409, r.text


def _secret_count(api_engine):
    from sqlalchemy import func, select

    from ferryman.db.models.secret import Secret

    with Session(api_engine) as s:
        return s.scalar(select(func.count()).select_from(Secret))


def test_rotated_and_deleted_secrets_are_removed(client, user, api_engine):
    # M-07: every rotation left the old ciphertext behind and deleting a connection kept
    # all of them, so a removed password stayed decryptable indefinitely.
    login(client, user)
    created = client.post("/connections", json=_PG).json()
    for pw in ("second", "third"):
        r = client.patch(
            f"/connections/{created['id']}",
            json={"name": _PG["name"], "config": {**created["config"], "password": pw}},
        )
        assert r.status_code == 200, r.text
        created = r.json()
    assert _secret_count(api_engine) == 1
    assert client.delete(f"/connections/{created['id']}").status_code == 204
    assert _secret_count(api_engine) == 0


def test_a_secret_still_referenced_elsewhere_is_kept(client, user, api_engine):
    # Rows from before refs were tied to their connection may share one.
    from ferryman.db.models.connection import Connection

    login(client, user)
    created = client.post("/connections", json=_PG).json()
    with Session(api_engine) as s:
        s.add(
            Connection(
                is_source=True,
                id=uuid.uuid4(),
                tenant_id=user.tenant_id,
                name="legacy-copy",
                connector="postgres",
                config=dict(created["config"]),
            )
        )
        s.commit()
    assert client.delete(f"/connections/{created['id']}").status_code == 204
    assert _secret_count(api_engine) == 1


def _set_password(api_engine, conn_id, value):
    from ferryman.db.models.connection import Connection

    with Session(api_engine) as s:
        row = s.get(Connection, uuid.UUID(conn_id))
        row.config = {**row.config, "password": value}
        s.commit()


def test_test_reports_an_unresolvable_secret_instead_of_500(client, user, api_engine):
    # L-06: resolution ran outside the try, so /test answered 500 where /streams said 400.
    login(client, user)
    created = client.post("/connections", json=_PG).json()
    _set_password(api_engine, created["id"], f"kv:{uuid.uuid4().hex}")
    r = client.post(f"/connections/{created['id']}/test")
    assert r.status_code == 200
    assert r.json()["ok"] is False
    assert "unresolved" in r.json()["error"]


def test_test_resolves_secrets_the_way_the_worker_does(client, user, api_engine, monkeypatch):
    # L-06: the worker falls back to env refs (kv:<name>); the API resolved with the DB only,
    # so a legacy connection that runs fine failed /test.
    from ferryman.connectors.sources.postgres import PostgresSource

    seen = {}
    monkeypatch.setattr(PostgresSource, "connect", lambda self, config: seen.update(config))
    monkeypatch.setattr(PostgresSource, "close", lambda self: None)
    monkeypatch.setattr(PostgresSource, "access_checks", lambda self: [])
    monkeypatch.setenv("FERRYMAN_SECRET_LEGACY_PW", "from-env")
    login(client, user)
    created = client.post("/connections", json=_PG).json()
    _set_password(api_engine, created["id"], "kv:legacy_pw")
    r = client.post(f"/connections/{created['id']}/test")
    assert (r.json()["ok"], r.json()["error"]) == (True, None)
    assert seen["password"] == "from-env"


def test_update_without_a_secret_keeps_the_stored_one(client, user):
    # L-09: PATCH behaved like PUT; omitting the password deleted it.
    login(client, user)
    created = client.post("/connections", json=_PG).json()
    config = {k: v for k, v in created["config"].items() if k != "password"}
    r = client.patch(f"/connections/{created['id']}", json={"name": "renamed", "config": config})
    assert r.status_code == 200, r.text
    assert r.json()["config"]["password"] == created["config"]["password"]


def test_update_without_a_secret_after_changing_a_setting_must_reenter_it(client, user):
    login(client, user)
    created = client.post("/connections", json=_PG).json()
    config = {k: v for k, v in created["config"].items() if k != "password"}
    r = client.patch(f"/connections/{created['id']}", json={"name": "x", "config": {**config, "host": "elsewhere"}})
    assert r.status_code == 400
    assert "re-enter" in r.json()["detail"]


def test_targets_lists_what_pipelines_write_on_a_destination(client, user, live_pg):
    login(client, user)
    src = _live_conn(client, live_pg)
    dst = _live_conn(client, live_pg, role="destination", name="wh", dbname="dw")
    legacy = _live_pipeline(client, src, dst, "people", "legacy")
    explicit = client.post(
        "/pipelines",
        json={
            "name": "explicit",
            "source_connection_id": src,
            "destination_connection_id": dst,
            "stream": "orders",
            "read_strategy": "FULL_LOAD",
            "write_mode": "MERGE",
            "delete_strategy": "IGNORE",
            "primary_key_columns": ["id"],
            "schedule_type": "MANUAL",
            "target_config": {"namespace": "warehouse", "table": "orders_copy"},
        },
    ).json()

    got = client.get(f"/connections/{dst}/targets").json()["targets"]

    assert sorted(got, key=lambda t: t["table"]) == [
        {"namespace": "warehouse", "table": "orders_copy", "pipeline": {"id": explicit["id"], "name": "explicit"}},
        {"namespace": "public", "table": "people", "pipeline": {"id": legacy["id"], "name": "legacy"}},
    ]


def test_targets_leaves_out_other_destinations(client, user, live_pg):
    login(client, user)
    src = _live_conn(client, live_pg)
    one = _live_conn(client, live_pg, role="destination", name="one", dbname="dw")
    two = _live_conn(client, live_pg, role="destination", name="two", dbname="other")
    _live_pipeline(client, src, one, "people", "p")

    assert client.get(f"/connections/{two}/targets").json() == {"targets": []}


def test_targets_counts_every_connection_to_the_same_database(client, user, live_pg):
    # A second connection to one database, made per team or again under another name, writes
    # the same tables: the wizard marks them taken through either (#129).
    login(client, user)
    src = _live_conn(client, live_pg)
    one = _live_conn(client, live_pg, role="destination", name="one", dbname="dw")
    two = _live_conn(client, live_pg, role="destination", name="two", dbname="dw", host=live_pg["host"].upper())
    p = _live_pipeline(client, src, one, "people", "p")

    assert client.get(f"/connections/{two}/targets").json() == {
        "targets": [
            {"namespace": "public", "table": "people", "pipeline": {"id": p["id"], "name": "p"}},
        ]
    }


def test_connections_to_one_database_share_a_database_key(client, user):
    # The wizard compares it to tell a pipeline's ends share a database (#129), without the rule.
    login(client, user)
    pg = client.post("/connections", json=_PG).json()
    again = client.post(
        "/connections", json={**_WH, "name": "again", "config": {**_PG["config"], "host": " H "}}
    ).json()
    other = client.post("/connections", json=_WH).json()

    assert pg["database_key"] == again["database_key"] != other["database_key"]
    assert client.get(f"/connections/{pg['id']}").json()["database_key"] == pg["database_key"]


def test_a_connection_says_where_it_points_in_its_connectors_own_settings(client, user):
    # A list showed host or server, and a schema, for every connector, so a Blob Storage
    # connection (account, container) showed neither (#139).
    login(client, user)
    pg = client.post("/connections", json={**_PG, "config": {**_PG["config"], "schema": "sales"}}).json()
    plain = client.post("/connections", json=_WH).json()
    lake = client.post(
        "/connections",
        json={
            "name": "lake",
            "roles": ["source"],
            "connector": "azureblob",
            "config": {"account": "lakeacct", "container": "raw", "sas_token": "sv=1&sig=x"},
        },
    ).json()

    assert (pg["server"], pg["namespace"]) == ("h", "sales")
    assert (plain["server"], plain["namespace"]) == ("h", None)
    assert (lake["server"], lake["namespace"]) == ("lakeacct", "raw")
    listed = {c["name"]: (c["server"], c["namespace"]) for c in client.get("/connections").json()}
    assert listed == {"prod-pg": ("h", "sales"), "wh": ("h", None), "lake": ("lakeacct", "raw")}


def test_stream_folders_needs_a_login(client):
    assert client.get(f"/connections/{uuid.uuid4()}/stream-folders").status_code == 401


def test_stream_folders_is_only_for_a_source_whose_streams_are_folders(client, user, mocker):
    from ferryman.connectors.sources.postgres import PostgresSource

    connect = mocker.patch.object(PostgresSource, "connect")
    mocker.patch.object(PostgresSource, "close")
    login(client, user)
    src = client.post("/connections", json=_PG).json()
    wh = client.post("/connections", json=_WH).json()

    r = client.get(f"/connections/{src['id']}/stream-folders")
    assert (r.status_code, r.json()["detail"]) == (400, "This connection lists its tables whole")
    # #270: said before anything connects; an unreachable database answered its own error.
    connect.assert_not_called()
    assert client.get(f"/connections/{wh['id']}/stream-folders").status_code == 400


def test_stream_folders_gives_one_level_and_the_folders_pipelines_already_read(client, user, mocker):
    from ferryman.connectors.base import StreamLevel
    from ferryman.connectors.sources.azure_blob import AzureBlobSource

    mocker.patch.object(AzureBlobSource, "connect")
    mocker.patch.object(AzureBlobSource, "close")
    level = mocker.patch.object(
        AzureBlobSource,
        "list_stream_level",
        return_value=StreamLevel(folders=["sales/2026"], cut=True),
    )
    login(client, user)
    lake = client.post(
        "/connections",
        json={
            "name": "lake",
            "roles": ["source"],
            "connector": "azureblob",
            "config": {"account": "lakeacct", "container": "raw", "sas_token": "sv=1&sig=x"},
        },
    ).json()
    wh = client.post("/connections", json=_WH).json()
    p = _pipeline_on(
        client,
        lake["id"],
        wh["id"],
        "orders",
        stream="sales/2026",
        strategy="FULL_LOAD",
        read_config={"options": {"file_format": "csv"}},
    )

    r = client.get(f"/connections/{lake['id']}/stream-folders", params={"under": "sales", "search": "20"})

    assert r.status_code == 200, r.text
    assert r.json() == {
        "folders": ["sales/2026"],
        "table": False,
        "whole": None,
        "cut": True,
        "pipelines": {"sales/2026": {"id": p["id"], "name": "orders"}},
    }
    level.assert_called_once_with("sales", "20")
    too_long = client.get(f"/connections/{lake['id']}/stream-folders", params={"under": "x" * 1025})
    assert too_long.status_code == 422


def test_stream_folders_says_why_a_level_could_not_be_listed(client, user, mocker):
    from ferryman.connectors.sources.azure_blob import AzureBlobSource

    mocker.patch.object(AzureBlobSource, "connect")
    mocker.patch.object(AzureBlobSource, "close")
    mocker.patch.object(
        AzureBlobSource, "list_stream_level", side_effect=PipelineConfigError("sales/_tmp is a hidden folder")
    )
    login(client, user)
    lake = client.post(
        "/connections",
        json={
            "name": "lake",
            "roles": ["source"],
            "connector": "azureblob",
            "config": {"account": "lakeacct", "container": "raw", "sas_token": "sv=1&sig=x"},
        },
    ).json()

    r = client.get(f"/connections/{lake['id']}/stream-folders", params={"under": "sales/_tmp"})

    assert (r.status_code, r.json()["detail"]) == (400, "Could not list folders: sales/_tmp is a hidden folder")


def test_targets_is_destination_only(client, user, live_pg):
    login(client, user)
    src = _live_conn(client, live_pg)

    assert client.get(f"/connections/{src}/targets").status_code == 400


def test_targets_needs_a_login(client):
    assert client.get(f"/connections/{uuid.uuid4()}/targets").status_code == 401


# --- the Catalog: a destination's tables (#214) ---


def _catalog_setup(client, live_pg):
    _live_exec(
        live_pg,
        "CREATE TABLE public.people (id int PRIMARY KEY, name text)",
        "CREATE SCHEMA wh",
        # One a pipeline writes, one left when its pipeline was deleted, and someone else's.
        "CREATE TABLE wh.people_copy (id int PRIMARY KEY, name text, _extracted_at timestamptz, _deleted_at timestamptz)",
        "CREATE TABLE wh.kept (id int, _extracted_at timestamptz, _deleted_at timestamptz)",
        "CREATE TABLE wh.other (id int)",
    )
    src = _live_conn(client, live_pg)
    dst = _live_conn(client, live_pg, role="destination", name="wh")
    r = client.post(
        "/pipelines",
        json={
            "name": "copy",
            "source_connection_id": src,
            "destination_connection_id": dst,
            "stream": "people",
            "read_strategy": "FULL_LOAD",
            "write_mode": "MERGE",
            "delete_strategy": "IGNORE",
            "primary_key_columns": ["id"],
            "schedule_type": "MANUAL",
            "target_config": {"namespace": "wh", "table": "people_copy"},
        },
    )
    assert r.status_code == 201, r.text
    return src, dst, r.json()


def test_the_catalog_describes_a_table_a_pipeline_writes_through_a_connection_that_cannot_write(
    client, user, live_pg, mocker
):
    from ferryman.connectors.destinations.postgres import PostgresDestination

    plain = mocker.spy(PostgresDestination, "connect")
    login(client, user)
    _, dst, pipeline = _catalog_setup(client, live_pg)

    got = client.get(f"/connections/{dst}/table", params={"namespace": "wh", "name": "people_copy"})

    assert got.status_code == 200, got.text
    body = got.json()
    assert [(c["name"], c["type"], c["nullable"]) for c in body["columns"]] == [
        ("id", "integer", False),
        ("name", "text", True),
        ("_extracted_at", "timestamptz", True),
        ("_deleted_at", "timestamptz", True),
    ]
    assert (body["namespace"], body["name"], body["key"], body["exists"]) == ("wh", "people_copy", ["id"], True)
    assert body["pipeline"] == {"id": pipeline["id"], "name": "copy"}
    assert body["bytes"] > 0
    assert "ferryman" not in body and "pipelines_shown" not in body
    plain.assert_not_called()


def test_the_catalog_describes_only_tables_a_pipeline_writes(client, user, live_pg):
    # #449: a table no pipeline writes isn't the Catalog's, whatever columns it has.
    login(client, user)
    _, dst, _ = _catalog_setup(client, live_pg)

    for name in ("kept", "other"):
        got = client.get(f"/connections/{dst}/table", params={"namespace": "wh", "name": name})
        assert got.status_code == 404, name
        assert got.json()["detail"] == f"No pipeline writes {name} in wh"
    assert client.get(f"/connections/{dst}/tables", params={"namespace": "wh"}).status_code in (404, 405)


def test_the_catalog_describes_the_names_its_pipeline_writes_not_the_ones_asked_for(client, user, live_pg, mocker):
    # Review of #453: matched as a case-blind database compares names (SQL Server's
    # names_ignore_case), the names asked for could be another table where the database tells
    # case apart. The pipeline's own are read.
    from ferryman.connectors.destinations.postgres import PostgresDestination

    mocker.patch.object(PostgresDestination, "names_ignore_case", True)
    described = mocker.spy(PostgresDestination, "describe_table")
    login(client, user)
    _, dst, _ = _catalog_setup(client, live_pg)

    got = client.get(f"/connections/{dst}/table", params={"namespace": "WH", "name": "People_Copy"})

    assert got.status_code == 200, got.text
    assert described.call_args.args[1:] == ("wh", "people_copy")
    assert (got.json()["namespace"], got.json()["name"]) == ("wh", "people_copy")


def test_the_catalog_describes_no_table_of_a_database_named_only_alike(client, user, live_pg):
    # Review of #453: the targets of a connection whose database's name differs only in case are
    # grouped with this one's, but can be another database, so none of them is described here.
    login(client, user)
    src, dst, _ = _catalog_setup(client, live_pg)
    other = _live_conn(client, live_pg, role="destination", name="wh-upper", dbname=live_pg["dbname"].upper())
    r = client.post(
        "/pipelines",
        json={
            "name": "elsewhere",
            "source_connection_id": src,
            "destination_connection_id": other,
            "stream": "people",
            "read_strategy": "FULL_LOAD",
            "write_mode": "MERGE",
            "delete_strategy": "IGNORE",
            "primary_key_columns": ["id"],
            "schedule_type": "MANUAL",
            "target_config": {"namespace": "wh", "table": "other"},
        },
    )
    assert r.status_code == 201, r.text

    got = client.get(f"/connections/{dst}/table", params={"namespace": "wh", "name": "other"})

    assert got.status_code == 404, got.text


def test_the_catalog_says_a_pipelines_table_isnt_made_yet(client, user, live_pg):
    login(client, user)
    _, dst, pipeline = _catalog_setup(client, live_pg)
    _live_exec(live_pg, "DROP TABLE wh.people_copy")

    got = client.get(f"/connections/{dst}/table", params={"namespace": "wh", "name": "people_copy"})

    assert got.status_code == 200, got.text
    body = got.json()
    assert (body["exists"], body["columns"], body["key"], body["rows"], body["bytes"]) == (False, [], [], None, None)
    assert body["pipeline"] == {"id": pipeline["id"], "name": "copy"}


def test_the_catalog_needs_pipelines_view_too(client, user, live_pg, new_client, api_engine):
    # Which tables pipelines write is pipeline information, gated as /targets is.
    from tests.api.test_connection_access import _user_with_role

    login(client, user)
    _, dst, _ = _catalog_setup(client, live_pg)
    role = client.post("/roles", json={"name": "browsers", "permissions": ["connections:use", "connections:view"]})
    assert role.status_code == 201, role.text
    browser = new_client()
    login(browser, _user_with_role(api_engine, user.tenant_id, role.json()["id"], "browser@b.com"))

    got = browser.get(f"/connections/{dst}/table", params={"namespace": "wh", "name": "people_copy"})

    assert got.status_code == 403


def test_the_catalog_is_for_destinations_only(client, user, live_pg):
    login(client, user)
    src = _live_conn(client, live_pg)

    got = client.get(f"/connections/{src}/table", params={"namespace": "public", "name": "people"})

    assert got.status_code == 400


def test_the_catalog_needs_a_login(client):
    conn = uuid.uuid4()
    assert client.get(f"/connections/{conn}/table", params={"namespace": "public", "name": "t"}).status_code == 401


# --- a connection that is a source, a destination or both ---


def test_a_connection_can_be_both_a_source_and_a_destination(client, user):
    login(client, user)
    r = client.post("/connections", json={**_PG, "roles": ["destination", "source", "source"]})
    assert r.status_code == 201, r.text
    assert r.json()["roles"] == ["source", "destination"]
    assert client.get(f"/connections/{r.json()['id']}").json()["roles"] == ["source", "destination"]


def test_a_connection_has_at_least_one_role(client, user):
    login(client, user)
    assert client.post("/connections", json={**_PG, "roles": []}).status_code == 422
    assert client.post("/connections", json={**_PG, "roles": ["sink"]}).status_code == 422


def test_a_both_connection_takes_each_role_s_settings(client, user):
    # page_size is the SQL Server source's alone: a destination refuses it, a both connection
    # keeps it (and the destination never sees it, validation.settings_for).
    login(client, user)
    sql = {
        "name": "sql",
        "connector": "azuresql",
        "config": {
            "server": "s",
            "database": "d",
            "user": "u",
            "password": "p",
            "page_size": 500,
        },
    }
    assert client.post("/connections", json={**sql, "roles": ["destination"]}).status_code == 400
    r = client.post("/connections", json={**sql, "roles": ["source", "destination"]})
    assert r.status_code == 201, r.text
    assert r.json()["config"]["page_size"] == 500


def test_a_role_can_be_added_without_re_entering_the_password(client, user):
    login(client, user)
    created = client.post("/connections", json=_PG).json()
    r = client.patch(
        f"/connections/{created['id']}",
        json={
            "name": "prod-pg",
            "roles": ["source", "destination"],
            "config": created["config"],
        },
    )
    assert r.status_code == 200, r.text
    assert r.json()["roles"] == ["source", "destination"]
    assert r.json()["config"]["password"] == created["config"]["password"]
    # Omitted, the roles are kept.
    r = client.patch(f"/connections/{created['id']}", json={"name": "renamed", "config": created["config"]})
    assert r.json()["roles"] == ["source", "destination"]


def test_a_role_pipelines_use_cannot_be_taken_away(client, user):
    login(client, user)
    both = client.post("/connections", json={**_PG, "roles": ["source", "destination"]}).json()
    dst = client.post("/connections", json=_WH).json()
    _pipeline_using(client, both["id"], dst["id"])

    r = client.patch(
        f"/connections/{both['id']}",
        json={
            "name": "prod-pg",
            "roles": ["destination"],
            "config": both["config"],
        },
    )
    assert r.status_code == 409, r.text
    assert r.json()["detail"] == ("Used as a source by pipelines: uses-it. Delete them first, or keep it a source.")
    assert client.get(f"/connections/{both['id']}").json()["roles"] == ["source", "destination"]
    # The role no pipeline uses can go.
    r = client.patch(
        f"/connections/{both['id']}",
        json={
            "name": "prod-pg",
            "roles": ["source"],
            "config": both["config"],
        },
    )
    assert r.status_code == 200, r.text
    assert r.json()["roles"] == ["source"]


def test_a_both_connection_names_the_role_whose_namespaces_it_lists(client, user):
    login(client, user)
    both = client.post("/connections", json={**_PG, "roles": ["source", "destination"]}).json()
    src = client.post("/connections", json={**_PG, "name": "src"}).json()
    r = client.get(f"/connections/{both['id']}/namespaces")
    assert r.status_code == 400
    assert "both a source and a destination" in r.json()["detail"]
    r = client.get(f"/connections/{src['id']}/namespaces", params={"role": "destination"})
    assert r.status_code == 400
    assert r.json()["detail"] == "The connection is not a destination"
    assert client.get(f"/connections/{both['id']}/namespaces", params={"role": "sink"}).status_code == 422


def test_a_both_connection_is_tested_as_each_role(client, user, mocker):
    login(client, user)
    both = client.post("/connections", json={**_PG, "roles": ["source", "destination"]}).json()
    tried = []
    mocker.patch(
        "ferryman.connectors.sources.postgres.PostgresSource.connect",
        side_effect=lambda config: tried.append("source"),
    )
    mocker.patch("ferryman.connectors.sources.postgres.PostgresSource.close")
    mocker.patch("ferryman.connectors.sources.postgres.PostgresSource.access_checks", return_value=[])
    mocker.patch(
        "ferryman.connectors.destinations.postgres.PostgresDestination.connect",
        side_effect=OSError("refused"),
    )
    r = client.post(f"/connections/{both['id']}/test")
    assert (r.json()["ok"], r.json()["error"]) == (False, "As a destination: refused")
    assert tried == ["source"]


@pytest.mark.parametrize("name", ["", "   ", "x" * 256])
def test_a_connection_name_is_1_to_255_characters_once_trimmed(client, user, name):
    login(client, user)
    assert client.post("/connections", json={**_PG, "name": name}).status_code == 422
    created = client.post("/connections", json={**_PG, "name": "  prod  "})
    assert created.status_code == 201, created.text
    assert created.json()["name"] == "prod"
    r = client.patch(f"/connections/{created.json()['id']}", json={"name": name, "config": created.json()["config"]})
    assert r.status_code == 422


def test_two_connections_cannot_share_a_name(client, user):
    # The wizard's pickers and the pipeline page show connections by name alone.
    login(client, user)
    assert client.post("/connections", json=_PG).status_code == 201
    r = client.post("/connections", json=_PG)
    assert (r.status_code, r.json()["detail"]) == (409, "A connection named prod-pg already exists")
    other = client.post("/connections", json={**_PG, "name": "other"}).json()
    r = client.patch(f"/connections/{other['id']}", json={"name": "prod-pg", "config": other["config"]})
    assert (r.status_code, r.json()["detail"]) == (409, "A connection named prod-pg already exists")
    # A new password and access roles both flush the session before the commit (Copilot, #155).
    for extra in ({"config": {**other["config"], "password": "new"}}, {"access_teams": []}):
        r = client.patch(f"/connections/{other['id']}", json={"name": "prod-pg", "config": other["config"], **extra})
        assert (r.status_code, r.json()["detail"]) == (409, "A connection named prod-pg already exists"), extra


# --- #130: an edit that moves where pipelines read or write restarts them from the beginning ---


def _pipeline_on(client, src, dst, name, stream="orders", strategy="INCREMENTAL", **extra):
    body = {
        "name": name,
        "source_connection_id": src,
        "destination_connection_id": dst,
        "stream": stream,
        "read_strategy": strategy,
        "write_mode": "MERGE",
        "delete_strategy": "IGNORE",
        "primary_key_columns": ["id"],
        "schedule_type": "MANUAL",
        **({"read_config": {"cursor_column": "updated_at"}} if strategy == "INCREMENTAL" else {}),
        **extra,
    }
    r = client.post("/pipelines", json=body)
    assert r.status_code == 201, r.text
    return r.json()


def _repoint(client, conn, **settings):
    # Changing a setting needs the password again.
    config = {**conn["config"], "password": "s3cret", **settings}
    return client.patch(f"/connections/{conn['id']}", json={"name": conn["name"], "config": config})


def test_moving_a_destination_restarts_its_pipelines_from_the_beginning(client, user, api_engine):
    # Their watermarks describe the old database: the new one would get only rows past them.
    login(client, user)
    src = client.post("/connections", json=_PG).json()
    wh = client.post("/connections", json=_WH).json()
    inc = _pipeline_on(client, src["id"], wh["id"], "inc")
    full = _pipeline_on(client, src["id"], wh["id"], "full", stream="people", strategy="FULL_LOAD")

    r = _repoint(client, wh, host="elsewhere")

    assert r.status_code == 200, r.text
    assert (r.json()["restarted"], r.json()["warnings"]) == (
        [{"id": inc["id"], "name": "inc", "ends": ["destination"], "drops_slot": False, "deletes_missing": False}],
        [],
    )
    assert client.get(f"/pipelines/{inc['id']}").json()["restart"]["from"] == "start"
    # A FULL_LOAD pipeline reads everything every run: nothing to restart.
    assert client.get(f"/pipelines/{full['id']}").json()["restart"] is None
    with Session(api_engine) as s:
        from sqlalchemy import select

        from ferryman.db.models.audit import AuditEvent

        event = s.scalars(select(AuditEvent).where(AuditEvent.action == "pipeline.restart")).one()
    assert (event.target_name, event.detail) == (
        "inc",
        {"from": "start", "because": "connection.update", "connection_id": wh["id"], "connection_name": "wh"},
    )


def test_a_new_default_schema_moves_the_pipelines_that_follow_it(client, user):
    login(client, user)
    src = client.post("/connections", json=_PG).json()
    wh = client.post("/connections", json=_WH).json()
    inc = _pipeline_on(client, src["id"], wh["id"], "inc")

    r = _repoint(client, src, schema="sales")

    assert r.json()["restarted"] == [
        {"id": inc["id"], "name": "inc", "ends": ["source"], "drops_slot": False, "deletes_missing": False}
    ]


def test_an_edit_that_moves_nothing_restarts_nothing(client, user):
    login(client, user)
    src = client.post("/connections", json=_PG).json()
    wh = client.post("/connections", json=_WH).json()
    inc = _pipeline_on(client, src["id"], wh["id"], "inc")

    renamed = client.patch(f"/connections/{wh['id']}", json={"name": "renamed", "config": wh["config"]})
    new_password = _repoint(client, wh, password="another")
    # Case and a port left at its default name the same database.
    same = _repoint(client, wh, host=" H ", port=5432)

    for r in (renamed, new_password, same):
        assert (r.status_code, r.json()["restarted"]) == (200, []), r.text
    assert client.get(f"/pipelines/{inc['id']}").json()["restart"] is None


def test_moving_onto_a_table_another_pipeline_writes_is_refused(client, user):
    login(client, user)
    src = client.post("/connections", json=_PG).json()
    wh = client.post("/connections", json=_WH).json()
    wh2 = client.post("/connections", json={**_WH, "name": "wh2", "config": {**_WH["config"], "dbname": "dw2"}}).json()
    _pipeline_on(client, src["id"], wh["id"], "a")
    _pipeline_on(client, src["id"], wh2["id"], "b")

    r = _repoint(client, wh2, dbname="dw")

    assert (r.status_code, r.json()["detail"]) == (
        409,
        "After this change b would write public.orders, which is already written by: a (through wh).",
    )
    assert client.get(f"/connections/{wh2['id']}").json()["config"]["dbname"] == "dw2"


def test_moving_a_destination_onto_the_table_its_pipeline_reads_is_refused(client, user):
    login(client, user)
    src = client.post("/connections", json=_PG).json()
    wh = client.post("/connections", json=_WH).json()
    _pipeline_on(client, src["id"], wh["id"], "inc")

    r = _repoint(client, wh, dbname=_PG["config"]["dbname"])

    assert (r.status_code, r.json()["detail"]) == (
        409,
        "After this change inc would write public.orders, the table it reads.",
    )


def test_a_move_marks_every_pipeline_it_moves_and_a_dry_run_marks_none(client, user, api_engine):
    # FULL_LOAD included: it isn't restarted, but a later switch to INCREMENTAL mustn't read a
    # checkpoint from before the move (#161).
    from sqlalchemy import select

    from ferryman.db.models.pipeline import Pipeline

    login(client, user)
    src = client.post("/connections", json=_PG).json()
    wh = client.post("/connections", json=_WH).json()
    other_wh = client.post("/connections", json={**_WH, "name": "other-wh"}).json()
    _pipeline_on(client, src["id"], wh["id"], "inc")
    _pipeline_on(client, src["id"], wh["id"], "full", stream="people", strategy="FULL_LOAD")
    _pipeline_on(client, src["id"], other_wh["id"], "stays", stream="items")

    def moved_at():
        with Session(api_engine) as s:
            return {p.name: p.moved_at for p in s.scalars(select(Pipeline))}

    assert (
        client.patch(
            f"/connections/{wh['id']}?dry_run=true",
            json={"name": wh["name"], "config": {**wh["config"], "password": "s3cret", "host": "elsewhere"}},
        ).status_code
        == 200
    )
    assert moved_at() == {"inc": None, "full": None, "stays": None}

    assert _repoint(client, wh, host="elsewhere").status_code == 200

    marked = moved_at()
    assert marked["inc"] is not None and marked["inc"] == marked["full"] and marked["stays"] is None


def test_a_move_replaces_a_retry_waiting_out_its_backoff(client, user, api_engine):
    # #126: the waiting retry read as a run in progress; it would have read the old place.
    from datetime import datetime, timedelta, timezone

    from ferryman.db.models.pipeline_run import PipelineRun
    from ferryman.enums import RunStatus

    login(client, user)
    src = client.post("/connections", json=_PG).json()
    wh = client.post("/connections", json=_WH).json()
    inc = _pipeline_on(client, src["id"], wh["id"], "inc")
    retry = uuid.uuid4()
    with Session(api_engine) as s:
        s.add(
            PipelineRun(
                id=retry,
                tenant_id=user.tenant_id,
                pipeline_id=uuid.UUID(inc["id"]),
                status=RunStatus.QUEUED,
                attempt=2,
                scheduled_for=datetime.now(timezone.utc) + timedelta(hours=1),
            )
        )
        s.commit()

    r = _repoint(client, wh, host="elsewhere")

    assert r.status_code == 200, r.text
    with Session(api_engine) as s:
        run = s.get(PipelineRun, retry)
        assert (run.status, run.error_message) == (
            RunStatus.CANCELED,
            "Canceled: the pipeline's connection was changed",
        )


def test_a_move_waits_for_a_run_in_progress(client, user, api_engine):
    from ferryman.db.models.pipeline_run import PipelineRun
    from ferryman.enums import RunStatus

    login(client, user)
    src = client.post("/connections", json=_PG).json()
    wh = client.post("/connections", json=_WH).json()
    inc = _pipeline_on(client, src["id"], wh["id"], "inc")
    with Session(api_engine) as s:
        s.add(
            PipelineRun(
                id=uuid.uuid4(),
                tenant_id=user.tenant_id,
                pipeline_id=uuid.UUID(inc["id"]),
                status=RunStatus.RUNNING,
            )
        )
        s.commit()

    r = _repoint(client, wh, host="elsewhere")

    assert r.status_code == 409
    assert r.json()["detail"].startswith("This change moves pipelines with a run in progress: inc.")
    assert client.get(f"/pipelines/{inc['id']}").json()["restart"] is None


def test_moving_a_cdc_source_drops_its_slot_on_the_old_server(client, user, mocker):
    # The slot would keep holding the old server's WAL: no cleanup on the new server reaches it.
    from ferryman.connectors.sources.postgres import PostgresSource

    connected = mocker.patch.object(PostgresSource, "connect")
    cleanup = mocker.patch.object(PostgresSource, "drop_slots", return_value={})
    mocker.patch.object(PostgresSource, "close")
    login(client, user)
    src = client.post("/connections", json=_PG).json()
    wh = client.post("/connections", json=_WH).json()
    cdc = _pipeline_on(client, src["id"], wh["id"], "cdc", strategy="CDC")
    other = _pipeline_on(client, src["id"], wh["id"], "other-cdc", stream="people", strategy="CDC")

    r = client.patch(
        f"/connections/{src['id']}",
        json={
            "name": src["name"],
            "config": {**src["config"], "password": "s3cret", "host": "new-host"},
            "roles": ["source"],
        },
    )

    assert (r.status_code, r.json()["warnings"]) == (200, []), r.text
    assert {(p["name"], p["drops_slot"]) for p in r.json()["restarted"]} == {("cdc", True), ("other-cdc", True)}
    # With its own password, whose secret the save deleted.
    assert {k: connected.call_args.args[0][k] for k in ("host", "password")} == {"host": "h", "password": "s3cret"}
    (dropped,) = cleanup.call_args.args
    assert dropped == sorted([uuid.UUID(cdc["id"]).hex, uuid.UUID(other["id"]).hex])


def test_a_move_reads_a_secret_store_only_once_it_is_saved(client, user, api_engine, mocker):
    # The vault answers when it likes, and the change held its connection and pipelines meanwhile.
    from sqlalchemy import event

    from ferryman import secret_stores
    from ferryman.connectors.sources.postgres import PostgresSource

    connected = mocker.patch.object(PostgresSource, "connect")
    mocker.patch.object(PostgresSource, "drop_slots", return_value={})
    mocker.patch.object(PostgresSource, "close")
    login(client, user)
    store = client.post(
        "/secret-stores",
        json={
            "name": "Vault",
            "type": "azure_key_vault",
            "settings": {"vault": "prod-vault"},
            "sign_in": "host",
            "allowed_names": ["db-*"],
        },
    ).json()
    named = secret_stores.ref(uuid.UUID(store["id"]), "db-password")
    src = client.post("/connections", json={**_PG, "config": {**_PG["config"], "password": named}}).json()
    wh = client.post("/connections", json=_WH).json()
    _pipeline_on(client, src["id"], wh["id"], "cdc", strategy="CDC")

    commits, read_after = [], []
    event.listen(api_engine, "commit", commits.append)

    def read(self, store_id, name):
        read_after.append(len(commits))
        return "from-the-vault"

    mocker.patch.object(secret_stores.Reader, "read", read)
    r = client.patch(
        f"/connections/{src['id']}",
        json={"name": src["name"], "config": {**src["config"], "password": named, "host": "new-host"}},
    )
    assert (r.status_code, r.json()["warnings"]) == (200, []), r.text
    assert read_after == [1]
    old = connected.call_args.args[0]
    assert (old["host"], old["password"]) == ("h", "from-the-vault")


def test_a_slot_the_old_server_would_not_drop_is_a_warning(client, user, mocker):
    # The drop failed without raising (#160). Only CDC pipelines' slots are reported: one that left
    # CDC may have had its slot dropped by a run already.
    from ferryman.connectors.sources.postgres import PostgresSource

    mocker.patch.object(PostgresSource, "connect")
    mocker.patch.object(PostgresSource, "close")
    login(client, user)
    src = client.post("/connections", json=_PG).json()
    wh = client.post("/connections", json=_WH).json()
    cdc = _pipeline_on(client, src["id"], wh["id"], "cdc", strategy="CDC")
    busy = _pipeline_on(client, src["id"], wh["id"], "busy", stream="people", strategy="CDC")
    inc = _pipeline_on(client, src["id"], wh["id"], "inc", stream="items")
    left = {
        uuid.UUID(p["id"]).hex: why
        for p, why in [(cdc, "permission denied"), (busy, "it is in use"), (inc, "permission denied")]
    }
    mocker.patch.object(PostgresSource, "drop_slots", return_value=left)

    r = _repoint(client, src, host="new-host")

    assert r.status_code == 200, r.text
    assert sorted(r.json()["warnings"]) == sorted(
        f"The replication slots dr_slot_{uuid.UUID(p['id']).hex} on the old server could not be dropped ({why}). "
        "Drop them there with pg_drop_replication_slot, or they keep holding its WAL."
        for p, why in [(cdc, "permission denied"), (busy, "it is in use")]
    )


def test_an_old_server_that_cannot_be_reached_leaves_a_warning_and_the_change_saved(client, user, mocker):
    from ferryman.connectors.sources.postgres import PostgresSource

    mocker.patch.object(PostgresSource, "connect", side_effect=ConnectionError("could not connect to server"))
    mocker.patch.object(PostgresSource, "close")
    login(client, user)
    src = client.post("/connections", json=_PG).json()
    wh = client.post("/connections", json=_WH).json()
    cdc = _pipeline_on(client, src["id"], wh["id"], "cdc", strategy="CDC")

    r = _repoint(client, src, host="new-host")

    assert r.status_code == 200, r.text
    slot = f"dr_slot_{uuid.UUID(cdc['id']).hex}"
    assert r.json()["warnings"] == [
        f"The replication slots {slot} on the old server could not be dropped (could not connect to server). "
        "Drop them there with pg_drop_replication_slot, or they keep holding its WAL."
    ]
    assert client.get(f"/connections/{src['id']}").json()["config"]["host"] == "new-host"
    assert client.get(f"/pipelines/{cdc['id']}").json()["restart"]["from"] == "start"


def test_a_dry_run_says_what_a_change_would_restart_and_saves_nothing(client, user, api_engine, mocker):
    # The edit form asks with it first, and confirms a change that restarts pipelines.
    from ferryman.connectors.sources.postgres import PostgresSource

    connected = mocker.patch.object(PostgresSource, "connect")
    login(client, user)
    src = client.post("/connections", json=_PG).json()
    wh = client.post("/connections", json=_WH).json()
    cdc = _pipeline_on(client, src["id"], wh["id"], "cdc", strategy="CDC")
    config = {**src["config"], "password": "s3cret", "host": "new-host"}

    r = client.patch(f"/connections/{src['id']}?dry_run=true", json={"name": "renamed", "config": config})

    assert r.status_code == 200, r.text
    assert r.json()["restarted"] == [
        {"id": cdc["id"], "name": "cdc", "ends": ["source"], "drops_slot": True, "deletes_missing": False}
    ]
    assert (r.json()["name"], r.json()["config"]["host"]) == ("prod-pg", "h")
    assert client.get(f"/connections/{src['id']}").json()["config"] == src["config"]
    assert client.get(f"/pipelines/{cdc['id']}").json()["restart"] is None
    connected.assert_not_called()
    with Session(api_engine) as s:
        from sqlalchemy import func, select

        from ferryman.db.models.audit import AuditEvent

        actions = select(func.count()).where(AuditEvent.action.in_(["connection.update", "pipeline.restart"]))
        assert s.scalar(actions) == 0


def test_a_dry_run_refuses_what_saving_would(client, user):
    login(client, user)
    src = client.post("/connections", json=_PG).json()
    wh = client.post("/connections", json=_WH).json()
    _pipeline_on(client, src["id"], wh["id"], "inc")
    other = client.post(
        "/connections", json={**_WH, "name": "other", "config": {**_WH["config"], "dbname": "x"}}
    ).json()

    clash = client.patch(f"/connections/{other['id']}?dry_run=true", json={"name": "wh", "config": other["config"]})
    own = client.patch(
        f"/connections/{wh['id']}?dry_run=true",
        json={
            "name": "wh",
            "config": {**wh["config"], "password": "s3cret", "dbname": _PG["config"]["dbname"]},
        },
    )

    assert (clash.status_code, clash.json()["detail"]) == (409, "A connection named wh already exists")
    assert (own.status_code, own.json()["detail"]) == (
        409,
        "After this change inc would write public.orders, the table it reads.",
    )


def test_an_edit_that_would_stop_a_pipeline_naming_its_own_schema_is_refused(client, user):
    # Copilot on #159: the pipeline names sales, so setting the connection to archive moved
    # nothing, and every run would have ended CONFIG_ERROR.
    login(client, user)
    src = client.post("/connections", json=_PG).json()
    wh = client.post("/connections", json=_WH).json()
    _pipeline_on(client, src["id"], wh["id"], "inc", read_config={"cursor_column": "updated_at", "namespace": "sales"})

    refused = _repoint(client, src, schema="archive")
    same = _repoint(client, src, schema="sales")

    assert (refused.status_code, refused.json()["detail"]) == (
        409,
        "After this change inc could not run: The connection is set to schema 'archive' but the pipeline asks for 'sales'.",
    )
    assert (same.status_code, same.json()["restarted"]) == (200, [])


def test_a_save_must_restart_exactly_the_pipelines_confirmed(client, user, api_engine):
    from sqlalchemy import select

    from ferryman.db.models.audit import AuditEvent

    login(client, user)
    src = client.post("/connections", json=_PG).json()
    wh = client.post("/connections", json=_WH).json()
    inc = _pipeline_on(client, src["id"], wh["id"], "inc")
    config = {**wh["config"], "password": "s3cret", "host": "elsewhere"}

    unconfirmed = client.patch(
        f"/connections/{wh['id']}", json={"name": "wh", "config": config, "confirmed_restarts": []}
    )
    confirmed = client.patch(
        f"/connections/{wh['id']}", json={"name": "wh", "config": config, "confirmed_restarts": [inc["id"]]}
    )

    assert (unconfirmed.status_code, unconfirmed.json()["detail"]) == (
        409,
        "The pipelines this change restarts are not the ones confirmed: look at the change again.",
    )
    assert confirmed.json()["restarted"][0]["id"] == inc["id"]
    with Session(api_engine) as s:
        event = s.scalars(select(AuditEvent).where(AuditEvent.action == "connection.update")).one()
    assert event.detail == {"fields": ["config", "name"]}


def test_a_database_name_that_differs_only_in_case_is_another_database(client, user):
    # Postgres's database names are case-sensitive: Copilot on #159.
    login(client, user)
    src = client.post("/connections", json=_PG).json()
    wh = client.post("/connections", json=_WH).json()
    inc = _pipeline_on(client, src["id"], wh["id"], "inc")

    r = _repoint(client, wh, dbname="DW")

    assert [p["id"] for p in r.json()["restarted"]] == [inc["id"]]


def test_a_cdc_source_moved_to_another_schema_keeps_its_slot(client, user, mocker):
    # Same server, same database: the next run takes the slot back, so dropping it would only
    # force another snapshot.
    from ferryman.connectors.sources.postgres import PostgresSource

    connected = mocker.patch.object(PostgresSource, "connect")
    login(client, user)
    src = client.post("/connections", json=_PG).json()
    wh = client.post("/connections", json=_WH).json()
    cdc = _pipeline_on(client, src["id"], wh["id"], "cdc", strategy="CDC")

    r = _repoint(client, src, schema="sales")

    assert r.json()["restarted"] == [
        {"id": cdc["id"], "name": "cdc", "ends": ["source"], "drops_slot": False, "deletes_missing": False}
    ]
    connected.assert_not_called()


def test_a_move_forgets_the_columns_the_old_place_was_missing(client, user, api_engine):
    from ferryman.db.models.pipeline import Pipeline

    login(client, user)
    src = client.post("/connections", json=_PG).json()
    wh = client.post("/connections", json=_WH).json()
    full = _pipeline_on(client, src["id"], wh["id"], "full", strategy="FULL_LOAD")
    with Session(api_engine) as s:
        s.get(Pipeline, uuid.UUID(full["id"])).columns_not_in_source = ["legacy"]
        s.commit()

    _repoint(client, wh, host="elsewhere")

    with Session(api_engine) as s:
        assert s.get(Pipeline, uuid.UUID(full["id"])).columns_not_in_source is None


def test_a_move_s_restart_cannot_be_canceled_or_swapped_for_a_past_run(client, user):
    login(client, user)
    src = client.post("/connections", json=_PG).json()
    wh = client.post("/connections", json=_WH).json()
    inc = _pipeline_on(client, src["id"], wh["id"], "inc")
    _repoint(client, wh, host="elsewhere")

    cancel = client.delete(f"/pipelines/{inc['id']}/restart")
    from_run = client.put(f"/pipelines/{inc['id']}/restart", json={"from": "run", "run_id": str(uuid.uuid4())})
    from_start = client.put(f"/pipelines/{inc['id']}/restart", json={"from": "start"})

    assert cancel.status_code == 409 and "connection moved" in cancel.json()["detail"]
    assert from_run.status_code == 409 and "connection moved" in from_run.json()["detail"]
    assert from_start.status_code == 200
    assert client.get(f"/pipelines/{inc['id']}").json()["restart"]["because"] == "connection"


def test_a_move_cleans_up_after_every_source_pipeline_but_warns_only_for_cdc(client, user, mocker):
    # One switched off CDC may not have had the run that drops its slot (Copilot on #159): it is
    # cleaned up too, and a failure there, where there may be nothing to drop, isn't reported.
    from ferryman.connectors.sources.postgres import PostgresSource

    connected = mocker.patch.object(PostgresSource, "connect", side_effect=ConnectionError("gone"))
    mocker.patch.object(PostgresSource, "close")
    login(client, user)
    src = client.post("/connections", json=_PG).json()
    wh = client.post("/connections", json=_WH).json()
    inc = _pipeline_on(client, src["id"], wh["id"], "inc")

    r = _repoint(client, src, host="new-host")

    assert (r.json()["restarted"][0]["id"], r.json()["restarted"][0]["drops_slot"]) == (inc["id"], False)
    assert r.json()["warnings"] == []
    connected.assert_called_once()


def test_a_source_without_replication_slots_never_says_it_drops_one(client, user):
    # Blob Storage's CDC reads Delta's change feed.
    login(client, user)
    lake = client.post(
        "/connections",
        json={
            "name": "lake",
            "roles": ["source"],
            "connector": "azureblob",
            "config": {"account": "lakeacct", "container": "raw", "sas_token": "sv=1&sig=x"},
        },
    ).json()
    wh = client.post("/connections", json=_WH).json()
    p = _pipeline_on(
        client,
        lake["id"],
        wh["id"],
        "delta-cdc",
        stream="orders",
        strategy="CDC",
        read_config={"options": {"file_format": "delta"}},
    )
    config = {**lake["config"], "sas_token": "sv=2&sig=y", "account": "otheracct"}

    r = client.patch(f"/connections/{lake['id']}?dry_run=true", json={"name": "lake", "config": config})

    assert r.json()["restarted"] == [
        {"id": p["id"], "name": "delta-cdc", "ends": ["source"], "drops_slot": False, "deletes_missing": False}
    ]


def test_a_move_forgets_a_capped_pass_in_progress(client, user, api_engine):
    from ferryman.db.models.pipeline import Pipeline

    login(client, user)
    src = client.post("/connections", json=_PG).json()
    wh = client.post("/connections", json=_WH).json()
    inc = _pipeline_on(client, src["id"], wh["id"], "inc")
    with Session(api_engine) as s:
        s.get(Pipeline, uuid.UUID(inc["id"])).backfill = {"rows": 1000}
        s.commit()

    _repoint(client, wh, host="elsewhere")

    with Session(api_engine) as s:
        assert s.get(Pipeline, uuid.UUID(inc["id"])).backfill is None


def test_a_move_says_when_a_restart_deletes_rows_the_new_source_lacks(client, user):
    # CDC with HARD_DELETE: its restart snapshots the new source whole (Copilot on #159).
    login(client, user)
    src = client.post("/connections", json=_PG).json()
    wh = client.post("/connections", json=_WH).json()
    _pipeline_on(client, src["id"], wh["id"], "cdc", strategy="CDC", delete_strategy="HARD_DELETE")

    r = client.patch(
        f"/connections/{src['id']}?dry_run=true",
        json={
            "name": src["name"],
            "config": {**src["config"], "password": "s3cret", "schema": "sales"},
        },
    )

    assert r.json()["restarted"][0]["deletes_missing"] is True


def test_a_move_onto_a_name_the_destination_would_cut_is_refused(client, user):
    # Postgres cuts names at 63 bytes, so the collision check would compare the wrong name.
    login(client, user)
    src = client.post("/connections", json=_PG).json()
    wh = client.post("/connections", json=_WH).json()
    _pipeline_on(client, src["id"], wh["id"], "inc")

    r = _repoint(client, wh, schema="s" * 64)

    assert r.status_code == 409
    assert r.json()["detail"].startswith("After this change inc could not run:")
    assert "63" in r.json()["detail"]


def test_a_connection_is_created_with_a_limit_on_runs_at_once(client, user):
    login(client, user)
    r = client.post("/connections", json={**_PG, "max_concurrent_runs": 3})
    assert r.status_code == 201, r.text
    assert r.json()["max_concurrent_runs"] == 3
    assert client.get(f"/connections/{r.json()['id']}").json()["max_concurrent_runs"] == 3
    assert client.get("/connections").json()[0]["max_concurrent_runs"] == 3


def test_a_connection_has_no_run_limit_unless_given_one(client, user):
    login(client, user)
    assert client.post("/connections", json=_PG).json()["max_concurrent_runs"] is None


@pytest.mark.parametrize("bad", [0, -1, 1001, "3", 2.5, True])
def test_a_run_limit_outside_1_to_1000_is_refused(bad, client, user):
    login(client, user)
    assert client.post("/connections", json={**_PG, "max_concurrent_runs": bad}).status_code == 422
    created = client.post("/connections", json=_PG).json()
    body = {"name": created["name"], "config": created["config"], "max_concurrent_runs": bad}
    assert client.patch(f"/connections/{created['id']}", json=body).status_code == 422
    assert client.get(f"/connections/{created['id']}").json()["max_concurrent_runs"] is None


@pytest.mark.parametrize("limit", [1, 1000])
def test_a_run_limit_at_either_bound_is_taken(limit, client, user):
    login(client, user)
    assert (
        client.post("/connections", json={**_PG, "max_concurrent_runs": limit}).json()["max_concurrent_runs"] == limit
    )


def test_an_update_sets_and_clears_the_run_limit(client, user):
    login(client, user)
    created = client.post("/connections", json=_PG).json()
    same = {"name": created["name"], "config": created["config"]}

    r = client.patch(f"/connections/{created['id']}", json={**same, "max_concurrent_runs": 5})
    assert r.status_code == 200, r.text
    assert r.json()["max_concurrent_runs"] == 5

    r = client.patch(f"/connections/{created['id']}", json={**same, "max_concurrent_runs": None})
    assert r.status_code == 200, r.text
    assert r.json()["max_concurrent_runs"] is None
    assert client.get(f"/connections/{created['id']}").json()["max_concurrent_runs"] is None


def test_an_update_without_the_run_limit_keeps_it(client, user):
    login(client, user)
    created = client.post("/connections", json={**_PG, "max_concurrent_runs": 4}).json()
    r = client.patch(f"/connections/{created['id']}", json={"name": "renamed", "config": created["config"]})
    assert r.status_code == 200, r.text
    assert r.json()["max_concurrent_runs"] == 4


def test_changing_only_the_run_limit_needs_no_secret_and_restarts_nothing(client, user):
    login(client, user)
    src = client.post("/connections", json=_PG).json()
    wh = client.post("/connections", json=_WH).json()
    cdc = _pipeline_on(client, src["id"], wh["id"], "inc")
    r = client.patch(
        f"/connections/{src['id']}",
        json={"name": src["name"], "config": src["config"], "max_concurrent_runs": 2},
    )
    assert r.status_code == 200, r.text
    assert r.json()["restarted"] == []
    assert r.json()["config"]["password"] == src["config"]["password"]
    assert client.get(f"/pipelines/{cdc['id']}").json()["restart"] is None


def test_a_dry_run_checks_the_run_limit_and_saves_nothing(client, user):
    login(client, user)
    created = client.post("/connections", json=_PG).json()
    same = {"name": created["name"], "config": created["config"]}

    r = client.patch(f"/connections/{created['id']}?dry_run=true", json={**same, "max_concurrent_runs": 7})
    assert r.status_code == 200, r.text
    assert client.get(f"/connections/{created['id']}").json()["max_concurrent_runs"] is None

    r = client.patch(f"/connections/{created['id']}?dry_run=true", json={**same, "max_concurrent_runs": 0})
    assert r.status_code == 422


def test_the_audit_event_names_the_run_limit_and_not_its_value(client, user, api_engine):
    from sqlalchemy import select

    from ferryman.db.models.audit import AuditEvent

    login(client, user)
    created = client.post("/connections", json=_PG).json()
    body = {"name": created["name"], "config": created["config"], "max_concurrent_runs": 437}
    assert client.patch(f"/connections/{created['id']}", json=body).status_code == 200
    with Session(api_engine) as s:
        event = s.scalars(select(AuditEvent).where(AuditEvent.action == "connection.update")).one()
    assert "max_concurrent_runs" in event.detail["fields"]
    assert "437" not in str(event.detail)


def test_an_edit_of_the_run_limit_takes_the_lock_claims_count_under(client, user, mocker):
    # So a claim counting against the old limit commits before the new one is saved, and none
    # counts against a limit an uncommitted edit is about to replace.
    login(client, user)
    created = client.post("/connections", json={**_PG, "max_concurrent_runs": 2}).json()
    same = {"name": created["name"], "config": created["config"]}
    lock = mocker.spy(connections_service.run_limits, "lock")

    assert client.patch(f"/connections/{created['id']}", json={**same, "name": "renamed"}).status_code == 200
    assert lock.call_count == 0

    assert client.patch(f"/connections/{created['id']}", json={**same, "max_concurrent_runs": 1}).status_code == 200
    assert lock.call_count == 1
    assert [str(i) for i in lock.call_args.args[1]] == [created["id"]]
