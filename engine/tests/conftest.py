import os
import sqlite3
import uuid

import pytest
from sqlalchemy import Engine, create_engine, event
from sqlalchemy.orm import Session

from dataroute.db.base import Base
from dataroute.db.models.tenant import Tenant
from dataroute.db.models.source_config import SourceConfig
from dataroute.db.models.destination_config import DestinationConfig
from dataroute.db.models.pipeline import Pipeline
from dataroute.db.models.pipeline_run import PipelineRun
from dataroute.db.models.run_claim import RunClaim
from dataroute.db.models.secret import Secret  # noqa: F401
from dataroute.db.models.user import User  # noqa: F401


def unavailable(kind: str, reason: str):
    # Integration fixtures skip when Docker or the ODBC driver is missing, which is right on
    # a laptop and wrong in CI, where a broken setup would otherwise pass green with the
    # integration tests silently skipped. CI sets DATAROUTE_REQUIRE_<kind> where the
    # dependency must exist.
    if os.environ.get(f"DATAROUTE_REQUIRE_{kind}"):
        pytest.fail(f"{reason} (DATAROUTE_REQUIRE_{kind} is set)", pytrace=False)
    pytest.skip(reason)


@event.listens_for(Engine, "connect")
def _enforce_sqlite_foreign_keys(dbapi_connection, _record):
    # SQLite ignores foreign keys unless asked, per connection; Postgres always enforces
    # them, so without this an FK-violation bug (deleting a referenced row) passed here.
    if isinstance(dbapi_connection, sqlite3.Connection):
        dbapi_connection.execute("PRAGMA foreign_keys=ON")


@pytest.fixture(scope="function")
def db_engine():
    engine = create_engine("sqlite:///:memory:", echo=False)
    Base.metadata.create_all(engine)
    yield engine
    engine.dispose()


@pytest.fixture(scope="function")
def session(db_engine):
    with Session(db_engine) as sess:
        yield sess


@pytest.fixture
def tenant(session) -> Tenant:
    t = Tenant(id=uuid.uuid4(), name="default")
    session.add(t)
    session.commit()
    session.refresh(t)
    return t


@pytest.fixture
def source_config(session, tenant) -> SourceConfig:
    sc = SourceConfig(
        id=uuid.uuid4(),
        tenant_id=tenant.id,
        name="Test Source",
        connector="postgres",
        config={"host": "localhost"},
    )
    session.add(sc)
    session.commit()
    session.refresh(sc)
    return sc


@pytest.fixture
def dest_config(session, tenant) -> DestinationConfig:
    dc = DestinationConfig(
        id=uuid.uuid4(),
        tenant_id=tenant.id,
        name="Test Dest",
        connector="postgres",
        config={"host": "localhost"},
    )
    session.add(dc)
    session.commit()
    session.refresh(dc)
    return dc
