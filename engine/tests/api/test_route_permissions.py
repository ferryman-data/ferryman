import uuid

import pytest
from fastapi.routing import APIRoute
from tests.api.conftest import login

from ferryman.api.app import create_app
from ferryman.api.deps import current_principal, current_user
from ferryman.enums import UserRole
from ferryman.permissions import KEY_GRANTABLE, ROLE_PERMISSIONS

# The one table that says who may call what. Changing a route's permission means changing this,
# on purpose.
EXPECTED = {
    ("POST", "/connections"): {"connections:create"},
    ("GET", "/connections"): {"connections:view"},
    ("GET", "/connections/access-teams"): {"connections:view"},
    ("GET", "/connections/cloud-credentials"): {"connections:view"},
    ("GET", "/connections/secret-stores"): {"connections:view"},
    ("GET", "/connections/{conn_id}"): {"connections:view"},
    ("PATCH", "/connections/{conn_id}"): {"connections:update"},
    ("DELETE", "/connections/{conn_id}"): {"connections:delete"},
    # The least it needs. Which more (create, or update and the connection's own access) depends on
    # the body, so it is decided in the route: tests/api/test_connection_check.py.
    ("POST", "/connections/check"): {"connections:view"},
    ("POST", "/connections/{conn_id}/test"): {"connections:test"},
    ("POST", "/connections/{conn_id}/pause"): {"connections:update"},
    ("POST", "/connections/{conn_id}/resume"): {"connections:update"},
    ("POST", "/connections/{conn_id}/disable"): {"connections:update"},
    ("POST", "/connections/{conn_id}/enable"): {"connections:update"},
    ("GET", "/connections/{conn_id}/streams"): {"connections:use"},
    ("GET", "/connections/{conn_id}/stream-folders"): {"connections:use"},
    ("GET", "/connections/{conn_id}/streams/{stream:path}/schema"): {"connections:use"},
    ("GET", "/connections/{conn_id}/namespaces"): {"connections:use"},
    ("GET", "/connections/{conn_id}/targets"): {"connections:use", "pipelines:view"},
    ("GET", "/connections/{conn_id}/table"): {"connections:use", "pipelines:view"},
    ("POST", "/connections/{conn_id}/namespaces"): {"connections:use", "pipelines:create"},
    ("POST", "/pipelines"): {"pipelines:create", "connections:use"},
    # pipelines:create too, or pipelines:update for the pipeline the request names, decided in the
    # route: tests/api/test_connection_access.py.
    ("POST", "/pipelines/validate"): {"connections:use"},
    ("GET", "/pipelines"): {"pipelines:view"},
    ("GET", "/pipelines/{pipeline_id}"): {"pipelines:view"},
    ("PATCH", "/pipelines/{pipeline_id}"): {"pipelines:update"},
    ("POST", "/pipelines/{pipeline_id}/data-loss/acknowledge"): {"pipelines:update"},
    ("POST", "/pipelines/{pipeline_id}/pause"): {"pipelines:operate"},
    ("POST", "/pipelines/{pipeline_id}/resume"): {"pipelines:operate"},
    ("POST", "/pipelines/{pipeline_id}/disable"): {"pipelines:operate"},
    ("POST", "/pipelines/{pipeline_id}/enable"): {"pipelines:operate"},
    ("DELETE", "/pipelines/{pipeline_id}"): {"pipelines:delete"},
    ("GET", "/runs"): {"runs:view"},
    ("GET", "/runs/stats"): {"runs:view"},
    ("GET", "/runs/counts"): {"runs:view"},
    ("GET", "/runs/{run_id}"): {"runs:view"},
    ("GET", "/flow"): {"pipelines:view", "runs:view"},
    ("GET", "/pipelines/{pipeline_id}/runs"): {"runs:view"},
    ("GET", "/pipelines/{pipeline_id}/schema-changes"): {"runs:view"},
    ("GET", "/pipelines/{pipeline_id}/stats"): {"runs:view"},
    ("POST", "/pipelines/{pipeline_id}/runs"): {"pipelines:operate"},
    ("POST", "/runs/{run_id}/cancel"): {"pipelines:operate"},
    ("GET", "/jobs"): {"jobs:view"},
    # jobs:sql too when a SQL step is new or changed, decided in the route: tests/api/test_jobs.py.
    ("POST", "/jobs"): {"jobs:create", "connections:use"},
    ("GET", "/jobs/{job_id}"): {"jobs:view"},
    ("PATCH", "/jobs/{job_id}"): {"jobs:update"},
    ("POST", "/jobs/{job_id}/pause"): {"jobs:operate"},
    ("POST", "/jobs/{job_id}/resume"): {"jobs:operate"},
    ("DELETE", "/jobs/{job_id}"): {"jobs:delete"},
    ("GET", "/jobs/{job_id}/runs"): {"jobs:view"},
    ("POST", "/jobs/{job_id}/runs"): {"jobs:operate"},
    ("GET", "/job-runs/{run_id}"): {"jobs:view"},
    ("POST", "/job-runs/{run_id}/retry"): {"jobs:operate"},
    ("POST", "/job-runs/{run_id}/cancel"): {"jobs:operate"},
    ("GET", "/users"): {"users:view"},
    ("POST", "/users"): {"users:create"},
    ("PATCH", "/users/{user_id}"): {"users:update"},
    ("PUT", "/users/{user_id}/role"): {"users:set_role"},
    ("DELETE", "/users/{user_id}"): {"users:delete"},
    ("GET", "/roles"): {"roles:view"},
    ("GET", "/roles/permissions"): {"roles:view"},
    ("POST", "/roles"): {"roles:create"},
    ("PATCH", "/roles/{role_id}"): {"roles:update"},
    ("DELETE", "/roles/{role_id}"): {"roles:delete"},
    ("GET", "/teams"): {"teams:view"},
    ("POST", "/teams"): {"teams:create"},
    ("GET", "/teams/{team_id}"): {"teams:view"},
    ("PATCH", "/teams/{team_id}"): {"teams:update"},
    ("DELETE", "/teams/{team_id}"): {"teams:delete"},
    ("GET", "/audit"): {"audit:view"},
    ("GET", "/processes"): {"processes:view"},
    ("GET", "/processes/queue-wait"): {"processes:view"},
    ("GET", "/alerts/channels"): {"alerts:view"},
    ("POST", "/alerts/channels"): {"alerts:create"},
    ("PATCH", "/alerts/channels/{channel_id}"): {"alerts:update"},
    ("DELETE", "/alerts/channels/{channel_id}"): {"alerts:delete"},
    ("POST", "/alerts/channels/{channel_id}/test"): {"alerts:update"},
    ("GET", "/alerts/deliveries"): {"alerts:view"},
    ("GET", "/pipelines/{pipeline_id}/restart-points"): {"pipelines:update"},
    ("PUT", "/pipelines/{pipeline_id}/restart"): {"pipelines:update"},
    ("DELETE", "/pipelines/{pipeline_id}/restart"): {"pipelines:update"},
    ("GET", "/api-keys"): {"api_keys:view"},
    ("GET", "/api-keys/permissions"): {"api_keys:view"},
    ("GET", "/cloud-credentials"): {"cloud_credentials:view"},
    ("GET", "/cloud-credentials/access-teams"): {"cloud_credentials:view"},
    ("GET", "/cloud-credentials/{credential_id}"): {"cloud_credentials:view"},
    ("POST", "/cloud-credentials"): {"cloud_credentials:create"},
    ("PATCH", "/cloud-credentials/{credential_id}"): {"cloud_credentials:update"},
    ("DELETE", "/cloud-credentials/{credential_id}"): {"cloud_credentials:delete"},
    ("POST", "/cloud-credentials/{credential_id}/test"): {"cloud_credentials:update"},
    ("GET", "/secret-stores"): {"secret_stores:view"},
    ("GET", "/secret-stores/access-teams"): {"secret_stores:view"},
    ("GET", "/secret-stores/cloud-credentials"): {"secret_stores:view"},
    ("GET", "/secret-stores/{store_id}"): {"secret_stores:view"},
    ("POST", "/secret-stores"): {"secret_stores:create"},
    ("PATCH", "/secret-stores/{store_id}"): {"secret_stores:update"},
    ("DELETE", "/secret-stores/{store_id}"): {"secret_stores:delete"},
    ("POST", "/secret-stores/{store_id}/test"): {"secret_stores:update"},
    ("POST", "/api-keys"): {"api_keys:create"},
    ("POST", "/api-keys/{key_id}/rotate"): {"api_keys:create"},
    ("PATCH", "/api-keys/{key_id}"): {"api_keys:create"},
    ("PATCH", "/organization"): {"organization:update"},
    ("DELETE", "/api-keys/{key_id}"): {"api_keys:revoke"},
}
# Needs a login, nothing more: the shell and the catalog every signed-in user works with.
AUTHENTICATED_ONLY = {
    ("GET", "/me"),
    ("PATCH", "/me"),
    ("PUT", "/me/password"),
    ("GET", "/catalog/connectors"),
    ("GET", "/catalog/options"),
}
# Needs nothing: signing in and out, and the probes.
OPEN = {
    ("POST", "/auth/login"),
    ("POST", "/auth/logout"),
    ("GET", "/auth/methods"),
    ("GET", "/auth/sso/start"),
    ("GET", "/auth/sso/callback"),
    ("GET", "/livez"),
    ("GET", "/readyz"),
}


def _gate(route):
    permissions: set[str] = set()
    authenticated = False

    def walk(dependant):
        nonlocal authenticated
        for sub in dependant.dependencies:
            if sub.call in (current_principal, current_user):
                authenticated = True
            permissions.update(getattr(sub.call, "permissions", ()))
            walk(sub)

    walk(route.dependant)
    return permissions, authenticated


@pytest.fixture
def routes(api_engine, fernet_key):
    app = create_app(engine=api_engine, session_secret="test-secret", secret_key=fernet_key)
    found = {}
    for route in app.routes:
        if isinstance(route, APIRoute):
            for method in route.methods - {"HEAD", "OPTIONS"}:
                found[(method, route.path)] = route
    return found


def test_every_route_declares_who_may_call_it(routes):
    undeclared = sorted(
        key for key in routes if key not in EXPECTED and key not in AUTHENTICATED_ONLY and key not in OPEN
    )
    assert undeclared == [], f"no permission declared in this table for: {undeclared}"


def test_the_table_has_no_route_that_no_longer_exists(routes):
    stale = sorted(k for k in set(EXPECTED) | AUTHENTICATED_ONLY | OPEN if k not in routes)
    assert stale == []


def test_each_route_asks_for_exactly_the_permissions_in_the_table(routes):
    wrong = {}
    for key, expected in EXPECTED.items():
        permissions, authenticated = routes[key] and _gate(routes[key])
        if permissions != expected or not authenticated:
            wrong[key] = (permissions, expected, authenticated)
    assert wrong == {}


def test_the_authenticated_only_routes_ask_for_no_permission(routes):
    for key in AUTHENTICATED_ONLY:
        permissions, authenticated = _gate(routes[key])
        assert permissions == set() and authenticated, key


def test_the_open_routes_ask_for_nothing(routes):
    for key in OPEN - {("POST", "/auth/logout")}:
        permissions, _ = _gate(routes[key])
        assert permissions == set(), key


def _call(client, method, path):
    url = (
        path.replace("{conn_id}", str(uuid.uuid4()))
        .replace("{pipeline_id}", str(uuid.uuid4()))
        .replace("{run_id}", str(uuid.uuid4()))
        .replace("{user_id}", str(uuid.uuid4()))
        .replace("{role_id}", str(uuid.uuid4()))
        .replace("{key_id}", str(uuid.uuid4()))
        .replace("{channel_id}", str(uuid.uuid4()))
        .replace("{stream:path}", "orders")
    )
    return client.request(method, url, json={} if method in {"POST", "PATCH", "PUT"} else None)


@pytest.mark.parametrize("key", sorted(EXPECTED))
def test_nobody_signed_out_gets_in(client, key):
    assert _call(client, *key).status_code == 401


@pytest.mark.parametrize("key", sorted(EXPECTED))
@pytest.mark.parametrize("who, role", [("user", UserRole.ADMIN), ("member", UserRole.MEMBER)])
def test_a_role_is_refused_exactly_what_it_lacks(request, client, key, who, role):
    login(client, request.getfixturevalue(who))
    allowed = EXPECTED[key] <= ROLE_PERMISSIONS[role]

    status = _call(client, *key).status_code

    if allowed:
        assert status not in (401, 403), f"{role.value} should reach {key}, got {status}"
    else:
        assert status == 403, f"{role.value} should be refused {key}, got {status}"


@pytest.fixture
def full_key(client, user):
    # A key holding everything a key may hold.
    login(client, user)
    r = client.post("/api-keys", json={"name": "everything", "permissions": sorted(KEY_GRANTABLE)})
    assert r.status_code == 201
    client.post("/auth/logout")
    return r.json()["token"]


@pytest.mark.parametrize("key", sorted(EXPECTED))
def test_a_key_is_refused_exactly_the_identity_routes(new_client, full_key, key):
    keyed = new_client()
    keyed.headers["Authorization"] = f"Bearer {full_key}"
    status = _call(keyed, *key).status_code
    if EXPECTED[key] <= KEY_GRANTABLE:
        assert status not in (401, 403), f"a key should reach {key}, got {status}"
    else:
        assert status == 403, f"a key should be refused {key}, got {status}"


def test_the_refusal_names_the_missing_permission(client, member):
    login(client, member)
    r = client.delete(f"/pipelines/{uuid.uuid4()}")
    assert r.status_code == 403
    assert "pipelines:delete" in r.json()["detail"]


def test_the_refusal_lists_everything_missing(client, member):
    login(client, member)
    # A member lacks connections:create only; pipelines:create plus connections:use it holds.
    r = client.post("/connections", json={})
    assert "connections:create" in r.json()["detail"]


def test_a_member_can_still_build_and_run_pipelines(client, member):
    login(client, member)
    assert _call(client, "GET", "/pipelines").status_code == 200
    assert _call(client, "POST", "/pipelines").status_code == 422
    assert _call(client, "POST", "/pipelines/{pipeline_id}/pause").status_code == 404


def test_the_catalog_and_me_need_only_a_login(client, member):
    login(client, member)
    assert client.get("/me").status_code == 200
    assert client.get("/catalog/options").status_code == 200
    assert client.get("/catalog/connectors").status_code == 200


def test_me_publishes_the_permissions_the_role_holds(client, member, user):
    login(client, member)
    assert set(client.get("/me").json()["permissions"]) == set(ROLE_PERMISSIONS[UserRole.MEMBER])
    client.post("/auth/logout")
    login(client, user)
    assert set(client.get("/me").json()["permissions"]) == set(ROLE_PERMISSIONS[UserRole.ADMIN])


def test_login_returns_the_permissions_too(client, member):
    r = client.post("/auth/login", json={"email": member.email, "password": member.password})
    assert set(r.json()["permissions"]) == set(ROLE_PERMISSIONS[UserRole.MEMBER])
