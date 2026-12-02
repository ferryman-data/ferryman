import uuid

import pytest
import sqlalchemy as sa
from fastapi import HTTPException

from ferryman.api.lookup import get_in_tenant
from ferryman.db.models.connection import Connection
from ferryman.db.models.tenant import Tenant


def test_a_row_of_the_tenant_is_returned(session, tenant, source_config):
    assert get_in_tenant(session, Connection, source_config.id, tenant.id, "Connection") is source_config


def test_a_missing_row_and_another_tenants_row_are_the_same_404(session, tenant, source_config):
    other = Tenant(name="other")
    session.add(other)
    session.flush()
    for row_id, tenant_id in ((uuid.uuid4(), tenant.id), (source_config.id, other.id)):
        with pytest.raises(HTTPException) as refused:
            get_in_tenant(session, Connection, row_id, tenant_id, "Connection")
        assert (refused.value.status_code, refused.value.detail) == (404, "Connection not found")


def test_a_locked_read_takes_the_row_as_the_database_has_it_unless_told_otherwise(session, tenant, source_config):
    session.execute(
        sa.update(Connection)
        .where(Connection.id == source_config.id)
        .values(name="renamed elsewhere")
        .execution_options(synchronize_session=False)
    )

    def name(**how) -> str:
        return get_in_tenant(session, Connection, source_config.id, tenant.id, "Connection", **how).name

    assert name() == "Test Source"
    assert name(lock=True, afresh=False) == "Test Source"
    assert name(lock=True) == "renamed elsewhere"
