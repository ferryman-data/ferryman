import uuid
from dataroute.db.models.tenant import Tenant


def test_tenant_create(session):
    t = Tenant(id=uuid.uuid4(), name="acme")
    session.add(t)
    session.commit()
    session.refresh(t)
    assert t.name == "acme"
    assert t.created_at is not None


def test_tenant_fixture(tenant):
    assert tenant.name == "default"
    assert tenant.id is not None


from dataroute.db.models.source_config import SourceConfig
from dataroute.db.models.destination_config import DestinationConfig


def test_source_config_create(session, tenant):
    sc = SourceConfig(
        id=uuid.uuid4(),
        tenant_id=tenant.id,
        name="Production Postgres",
        connector="postgres",
        config={"host": "localhost", "port": 5432, "password": "kv:my-secret"},
    )
    session.add(sc)
    session.commit()
    session.refresh(sc)
    assert sc.name == "Production Postgres"
    assert sc.config["host"] == "localhost"
    assert sc.updated_at is not None


def test_destination_config_create(session, tenant):
    dc = DestinationConfig(
        id=uuid.uuid4(),
        tenant_id=tenant.id,
        name="Snowflake DW",
        connector="snowflake",
        config={"account": "acme", "password": "kv:sf-secret"},
    )
    session.add(dc)
    session.commit()
    session.refresh(dc)
    assert dc.connector == "snowflake"
