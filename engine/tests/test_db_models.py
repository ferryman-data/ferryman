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
