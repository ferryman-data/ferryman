import uuid

import pytest
from prometheus_client import REGISTRY
from sqlalchemy import select
from sqlalchemy.orm import Session
from tests.api.conftest import login
from tests.api.test_api_keys import _bearer, _create, _key
from uvicorn.middleware.proxy_headers import ProxyHeadersMiddleware

from ferryman.api.app import create_app
from ferryman.api.throttle import KeyRateLimit
from ferryman.config import Settings
from ferryman.db.models.audit import AuditEvent


def _from(new_client, host, app=None):
    # A client at a given address, with no session and no CSRF header: only the key counts.
    return new_client(csrf=False, client=(host, 50000), app=app)


def _count(outcome):
    return REGISTRY.get_sample_value("ferryman_api_key_auth_total", {"outcome": outcome}) or 0.0


def test_a_key_works_only_from_its_allowed_addresses(client, user, api_engine, fernet_key, new_client):
    key = _key(client, user, allowed_ips=["198.51.100.0/24", "203.0.113.9"])
    for host, want in (("198.51.100.20", 200), ("203.0.113.9", 200), ("203.0.113.10", 403), ("10.0.0.1", 403)):
        assert _from(new_client, host).get("/pipelines", headers=_bearer(key["token"])).status_code == want
    r = _from(new_client, "10.0.0.1").get("/pipelines", headers=_bearer(key["token"]))
    assert r.json()["detail"] == "This API key can't be used from 10.0.0.1"


def test_a_key_with_no_list_works_from_anywhere(client, user, api_engine, fernet_key, new_client):
    key = _key(client, user)
    assert key["allowed_ips"] == []
    assert _from(new_client, "10.9.8.7").get("/pipelines", headers=_bearer(key["token"])).status_code == 200


def test_an_ipv4_client_on_an_ipv6_socket_is_matched_as_ipv4(client, user, api_engine, fernet_key, new_client):
    key = _key(client, user, allowed_ips=["198.51.100.0/24"])
    r = _from(new_client, "::ffff:198.51.100.20").get("/pipelines", headers=_bearer(key["token"]))
    assert r.status_code == 200


def test_a_client_with_no_address_is_refused_when_the_key_has_a_list(client, user, api_engine, fernet_key, new_client):
    key = _key(client, user, allowed_ips=["198.51.100.0/24"])
    # The test client's own host is "testclient", which is no address at all.
    r = _from(new_client, "testclient").get("/pipelines", headers=_bearer(key["token"]))
    assert r.status_code == 403


def test_a_refused_address_is_counted_and_spends_nothing_of_the_rate_limit(
    client, user, api_engine, fernet_key, new_client
):
    key = _key(client, user, allowed_ips=["198.51.100.0/24"])
    app = create_app(engine=api_engine, session_secret="test-secret", secret_key=fernet_key)
    app.state.key_rate_limit = KeyRateLimit(per_minute=1)
    before = _count("address")
    outside = _from(new_client, "10.0.0.1", app)
    assert [outside.get("/pipelines", headers=_bearer(key["token"])).status_code for _ in range(3)] == [403] * 3
    assert _count("address") - before == 3
    inside = _from(new_client, "198.51.100.1", app)
    assert inside.get("/pipelines", headers=_bearer(key["token"])).status_code == 200


def test_entries_are_kept_as_written_ranges_without_repeats(client, user):
    key = _key(client, user, allowed_ips=[" 203.0.113.9 ", "203.0.113.9/32", "10.1.2.3/24", "2001:db8::/32"])
    assert key["allowed_ips"] == ["203.0.113.9", "10.1.2.0/24", "2001:db8::/32"]


@pytest.mark.parametrize("entry", ["nope", "", "10.0.0.0/33", "*"])
def test_an_entry_that_is_not_an_address_or_range_is_refused(client, user, entry):
    login(client, user)
    r = _create(client, allowed_ips=[entry])
    assert r.status_code == 400
    assert "Not an address or range" in r.json()["detail"]


def test_the_list_is_bounded(client, user):
    login(client, user)
    assert _create(client, allowed_ips=[f"10.0.{i}.0/24" for i in range(101)]).status_code == 422


def test_the_list_can_be_changed_later_and_the_change_is_audited_by_field(
    client, user, api_engine, fernet_key, new_client
):
    key = _key(client, user, allowed_ips=["198.51.100.0/24"])
    r = client.patch(f"/api-keys/{key['id']}", json={"allowed_ips": ["10.0.0.0/8"]})
    assert (r.status_code, r.json()["allowed_ips"]) == (200, ["10.0.0.0/8"])
    assert _from(new_client, "10.4.4.4").get("/pipelines", headers=_bearer(key["token"])).status_code == 200
    assert client.patch(f"/api-keys/{key['id']}", json={"allowed_ips": []}).json()["allowed_ips"] == []
    with Session(api_engine) as s:
        events = s.scalars(select(AuditEvent).where(AuditEvent.action == "api_key.update")).all()
    assert [e.detail for e in events] == [{"fields": ["allowed_ips"]}] * 2


def test_nobody_opens_up_a_key_that_holds_more_than_they_do(client, new_client, user, api_engine):
    key = _key(
        client, user, permissions=["pipelines:view", "pipelines:delete", "runs:view"], allowed_ips=["10.0.0.0/8"]
    )
    role = client.post(
        "/roles",
        json={
            "name": "keymakers",
            "permissions": [
                "api_keys:view",
                "api_keys:create",
                "pipelines:view",
                "runs:view",
            ],
        },
    ).json()
    from tests.api.test_connection_access import _user_with_role

    maker = new_client()
    login(maker, _user_with_role(api_engine, user.tenant_id, role["id"], "maker@b.com"))
    r = maker.patch(f"/api-keys/{key['id']}", json={"allowed_ips": []})
    assert r.status_code == 403


def test_another_tenant_s_key_cannot_be_changed(client, user, new_client):
    login(client, user)
    assert client.patch(f"/api-keys/{uuid.uuid4()}", json={"allowed_ips": []}).status_code == 404


# --- the client address, through the proxies the deployment trusts ---


def _behind_proxies(new_client, api_engine, fernet_key, trusted: str, sender: str):
    # What ferryman.api.__main__ does: uvicorn wraps the app in its proxy-headers middleware
    # with forwarded_allow_ips=Settings.trusted_proxies.
    settings = Settings(trusted_proxies=trusted)
    app = ProxyHeadersMiddleware(
        create_app(engine=api_engine, session_secret="test-secret", secret_key=fernet_key),
        trusted_hosts=settings.trusted_proxies,
    )
    return new_client(csrf=False, client=(sender, 50000), app=app)


def test_a_trusted_proxy_s_forwarded_address_is_the_client(client, user, api_engine, fernet_key, new_client):
    key = _key(client, user, allowed_ips=["198.51.100.0/24"])
    proxy = _behind_proxies(new_client, api_engine, fernet_key, "10.211.88.10", sender="10.211.88.10")
    headers = {**_bearer(key["token"]), "X-Forwarded-For": "198.51.100.7"}
    assert proxy.get("/pipelines", headers=headers).status_code == 200


def test_an_address_a_client_claims_for_itself_is_not_believed(client, user, api_engine, fernet_key, new_client):
    key = _key(client, user, allowed_ips=["198.51.100.0/24"])
    # The client prepends a forged address; nginx appends the real one it saw, which wins.
    proxy = _behind_proxies(new_client, api_engine, fernet_key, "10.211.88.10", sender="10.211.88.10")
    forged = {**_bearer(key["token"]), "X-Forwarded-For": "198.51.100.7, 192.0.2.66"}
    r = proxy.get("/pipelines", headers=forged)
    assert (r.status_code, r.json()["detail"]) == (403, "This API key can't be used from 192.0.2.66")
    # Straight to the API, not through a trusted proxy: the header is ignored.
    direct = _behind_proxies(new_client, api_engine, fernet_key, "10.211.88.10", sender="192.0.2.66")
    assert (
        direct.get("/pipelines", headers={**_bearer(key["token"]), "X-Forwarded-For": "198.51.100.7"}).status_code
        == 403
    )
