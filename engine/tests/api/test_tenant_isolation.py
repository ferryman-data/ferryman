import uuid

import pytest
from sqlalchemy.orm import Session

from ferryman.api.security import hash_password
from ferryman.db.models.tenant import Tenant
from ferryman.db.models.user import User
from ferryman.enums import UserRole

# L-20: no test sent one tenant's ids to another tenant's session. Every route that takes
# an id must answer as if the object did not exist, and change nothing.

_CFG = {"host": "h", "dbname": "d", "user": "u", "password": "p"}


@pytest.fixture
def victim(client, user, member):
    client.post("/auth/login", json={"email": user.email, "password": user.password})
    src = client.post(
        "/connections",
        json={
            "name": "s",
            "roles": ["source"],
            "connector": "postgres",
            "config": _CFG,
        },
    ).json()
    dst = client.post(
        "/connections",
        json={
            "name": "d",
            "roles": ["destination"],
            "connector": "postgres",
            "config": {**_CFG, "dbname": "dw"},
        },
    ).json()
    pipeline = client.post(
        "/pipelines",
        json={
            "name": "p",
            "source_connection_id": src["id"],
            "destination_connection_id": dst["id"],
            "stream": "orders",
            "read_strategy": "FULL_LOAD",
            "write_mode": "MERGE",
            "delete_strategy": "IGNORE",
            "primary_key_columns": ["id"],
            "schedule_type": "MANUAL",
            "schedule_config": {},
        },
    ).json()
    run = client.post(f"/pipelines/{pipeline['id']}/runs").json()
    return {"src": src, "dst": dst, "pipeline": pipeline, "run": run, "member": str(member.id)}


@pytest.fixture
def intruder(api_engine, new_client):
    with Session(api_engine) as s:
        other = Tenant(id=uuid.uuid4(), name="intruder")
        s.add(other)
        s.flush()
        s.add(
            User(
                id=uuid.uuid4(),
                tenant_id=other.id,
                email="intruder@x.com",
                password_hash=hash_password("pw"),
                role=UserRole.ADMIN,
            )
        )
        s.commit()
    c = new_client()
    assert c.post("/auth/login", json={"email": "intruder@x.com", "password": "pw"}).status_code == 200
    return c


_BY_ID = [
    ("GET", "/connections/{src}", None),
    ("PATCH", "/connections/{src}", {"name": "x", "config": _CFG}),
    ("POST", "/connections/{src}/test", None),
    ("GET", "/connections/{src}/streams", None),
    ("GET", "/connections/{src}/stream-folders", None),
    ("GET", "/connections/{src}/streams/orders/schema", None),
    ("DELETE", "/connections/{dst}", None),
    ("GET", "/pipelines/{pipeline}", None),
    ("PATCH", "/pipelines/{pipeline}", {"name": "x"}),
    ("POST", "/pipelines/{pipeline}/pause", None),
    ("POST", "/pipelines/{pipeline}/resume", None),
    ("POST", "/pipelines/{pipeline}/disable", None),
    ("POST", "/pipelines/{pipeline}/enable", None),
    ("GET", "/pipelines/{pipeline}/runs", None),
    ("POST", "/pipelines/{pipeline}/runs", None),
    ("DELETE", "/pipelines/{pipeline}", None),
    ("POST", "/runs/{run}/cancel", None),
    ("PATCH", "/users/{member}", {"password": "new-password"}),
    ("PUT", "/users/{member}/role", {"role": "ADMIN"}),
    ("DELETE", "/users/{member}", None),
]


@pytest.mark.parametrize("method, path, body", _BY_ID)
def test_another_tenants_ids_are_not_found(victim, intruder, method, path, body):
    ids = {k: (v if isinstance(v, str) else v["id"]) for k, v in victim.items()}
    r = intruder.request(method, path.format(**ids), json=body)
    assert r.status_code == 404, r.text


@pytest.mark.parametrize("route", ["/pipelines", "/pipelines/validate"])
def test_a_pipeline_cannot_reference_another_tenants_connections(victim, intruder, route):
    def attempt(src, dst):
        return intruder.post(
            route,
            json={
                "name": "stolen",
                "source_connection_id": src,
                "destination_connection_id": dst,
                "stream": "orders",
                "read_strategy": "FULL_LOAD",
                "write_mode": "MERGE",
                "delete_strategy": "IGNORE",
                "primary_key_columns": ["id"],
                "schedule_type": "MANUAL",
                "schedule_config": {},
            },
        )

    theirs = attempt(victim["src"]["id"], victim["dst"]["id"])
    missing = attempt(str(uuid.uuid4()), str(uuid.uuid4()))
    # Answered exactly like ids that don't exist, so the answer reveals nothing.
    assert theirs.status_code >= 400
    assert (theirs.status_code, theirs.json()) == (missing.status_code, missing.json())
    assert intruder.get("/pipelines").json() == []


def test_listings_show_only_the_callers_tenant(victim, intruder):
    assert intruder.get("/connections").json() == []
    assert intruder.get("/pipelines").json() == []
    assert intruder.get("/runs").json()["items"] == []
    assert intruder.get(f"/runs?pipeline_id={victim['pipeline']['id']}").json()["items"] == []
    assert [u["email"] for u in intruder.get("/users").json()] == ["intruder@x.com"]


def test_nothing_the_intruder_tried_changed_anything(victim, intruder, client):
    ids = {k: (v if isinstance(v, str) else v["id"]) for k, v in victim.items()}
    for method, path, body in _BY_ID:
        intruder.request(method, path.format(**ids), json=body)
    pipeline = client.get(f"/pipelines/{ids['pipeline']}").json()
    assert (pipeline["name"], pipeline["status"]) == ("p", "ACTIVE")
    assert client.get(f"/connections/{ids['dst']}").status_code == 200
    run = client.get(f"/pipelines/{ids['pipeline']}/runs").json()["items"][0]
    assert run["status"] == "QUEUED"
    assert ids["member"] in [u["id"] for u in client.get("/users").json()]
