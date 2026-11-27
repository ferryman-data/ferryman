import uuid
from types import SimpleNamespace

import pytest
import sqlalchemy as sa
from sqlalchemy.orm import Session
from tests.api.conftest import join, login, new_user

from ferryman.api.security import hash_password
from ferryman.db.models.audit import AuditEvent
from ferryman.db.models.team import TeamMember
from ferryman.db.models.tenant import Tenant

CFG = {"host": "h", "dbname": "d", "user": "u", "password": "p"}


@pytest.fixture
def admin(new_client, user):
    c = new_client()
    login(c, user)
    return c


def _ids(admin) -> dict[str, str]:
    return {u["email"]: u["id"] for u in admin.get("/users").json()}


def _someone(api_engine, tenant_id, email, role="MEMBER"):
    with Session(api_engine) as s:
        new_user(s, tenant_id=tenant_id, email=email, password_hash=hash_password("pw"), role=role)
        s.commit()
    return SimpleNamespace(email=email, password="pw")


def _team(admin, name="Analysts", emails=(), **over) -> dict:
    ids = _ids(admin)
    r = admin.post("/teams", json={"name": name, "member_ids": [ids[e] for e in emails], **over})
    assert r.status_code == 201, r.text
    return r.json()


def test_a_team_is_made_listed_renamed_and_deleted(admin, member):
    team = _team(admin, emails=[member.email], description="  Reads the warehouse  ")
    assert (team["name"], team["description"]) == ("Analysts", "Reads the warehouse")
    assert [m["email"] for m in team["members"]] == [member.email]
    _team(admin, "Finance")

    assert [t["name"] for t in admin.get("/teams").json()] == ["Analysts", "Finance"]
    renamed = admin.patch(f"/teams/{team['id']}", json={"name": "Data", "description": ""})
    assert (renamed.status_code, renamed.json()["name"], renamed.json()["description"]) == (200, "Data", None)
    # What a patch leaves out is kept.
    assert [m["email"] for m in renamed.json()["members"]] == [member.email]
    assert admin.get(f"/teams/{team['id']}").json() == renamed.json()

    assert admin.delete(f"/teams/{team['id']}").status_code == 204
    assert admin.get(f"/teams/{team['id']}").status_code == 404
    assert admin.delete(f"/teams/{team['id']}").status_code == 404


def test_a_name_is_one_whatever_its_capitals(admin):
    team = _team(admin)
    other = _team(admin, "Finance")
    again = admin.post("/teams", json={"name": "analysts"})
    assert (again.status_code, again.json()["detail"]) == (409, "A team named analysts already exists")
    assert admin.patch(f"/teams/{other['id']}", json={"name": "ANALYSTS"}).status_code == 409
    # Its own name, recapitalized, is not taken.
    assert admin.patch(f"/teams/{team['id']}", json={"name": "ANALYSTS"}).status_code == 200


def test_only_the_organization_s_users_can_be_members(admin, api_engine):
    with Session(api_engine) as s:
        other = Tenant(id=uuid.uuid4(), name="other")
        s.add(other)
        s.flush()
        outsider = new_user(s, tenant_id=other.id, email="them@x.com", password_hash="x", role="ADMIN")
        s.commit()
        outsider_id = str(outsider.id)
    for unknown in (outsider_id, str(uuid.uuid4())):
        r = admin.post("/teams", json={"name": "Analysts", "member_ids": [unknown]})
        assert (r.status_code, r.json()["detail"]) == (400, "Unknown users in the team's members")
    assert admin.get("/teams").json() == []


def test_another_organization_s_team_is_not_found(admin, new_client, api_engine):
    team = _team(admin)
    with Session(api_engine) as s:
        other = Tenant(id=uuid.uuid4(), name="other")
        s.add(other)
        s.flush()
        new_user(s, tenant_id=other.id, email="them@x.com", password_hash=hash_password("pw"), role="ADMIN")
        s.commit()
    theirs = new_client()
    login(theirs, SimpleNamespace(email="them@x.com", password="pw"))
    assert theirs.get("/teams").json() == []
    assert theirs.get(f"/teams/{team['id']}").status_code == 404
    assert theirs.patch(f"/teams/{team['id']}", json={"name": "x"}).status_code == 404
    assert theirs.delete(f"/teams/{team['id']}").status_code == 404


@pytest.fixture
def lead(admin, new_client, api_engine, tenant):
    # Someone who may manage teams without being an Admin.
    role = admin.post(
        "/roles", json={"name": "leads", "permissions": ["teams:view", "teams:create", "teams:update", "users:view"]}
    )
    assert role.status_code == 201, role.text
    who = _someone(api_engine, tenant.id, "lead@b.com", role.json()["id"])
    client = new_client()
    login(client, who)
    return SimpleNamespace(client=client, email=who.email)


def test_only_an_admin_or_a_member_adds_members(admin, lead, member):
    # A member uses every connection restricted to the team: adding yourself would take them.
    ids = _ids(admin)
    team = _team(admin, emails=[member.email])
    conn = admin.post(
        "/connections",
        json={"name": "dw", "roles": ["source"], "connector": "postgres", "config": CFG, "access_teams": [team["id"]]},
    )
    assert conn.status_code == 201, conn.text

    for added in ([ids[member.email], ids[lead.email]], [ids[lead.email]]):
        r = lead.client.patch(f"/teams/{team['id']}", json={"member_ids": added})
        assert (r.status_code, r.json()["detail"]) == (
            403,
            "Only an Admin or a member of the team can add members to it",
        )
    # Renaming it and taking someone out give nothing away.
    assert lead.client.patch(f"/teams/{team['id']}", json={"name": "Data", "member_ids": []}).status_code == 200

    assert admin.patch(f"/teams/{team['id']}", json={"member_ids": [ids[lead.email]]}).status_code == 200
    joined = lead.client.patch(f"/teams/{team['id']}", json={"member_ids": [ids[lead.email], ids[member.email]]})
    assert joined.status_code == 200, joined.text
    assert [m["email"] for m in joined.json()["members"]] == [lead.email, member.email]


def test_a_new_team_takes_any_members(admin, lead, member):
    ids = _ids(admin)
    r = lead.client.post("/teams", json={"name": "Fresh", "member_ids": [ids[member.email], ids[member.email]]})
    assert (r.status_code, [m["email"] for m in r.json()["members"]]) == (201, [member.email])


def test_a_team_a_connection_or_cloud_credential_is_restricted_to_cannot_be_deleted(admin):
    # #266: deleted, its id would stay in their access_teams, where no form could untick it.
    team, other = _team(admin), _team(admin, "Finance")
    conn = admin.post(
        "/connections",
        json={
            "name": "dw",
            "roles": ["source"],
            "connector": "postgres",
            "config": CFG,
            "access_teams": [team["id"], other["id"]],
        },
    ).json()
    credential = admin.post(
        "/cloud-credentials",
        json={
            "name": "lake",
            "provider": "azure",
            "secret": "s3cret-value",
            "access_teams": [team["id"]],
            "settings": {
                "directory_id": "11111111-2222-3333-4444-555555555555",
                "client_id": "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee",
            },
        },
    ).json()

    r = admin.delete(f"/teams/{team['id']}")

    assert (r.status_code, r.json()["detail"]) == (
        409,
        "Restricted to this team: connection dw, cloud credential lake. Take the team off them first.",
    )
    admin.patch(f"/connections/{conn['id']}", json={"name": "dw", "config": CFG, "access_teams": [other["id"]]})
    assert "cloud credential lake" in admin.delete(f"/teams/{team['id']}").json()["detail"]
    admin.patch(f"/cloud-credentials/{credential['id']}", json={"access_teams": []})
    assert admin.delete(f"/teams/{team['id']}").status_code == 204


def test_someone_removed_from_the_organization_leaves_its_teams_only(admin, member, api_engine, tenant):
    # The account is in another organization too, and in a team there.
    ids = _ids(admin)
    team = _team(admin, emails=[member.email])
    with Session(api_engine) as s:
        other = Tenant(id=uuid.uuid4(), name="other")
        s.add(other)
        s.flush()
        join(s, uuid.UUID(ids[member.email]), other.id, "MEMBER")
        from ferryman.db.models.team import Team

        theirs = Team(id=uuid.uuid4(), tenant_id=other.id, name="Theirs")
        s.add(theirs)
        s.flush()
        s.add(TeamMember(team_id=theirs.id, user_id=uuid.UUID(ids[member.email])))
        s.commit()
        theirs_id = theirs.id

    assert admin.delete(f"/users/{ids[member.email]}").status_code == 204

    assert admin.get(f"/teams/{team['id']}").json()["members"] == []
    with Session(api_engine) as s:
        assert s.scalars(sa.select(TeamMember.team_id)).all() == [theirs_id]


def test_deleting_an_account_with_its_last_organization_takes_its_team_rows(admin, member):
    ids = _ids(admin)
    _team(admin, emails=[member.email])
    assert admin.delete(f"/users/{ids[member.email]}").status_code == 204
    assert member.email not in _ids(admin)


def test_changes_are_audited_with_who_joined_and_left(admin, member, api_engine):
    ids = _ids(admin)
    team = _team(admin, emails=[member.email])
    admin.patch(f"/teams/{team['id']}", json={"member_ids": [ids["a@b.com"]]})
    admin.patch(f"/teams/{team['id']}", json={"name": "Data"})
    admin.delete(f"/teams/{team['id']}")
    with Session(api_engine) as s:
        events = s.scalars(
            sa.select(AuditEvent).where(AuditEvent.target_type == "team").order_by(AuditEvent.created_at)
        ).all()
    assert [(e.action, e.target_name, e.detail) for e in events] == [
        ("team.create", "Analysts", {"members": [member.email]}),
        ("team.update", "Analysts", {"fields": ["member_ids"], "added": ["a@b.com"], "removed": [member.email]}),
        ("team.update", "Data", {"fields": ["name"]}),
        ("team.delete", "Data", None),
    ]


def test_a_member_cannot_see_or_change_teams(new_client, member, admin):
    team = _team(admin)
    c = new_client()
    login(c, member)
    assert c.get("/teams").status_code == 403
    assert c.post("/teams", json={"name": "x"}).status_code == 403
    assert c.patch(f"/teams/{team['id']}", json={"name": "x"}).status_code == 403
    assert c.delete(f"/teams/{team['id']}").status_code == 403


@pytest.fixture
def almighty(admin, new_client, api_engine, tenant):
    # A custom role holding every permission a role can: by permissions alone, an Admin's equal.
    from ferryman.permissions import ALL_PERMISSIONS

    role = admin.post("/roles", json={"name": "almighty", "permissions": sorted(ALL_PERMISSIONS)})
    assert role.status_code == 201, role.text
    who = _someone(api_engine, tenant.id, "almighty@b.com", role.json()["id"])
    client = new_client()
    login(client, who)
    return client


def test_only_an_admin_makes_or_takes_over_an_admin(admin, almighty, member):
    # Admin is in every team's list, which no permission shows: found by Copilot's review of #535.
    ids = _ids(admin)
    made = almighty.post("/users", json={"email": "new@b.com", "password": "password123", "role": "ADMIN"})
    promoted = almighty.put(f"/users/{ids[member.email]}/role", json={"role": "ADMIN"})
    reset = almighty.patch(f"/users/{ids['a@b.com']}", json={"password": "password456"})
    removed = almighty.delete(f"/users/{ids['a@b.com']}")

    assert (made.status_code, made.json()["detail"]) == (403, "Only an Admin can make someone an Admin")
    assert (promoted.status_code, promoted.json()["detail"]) == (403, "Only an Admin can make someone an Admin")
    assert (reset.status_code, reset.json()["detail"]) == (403, "Only an Admin can change an Admin")
    assert removed.status_code == 403
    assert admin.put(f"/users/{ids[member.email]}/role", json={"role": "ADMIN"}).status_code == 200


def test_the_database_keeps_a_team_s_name_one_whatever_its_capitals(admin, api_engine, tenant):
    # The service's check reads before it writes: two requests at once both pass it.
    from sqlalchemy.exc import IntegrityError

    from ferryman.db.models.team import Team

    _team(admin, "Finance")
    with Session(api_engine) as s:
        s.add(Team(id=uuid.uuid4(), tenant_id=tenant.id, name="finance"))
        with pytest.raises(IntegrityError):
            s.commit()
