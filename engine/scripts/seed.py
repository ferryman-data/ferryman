# Idempotently seeds a tenant and its first users. Reads FERRYMAN_DB_URL, FERRYMAN_SEED_EMAIL and
# FERRYMAN_SEED_PASSWORD (the admin), and optionally FERRYMAN_SEED_MEMBER_EMAIL with
# FERRYMAN_SEED_MEMBER_PASSWORD (a member) and FERRYMAN_DEMO_DB_URL (the demo source/destination
# schemas).
import os
import uuid

from pydantic import TypeAdapter, ValidationError
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session

from ferryman.api.schemas import Email, NewPassword
from ferryman.api.security import hash_password
from ferryman.db.models.tenant import Tenant
from ferryman.db.models.user import User
from ferryman.enums import UserRole


def _ensure_tenant(session) -> uuid.UUID:
    tenant = session.scalars(select(Tenant).order_by(Tenant.created_at)).first()
    if tenant is not None:
        return tenant.id
    tenant = Tenant(id=uuid.uuid4(), name="default")
    session.add(tenant)
    session.flush()
    return tenant.id


def ensure_user(session, tenant_id, email: str, password: str, role: UserRole) -> bool:
    # Role is passed explicitly. The model defaults to MEMBER, so omitting it here seeded an
    # "admin" with no admin rights — and because /users requires an admin, a fresh database
    # then had nobody who could promote anyone.
    email = TypeAdapter(Email).validate_python(email)
    if session.scalar(select(User).where(User.email == email)):
        return False
    try:
        TypeAdapter(NewPassword).validate_python(password)
    except ValidationError:
        # In these words alone: pydantic's own repeat the password.
        raise SystemExit(f"seed: the password for {email} must have 8 to 1024 characters") from None
    session.add(
        User(
            id=uuid.uuid4(),
            tenant_id=tenant_id,
            email=email,
            password_hash=hash_password(password),
            role=role.value,
        )
    )
    return True


def seed_users(session, admin: tuple[str, str], member: tuple[str, str] | None = None) -> dict[str, bool]:
    tenant_id = _ensure_tenant(session)
    created = {admin[0]: ensure_user(session, tenant_id, admin[0], admin[1], UserRole.ADMIN)}
    if member is not None:
        created[member[0]] = ensure_user(session, tenant_id, member[0], member[1], UserRole.MEMBER)
    session.commit()
    return created


def _seed_demo_schema(engine) -> None:
    # Demo source/destination schemas so a pipeline can be built and run end-to-end from
    # the UI. They live in a separate database: connectors refuse the control-plane server.
    with engine.begin() as conn:
        conn.exec_driver_sql("CREATE SCHEMA IF NOT EXISTS src")
        conn.exec_driver_sql("CREATE SCHEMA IF NOT EXISTS dst")
        conn.exec_driver_sql(
            "CREATE TABLE IF NOT EXISTS src.demo_customers "
            "(id int PRIMARY KEY, name text NOT NULL, updated_at timestamptz DEFAULT now())"
        )
        conn.exec_driver_sql(
            "INSERT INTO src.demo_customers (id, name) VALUES (1,'Ada'),(2,'Bo'),(3,'Cy') ON CONFLICT DO NOTHING"
        )
        # More tables, so several pipelines can each read their own (the wizard offers a table
        # to one pipeline per source), as the guide's screenshots do.
        conn.exec_driver_sql(
            "CREATE TABLE IF NOT EXISTS src.demo_orders (id int PRIMARY KEY, "
            "customer_id int NOT NULL, total numeric(10,2) NOT NULL, "
            "updated_at timestamptz DEFAULT now())"
        )
        conn.exec_driver_sql(
            "INSERT INTO src.demo_orders (id, customer_id, total) "
            "SELECT n, mod(n, 3) + 1, mod(n * 37, 500) + 9.99 FROM generate_series(1, 240) n "
            "ON CONFLICT DO NOTHING"
        )
        conn.exec_driver_sql(
            "CREATE TABLE IF NOT EXISTS src.demo_products (id int PRIMARY KEY, name text NOT NULL, "
            "updated_at timestamptz DEFAULT now())"
        )
        conn.exec_driver_sql(
            "INSERT INTO src.demo_products (id, name) "
            "SELECT n, 'Product ' || n FROM generate_series(1, 40) n ON CONFLICT DO NOTHING"
        )


def _required(name: str) -> str:
    # No defaults: the script ships in the API image, and a fallback admin password turned
    # one mistaken run in production into a known-password admin account.
    value = os.environ.get(name)
    if not value:
        raise SystemExit(f"seed: set {name}; there are no default credentials")
    return value


def _member() -> tuple[str, str] | None:
    # Optional: development seeds one to see what a MEMBER sees, and a production deployment
    # may want no second account. Half of it is a mistake, never a member left out in silence.
    names = ("FERRYMAN_SEED_MEMBER_EMAIL", "FERRYMAN_SEED_MEMBER_PASSWORD")
    if not any(os.environ.get(name) for name in names):
        return None
    return (_required(names[0]), _required(names[1]))


def main() -> None:
    admin = (_required("FERRYMAN_SEED_EMAIL"), _required("FERRYMAN_SEED_PASSWORD"))
    member = _member()
    engine = create_engine(os.environ["FERRYMAN_DB_URL"])
    demo_url = os.environ.get("FERRYMAN_DEMO_DB_URL")
    if demo_url:
        _seed_demo_schema(create_engine(demo_url))

    with Session(engine) as session:
        created = seed_users(session, admin, member)
    for email, made in created.items():
        print(f"seed: {'created' if made else 'already exists'} {email}")


if __name__ == "__main__":
    main()
