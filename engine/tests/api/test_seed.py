import sys
from pathlib import Path

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from ferryman.db.models.tenant import Tenant
from ferryman.db.models.user import User
from ferryman.enums import UserRole

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts"))
import seed  # noqa: E402
from seed import seed_users  # noqa: E402

ADMIN = ("admin@ferryman.dev", "password123")
MEMBER = ("member@ferryman.dev", "member-1234")


def _roles(engine):
    with Session(engine) as s:
        rows = s.execute(select(User.email, User.role))
        return {email: role for email, role in rows}


def test_seed_creates_an_actual_admin(api_engine):
    # Regression: the model defaults role to MEMBER, so omitting it seeded an "admin"
    # with no admin rights. /users requires an admin, so a fresh database had nobody
    # who could promote anyone — unrecoverable without direct SQL.
    with Session(api_engine) as s:
        seed_users(s, ADMIN, MEMBER)
    assert _roles(api_engine)[ADMIN[0]] == UserRole.ADMIN


def test_seed_creates_a_member_for_exercising_the_role_gate(api_engine):
    with Session(api_engine) as s:
        seed_users(s, ADMIN, MEMBER)
    assert _roles(api_engine)[MEMBER[0]] == UserRole.MEMBER


def test_seed_is_idempotent(api_engine):
    with Session(api_engine) as s:
        first = seed_users(s, ADMIN, MEMBER)
    with Session(api_engine) as s:
        second = seed_users(s, ADMIN, MEMBER)

    assert list(first.values()) == [True, True]
    assert list(second.values()) == [False, False]
    with Session(api_engine) as s:
        assert len(s.scalars(select(User)).all()) == 2
        assert len(s.scalars(select(Tenant)).all()) == 1


def test_seed_stores_emails_as_sign_in_compares_them(api_engine):
    with Session(api_engine) as s:
        seed_users(s, (" Admin@Ferryman.dev ", ADMIN[1]), MEMBER)
    with Session(api_engine) as s:
        created = seed_users(s, ADMIN, MEMBER)
    assert created == {ADMIN[0]: False, MEMBER[0]: False}
    assert ADMIN[0] in _roles(api_engine)


def test_both_users_share_one_tenant(api_engine):
    # Tenant isolation means a member in a different tenant could not see anything the
    # admin created, which would make the fixture useless for checking the role gate.
    with Session(api_engine) as s:
        seed_users(s, ADMIN, MEMBER)
    with Session(api_engine) as s:
        tenants = set(s.scalars(select(User.tenant_id)))
        assert len(s.scalars(select(User)).all()) == 2
    assert len(tenants) == 1


def test_seed_adds_a_missing_member_to_an_existing_install(api_engine):
    # The admin already exists (as every current install does); seeding again must add the
    # member rather than returning early the way the old single-user check did.
    with Session(api_engine) as s:
        seed_users(s, ADMIN, ("nobody@ferryman.dev", "nobody-1234"))
    with Session(api_engine) as s:
        created = seed_users(s, ADMIN, MEMBER)

    assert created[ADMIN[0]] is False
    assert created[MEMBER[0]] is True
    assert _roles(api_engine)[MEMBER[0]] == UserRole.MEMBER


def test_seed_without_a_member_creates_only_the_admin(api_engine):
    with Session(api_engine) as s:
        created = seed_users(s, ADMIN)
    assert created == {ADMIN[0]: True}
    assert _roles(api_engine) == {ADMIN[0]: UserRole.ADMIN}


def test_the_member_is_read_only_when_its_variables_are_set(monkeypatch):
    monkeypatch.delenv("FERRYMAN_SEED_MEMBER_EMAIL", raising=False)
    monkeypatch.delenv("FERRYMAN_SEED_MEMBER_PASSWORD", raising=False)
    assert seed._member() is None
    monkeypatch.setenv("FERRYMAN_SEED_MEMBER_EMAIL", "")
    monkeypatch.setenv("FERRYMAN_SEED_MEMBER_PASSWORD", "")
    assert seed._member() is None
    monkeypatch.setenv("FERRYMAN_SEED_MEMBER_EMAIL", MEMBER[0])
    monkeypatch.setenv("FERRYMAN_SEED_MEMBER_PASSWORD", MEMBER[1])
    assert seed._member() == MEMBER


@pytest.mark.parametrize(
    "missing",
    [
        "FERRYMAN_SEED_EMAIL",
        "FERRYMAN_SEED_PASSWORD",
        "FERRYMAN_SEED_MEMBER_EMAIL",
        "FERRYMAN_SEED_MEMBER_PASSWORD",
    ],
)
def test_seed_refuses_to_invent_credentials(monkeypatch, missing):
    # L-33: with env unset it created admin@ferryman.dev / password123, and the script ships
    # in the API image, so one mistaken run in production made a known-password admin.
    # Half a member is refused too: only both of its variables unset leave it out.
    for var in (
        "FERRYMAN_SEED_EMAIL",
        "FERRYMAN_SEED_PASSWORD",
        "FERRYMAN_SEED_MEMBER_EMAIL",
        "FERRYMAN_SEED_MEMBER_PASSWORD",
    ):
        monkeypatch.setenv(var, "set")
    monkeypatch.delenv(missing)
    monkeypatch.setenv("FERRYMAN_DB_URL", "sqlite://")
    with pytest.raises(SystemExit, match=missing):
        seed.main()


def test_seed_refuses_a_password_no_user_could_be_given_and_never_repeats_it(api_engine):
    with Session(api_engine) as s, pytest.raises(SystemExit) as refused:
        seed_users(s, (ADMIN[0], "sh0rt"))
    assert "8 to 1024 characters" in str(refused.value) and "sh0rt" not in str(refused.value)
    assert _roles(api_engine) == {}


def test_a_weak_password_already_seeded_does_not_stop_a_later_start(api_engine):
    # The compose stack seeds at every start: the user is there, and nothing is set again.
    with Session(api_engine) as s:
        seed_users(s, ADMIN)
        assert seed_users(s, (ADMIN[0], "sh0rt")) == {ADMIN[0]: False}
