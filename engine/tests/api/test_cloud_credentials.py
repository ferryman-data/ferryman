import uuid

import sqlalchemy as sa
from cryptography.fernet import Fernet
from sqlalchemy.orm import Session
from tests.api.conftest import login

from ferryman import cloud
from ferryman.db.models.audit import AuditEvent
from ferryman.db.models.cloud_credential import CloudCredential
from ferryman.db.models.secret import Secret
from ferryman.errors import CloudError

DIRECTORY = "11111111-2222-3333-4444-555555555555"
CLIENT = "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee"
AZURE = {"directory_id": DIRECTORY, "client_id": CLIENT}
AWS = {"access_key_id": "AKIAIOSFODNN7EXAMPLE", "region": "eu-west-1"}


def _create(client, **over):
    body = {"name": "prod", "provider": "azure", "settings": AZURE, "secret": "s3cret-value", **over}
    return client.post("/cloud-credentials", json=body)


def test_cloud_credentials_need_a_login(client):
    assert client.get("/cloud-credentials").status_code == 401


def test_a_member_cannot_see_or_add_cloud_credentials(client, member):
    login(client, member)
    assert client.get("/cloud-credentials").status_code == 403
    assert _create(client).status_code == 403


def test_create_stores_the_secret_encrypted_and_never_returns_it(client, user, api_engine, fernet_key):
    login(client, user)
    r = _create(client)
    assert r.status_code == 201, r.text
    body = r.json()
    assert body["provider"] == "azure"
    assert body["settings"] == AZURE
    assert "secret" not in body and "s3cret-value" not in r.text
    assert "s3cret-value" not in client.get("/cloud-credentials").text
    assert "s3cret-value" not in client.get(f"/cloud-credentials/{body['id']}").text
    with Session(api_engine) as s:
        row = s.get(CloudCredential, uuid.UUID(body["id"]))
        ciphertext = s.get(Secret, row.secret_id).ciphertext
    assert Fernet(fernet_key.encode()).decrypt(ciphertext).decode() == "s3cret-value"


def _team(client, name="Analysts") -> str:
    r = client.post("/teams", json={"name": name})
    assert r.status_code == 201, r.text
    return r.json()["id"]


def test_a_new_credential_is_for_admins_only_until_teams_are_listed(client, user):
    login(client, user)
    assert _create(client).json()["access_teams"] == []
    team = _team(client)
    opened = _create(client, name="shared", access_teams=[team]).json()
    assert opened["access_teams"] == [team]


def test_access_teams_must_be_known_teams(client, user):
    login(client, user)
    team = _team(client)
    for unknown in ("nope", "MEMBER"):
        r = _create(client, access_teams=[unknown])
        assert (r.status_code, r.json()["detail"]) == (400, f"Unknown teams: {unknown}")
    assert client.get("/cloud-credentials/access-teams").json() == [{"key": team, "name": "Analysts"}]


def test_an_aws_credential_keeps_its_region_and_optional_role(client, user):
    login(client, user)
    role = "arn:aws:iam::123456789012:role/ferryman"
    r = _create(client, name="aws", provider="aws", settings={**AWS, "role_arn": role})
    assert r.status_code == 201, r.text
    assert r.json()["settings"] == {**AWS, "role_arn": role}
    # An empty optional is left out rather than stored as "".
    plain = _create(client, name="aws2", provider="aws", settings={**AWS, "role_arn": ""}).json()
    assert plain["settings"] == AWS


def test_settings_are_checked_per_cloud(client, user):
    login(client, user)
    cases = [
        ("azure", {**AZURE, "client_id": "not-a-guid"}, "client_id"),
        ("azure", {"client_id": CLIENT}, "directory_id is required"),
        ("azure", {**AZURE, "region": "eu-west-1"}, "Not a setting"),
        ("aws", {**AWS, "region": "Europe"}, "region"),
        ("aws", {**AWS, "role_arn": "arn:aws:iam::1:role/x"}, "role_arn"),
    ]
    for provider, settings, message in cases:
        r = _create(client, provider=provider, settings=settings)
        assert r.status_code == 400, (settings, r.text)
        assert message in r.json()["detail"]
    assert _create(client, provider="gcp").status_code == 422


def test_a_directory_can_be_named_by_its_domain(client, user):
    login(client, user)
    r = _create(client, settings={**AZURE, "directory_id": "contoso.onmicrosoft.com"})
    assert r.status_code == 201, r.text


def test_names_are_unique(client, user):
    login(client, user)
    assert _create(client).status_code == 201
    assert _create(client).status_code == 409


def test_changing_the_client_id_needs_the_secret_again(client, user):
    login(client, user)
    cid = _create(client).json()["id"]
    other = {**AZURE, "client_id": "ffffffff-bbbb-cccc-dddd-eeeeeeeeeeee"}
    r = client.patch(f"/cloud-credentials/{cid}", json={"settings": other})
    assert r.status_code == 400
    assert "Enter the secret again" in r.json()["detail"]
    r = client.patch(f"/cloud-credentials/{cid}", json={"settings": other, "secret": "new"})
    assert r.status_code == 200
    assert r.json()["settings"] == other


def test_a_region_or_role_changes_without_the_secret(client, user):
    login(client, user)
    cid = _create(client, provider="aws", settings=AWS).json()["id"]
    moved = {**AWS, "region": "us-east-1", "role_arn": "arn:aws:iam::123456789012:role/r"}
    r = client.patch(f"/cloud-credentials/{cid}", json={"settings": moved})
    assert r.status_code == 200, r.text
    assert r.json()["settings"] == moved


def test_a_new_secret_replaces_the_old_one(client, user, api_engine, fernet_key):
    login(client, user)
    cid = _create(client).json()["id"]
    with Session(api_engine) as s:
        old = s.get(CloudCredential, uuid.UUID(cid)).secret_id
    assert client.patch(f"/cloud-credentials/{cid}", json={"secret": "rotated"}).status_code == 200
    with Session(api_engine) as s:
        row = s.get(CloudCredential, uuid.UUID(cid))
        assert s.get(Secret, old) is None
        assert Fernet(fernet_key.encode()).decrypt(s.get(Secret, row.secret_id).ciphertext) == b"rotated"


def test_access_teams_change_and_omitted_ones_are_kept(client, user):
    login(client, user)
    team = _team(client)
    cid = _create(client, access_teams=[team]).json()["id"]
    assert client.patch(f"/cloud-credentials/{cid}", json={"name": "renamed"}).json()["access_teams"] == [team]
    assert client.patch(f"/cloud-credentials/{cid}", json={"access_teams": None}).json()["access_teams"] is None
    assert client.patch(f"/cloud-credentials/{cid}", json={"access_teams": []}).json()["access_teams"] == []


def test_delete_removes_the_credential_and_its_secret(client, user, api_engine):
    login(client, user)
    cid = _create(client).json()["id"]
    with Session(api_engine) as s:
        secret_id = s.get(CloudCredential, uuid.UUID(cid)).secret_id
    assert client.delete(f"/cloud-credentials/{cid}").status_code == 204
    assert client.get(f"/cloud-credentials/{cid}").status_code == 404
    with Session(api_engine) as s:
        assert s.get(Secret, secret_id) is None


def test_a_stored_team_that_no_longer_exists_is_dropped_when_sent_back(client, user, api_engine):
    # #266, as for a connection: the form sends the stored list back and can't untick the id.
    login(client, user)
    gone = str(uuid.uuid4())
    team = _team(client)
    cid = _create(client, access_teams=[team]).json()["id"]
    with Session(api_engine) as s:
        s.get(CloudCredential, uuid.UUID(cid)).access_teams = [gone, team]
        s.commit()

    saved = client.patch(f"/cloud-credentials/{cid}", json={"access_teams": [gone, team]})

    assert (saved.status_code, saved.json()["access_teams"]) == (200, [team])
    assert client.patch(f"/cloud-credentials/{cid}", json={"access_teams": [gone]}).status_code == 400


def test_another_tenant_s_credential_is_not_found(client, user, api_engine, tenant):
    from ferryman.db.models.tenant import Tenant

    with Session(api_engine) as s:
        other = Tenant(id=uuid.uuid4(), name="other")
        s.add(other)
        s.flush()
        secret = Secret(tenant_id=other.id, name="x", ciphertext=b"x")
        s.add(secret)
        s.flush()
        row = CloudCredential(
            tenant_id=other.id, name="theirs", provider="azure", settings=AZURE, secret_id=secret.id, access_teams=[]
        )
        s.add(row)
        s.commit()
        theirs = row.id
    login(client, user)
    assert client.get(f"/cloud-credentials/{theirs}").status_code == 404
    assert client.delete(f"/cloud-credentials/{theirs}").status_code == 404
    assert client.get("/cloud-credentials").json() == []


def test_a_malformed_credential_id_is_a_422(client, user):
    # #135: parsed by hand into a 404, where every other route lets FastAPI answer 422.
    login(client, user)
    assert client.get("/cloud-credentials/nope").status_code == 422
    assert client.delete("/cloud-credentials/nope").status_code == 422


def test_the_test_signs_in_with_the_stored_secret(client, user, monkeypatch):
    seen = {}

    def fake(provider, settings, secret):
        seen.update(provider=provider, settings=settings, secret=secret)
        return f"App {settings['client_id']} in directory {settings['directory_id']}"

    monkeypatch.setattr(cloud, "sign_in_as", fake)
    login(client, user)
    cid = _create(client).json()["id"]
    r = client.post(f"/cloud-credentials/{cid}/test")
    assert r.status_code == 200
    assert r.json() == {"ok": True, "identity": f"App {CLIENT} in directory {DIRECTORY}", "error": None}
    assert seen == {"provider": "azure", "settings": AZURE, "secret": "s3cret-value"}


def test_a_refused_sign_in_reports_the_cloud_s_reason(client, user, monkeypatch):
    def refuse(provider, settings, secret):
        raise CloudError("Microsoft Entra refused the sign-in: AADSTS7000215: Invalid client secret provided.")

    monkeypatch.setattr(cloud, "sign_in_as", refuse)
    login(client, user)
    cid = _create(client).json()["id"]
    body = client.post(f"/cloud-credentials/{cid}/test").json()
    assert body["ok"] is False and body["identity"] is None
    assert "AADSTS7000215" in body["error"]


def test_a_secret_under_a_replaced_key_asks_to_be_entered_again(client, user, api_engine):
    login(client, user)
    cid = _create(client).json()["id"]
    with Session(api_engine) as s:
        row = s.get(CloudCredential, uuid.UUID(cid))
        s.get(Secret, row.secret_id).ciphertext = Fernet(Fernet.generate_key()).encrypt(b"x")
        s.commit()
    body = client.post(f"/cloud-credentials/{cid}/test").json()
    assert body["ok"] is False
    assert "enter it again" in body["error"]


def test_changes_are_audited_by_field_name_never_value(client, user, api_engine):
    login(client, user)
    cid = _create(client).json()["id"]
    client.patch(f"/cloud-credentials/{cid}", json={"secret": "rotated", "name": "renamed"})
    client.delete(f"/cloud-credentials/{cid}")
    with Session(api_engine) as s:
        events = s.execute(sa.select(AuditEvent.action, AuditEvent.detail).order_by(AuditEvent.created_at)).all()
    assert [a for a, _ in events if a.startswith("cloud_credential")] == [
        "cloud_credential.create",
        "cloud_credential.update",
        "cloud_credential.delete",
    ]
    details = dict(events)
    assert details["cloud_credential.create"] == {"provider": "azure"}
    assert details["cloud_credential.update"] == {"fields": ["name", "secret"]}
    assert "rotated" not in str(details) and "s3cret" not in str(details)


def test_a_name_of_only_spaces_is_refused_and_one_with_spaces_is_trimmed(client, user):
    login(client, user)
    assert _create(client, name="   ").status_code == 422
    created = _create(client, name="  prod  ")
    assert created.status_code == 201, created.text
    assert created.json()["name"] == "prod"
    assert client.patch(f"/cloud-credentials/{created.json()['id']}", json={"name": "   "}).status_code == 422


def test_a_taken_name_is_a_conflict_whatever_else_is_changed_with_it(client, user):
    login(client, user)
    _create(client)
    team = _team(client)
    other = _create(client, name="other").json()["id"]
    for change in ({"secret": "rotated"}, {"access_teams": [team]}, {}):
        r = client.patch(f"/cloud-credentials/{other}", json={"name": "prod", **change})
        assert (r.status_code, r.json()["detail"]) == (409, "A cloud credential with that name already exists")
    assert client.get(f"/cloud-credentials/{other}").json()["name"] == "other"
