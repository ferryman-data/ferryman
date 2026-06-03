"""Idempotently seed a tenant + admin user for local/dev use.

Reads DATAROUTE_DB_URL, DATAROUTE_SEED_EMAIL, DATAROUTE_SEED_PASSWORD.
"""
import os
import uuid

from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session

from dataroute.api.security import hash_password
from dataroute.db.models.tenant import Tenant
from dataroute.db.models.user import User


def main() -> None:
    email = os.environ.get("DATAROUTE_SEED_EMAIL", "admin@dataroute.dev")
    password = os.environ.get("DATAROUTE_SEED_PASSWORD", "password123")
    engine = create_engine(os.environ["DATAROUTE_DB_URL"])

    # Demo source/destination schemas in the same DB so a pipeline can be built and run
    # end-to-end from the UI (point connections at host "db", schema src / dst).
    with engine.begin() as conn:
        conn.exec_driver_sql("CREATE SCHEMA IF NOT EXISTS src")
        conn.exec_driver_sql("CREATE SCHEMA IF NOT EXISTS dst")
        conn.exec_driver_sql(
            "CREATE TABLE IF NOT EXISTS src.demo_customers "
            "(id int PRIMARY KEY, name text NOT NULL, updated_at timestamptz DEFAULT now())"
        )
        conn.exec_driver_sql(
            "INSERT INTO src.demo_customers (id, name) VALUES (1,'Ada'),(2,'Bo'),(3,'Cy') "
            "ON CONFLICT DO NOTHING"
        )

    with Session(engine) as session:
        if session.scalar(select(User).where(User.email == email)):
            print(f"seed: user {email} already exists")
            return
        tenant = Tenant(id=uuid.uuid4(), name="default")
        session.add(tenant)
        session.flush()
        session.add(
            User(
                id=uuid.uuid4(),
                tenant_id=tenant.id,
                email=email,
                password_hash=hash_password(password),
            )
        )
        session.commit()
        print(f"seed: created tenant 'default' + user {email}")


if __name__ == "__main__":
    main()
