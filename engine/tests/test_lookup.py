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


def test_what_the_database_refuses_in_the_block_is_a_409_and_nothing_is_kept(session, tenant):
    from ferryman.api.lookup import conflict
    from ferryman.db.models.team import Team

    session.add(Team(tenant_id=tenant.id, name="analysts"))
    session.commit()
    with pytest.raises(HTTPException) as refused:
        with conflict(session, "A team named analysts already exists"):
            session.add(Team(tenant_id=tenant.id, name="analysts"))
            session.flush()
    assert (refused.value.status_code, refused.value.detail) == (409, "A team named analysts already exists")
    assert session.scalar(sa.select(sa.func.count()).select_from(Team)) == 1


def test_any_other_error_in_the_block_passes_through(session):
    from ferryman.api.lookup import conflict

    with pytest.raises(HTTPException) as refused:
        with conflict(session, "taken"):
            raise HTTPException(status_code=400, detail="something else")
    assert refused.value.status_code == 400
