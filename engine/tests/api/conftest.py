import uuid
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool
from tests.conftest import unavailable

from ferryman.api.app import CSRF_HEADER, create_app
from ferryman.api.security import hash_password
from ferryman.db.base import Base
from ferryman.db.models.membership import Membership
from ferryman.db.models.tenant import Tenant
from ferryman.db.models.user import User
from ferryman.enums import UserRole


@pytest.fixture
def api_engine():
    # StaticPool + shared in-memory DB so every request-scoped session sees the same data.
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(engine)
    yield engine
    engine.dispose()


@pytest.fixture
def tenant(api_engine):
    with Session(api_engine) as s:
        t = Tenant(id=uuid.uuid4(), name="acme")
        s.add(t)
        s.commit()
        return SimpleNamespace(id=t.id, name="acme")


def new_user(s, *, tenant_id, email, password_hash, role, id=None) -> User:
    # An account and its membership of one organization, parents flushed first (no relationship()).
    u = User(id=id or uuid.uuid4(), email=email, password_hash=password_hash)
    s.add(u)
    s.flush()
    s.add(Membership(user_id=u.id, tenant_id=tenant_id, role=getattr(role, "value", role)))
    return u


def join(s, user_id, tenant_id, role="ADMIN") -> None:
    s.add(Membership(user_id=user_id, tenant_id=tenant_id, role=role))


@pytest.fixture
def user(api_engine, tenant):
    with Session(api_engine) as s:
        u = new_user(s, tenant_id=tenant.id, email="a@b.com", password_hash=hash_password("pw"), role=UserRole.ADMIN)
        s.commit()
        return SimpleNamespace(id=u.id, email="a@b.com", tenant_id=tenant.id, password="pw", role="ADMIN")


@pytest.fixture
def member(api_engine, tenant):
    with Session(api_engine) as s:
        u = new_user(
            s, tenant_id=tenant.id, email="member@b.com", password_hash=hash_password("pw"), role=UserRole.MEMBER
        )
        s.commit()
        return SimpleNamespace(id=u.id, email="member@b.com", tenant_id=tenant.id, password="pw", role="MEMBER")


@pytest.fixture
def fernet_key():
    from cryptography.fernet import Fernet

    return Fernet.generate_key().decode()


@pytest.fixture(scope="session")
def _api_pg_container():
    try:
        from testcontainers.postgres import PostgresContainer
    except ImportError:
        unavailable("DOCKER", "testcontainers not installed")
    try:
        container = PostgresContainer("postgres:16-alpine")
        container.start()
    except Exception as exc:
        unavailable("DOCKER", f"Postgres container unavailable (is Docker running?): {exc}", broken=True)
    try:
        yield container
    finally:
        container.stop()


@pytest.fixture
def live_pg(_api_pg_container):
    import psycopg2

    c = _api_pg_container
    cfg = {
        "host": c.get_container_host_ip(),
        "port": int(c.get_exposed_port(5432)),
        "dbname": c.dbname,
        "user": c.username,
        "password": c.password,
    }
    conn = psycopg2.connect(**cfg)
    conn.autocommit = True
    with conn.cursor() as cur:
        # Every user schema, not just public: tests create their own namespaces and the
        # container outlives them.
        cur.execute(
            "DO $$ DECLARE r record; BEGIN "
            "FOR r IN SELECT nspname FROM pg_namespace "
            "WHERE nspname NOT LIKE 'pg\\_%' AND nspname NOT IN ('information_schema', 'public') "
            "LOOP EXECUTE format('DROP SCHEMA %I CASCADE', r.nspname); END LOOP; END $$"
        )
        cur.execute("DROP SCHEMA public CASCADE; CREATE SCHEMA public")
    conn.close()
    return cfg


@pytest.fixture
def new_client(api_engine, fernet_key):
    # https: the session cookie is Secure, and a client won't send it back over http.
    # The CSRF header is what the SPA sends on every request. A test of what this adds asks for
    # less: csrf=False for what a cross-site form or a key alone sends, client=(host, port) for a
    # set address, app= for an app built otherwise (a proxy in front, its own rate limit, an
    # unreachable database).
    def make(*, csrf=True, client=None, app=None):
        return TestClient(
            app or create_app(engine=api_engine, session_secret="test-secret", secret_key=fernet_key),
            base_url="https://testserver",
            headers={CSRF_HEADER: "XMLHttpRequest"} if csrf else None,
            **({"client": client} if client else {}),
        )

    return make


@pytest.fixture
def client(new_client):
    return new_client()


def login(client, who) -> None:
    # Signs a user in, and fails at once if that didn't work: a test that then expects a refusal
    # would otherwise pass on the 401 of a client nobody signed in.
    r = client.post("/auth/login", json={"email": who.email, "password": who.password})
    assert r.status_code == 200, r.text
