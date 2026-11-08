import uuid

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from dataroute.db.models.audit import AuditEvent
from dataroute.db.models.tenant import Tenant

from tests.api.test_api_keys import _bearer, _key, bare_client  # noqa: F401  (a fixture)
from tests.api.conftest import login


def test_an_admin_renames_the_organization_and_everyone_sees_the_new_name(client, new_client, user, member):
    login(client, user)
    r = client.patch("/organization", json={"name": "  Acme Data  "})
    assert (r.status_code, r.json()["name"]) == (200, "Acme Data")
    other = new_client()
    login(other, member)
    assert other.get("/me").json()["tenant_name"] == "Acme Data"


def test_renaming_is_audited_by_field_name(client, user, api_engine):
    login(client, user)
    client.patch("/organization", json={"name": "Acme"})
    with Session(api_engine) as s:
        event = s.scalars(select(AuditEvent).where(AuditEvent.action == "organization.update")).one()
    assert (event.detail, event.target_name) == ({"fields": ["name"]}, "Acme")


@pytest.mark.parametrize("name", ["", "   ", "x" * 256])
def test_a_name_is_1_to_255_characters_once_trimmed(client, user, name):
    login(client, user)
    assert client.patch("/organization", json={"name": name}).status_code == 422
    r = client.patch("/organization", json={"name": "  Acme  "})
    assert (r.status_code, r.json()["name"]) == (200, "Acme")


def test_a_member_cannot_rename_it(client, member):
    login(client, member)
    assert client.patch("/organization", json={"name": "Mine"}).status_code == 403


def test_it_renames_only_the_caller_s_organization(client, user, api_engine):
    with Session(api_engine) as s:
        other = Tenant(id=uuid.uuid4(), name="other")
        s.add(other)
        s.commit()
        other_id = other.id
    login(client, user)
    client.patch("/organization", json={"name": "Acme"})
    with Session(api_engine) as s:
        assert s.get(Tenant, other_id).name == "other"
        assert s.get(Tenant, user.tenant_id).name == "Acme"


def test_a_key_can_never_rename_it(client, bare_client, user):
    from dataroute.permissions import KEY_GRANTABLE

    key = _key(client, user, permissions=sorted(KEY_GRANTABLE))
    assert bare_client.patch("/organization", json={"name": "x"}, headers=_bearer(key["token"])).status_code == 403
