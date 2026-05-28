import uuid
import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from dataroute.db.base import Base
from dataroute.db.models.tenant import Tenant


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
