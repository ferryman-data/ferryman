import uuid
from datetime import datetime, timezone

import pytest
from sqlalchemy.exc import IntegrityError

from ferryman.db.models.pipeline_run import PipelineRun
from ferryman.enums import RunStatus


def test_the_test_database_enforces_foreign_keys(session, tenant):
    # L-19: SQLite ignores FKs unless each connection turns them on (tests/conftest.py), and
    # an FK-violation bug (M-05) passed every test.
    session.add(
        PipelineRun(
            id=uuid.uuid4(),
            tenant_id=tenant.id,
            pipeline_id=uuid.uuid4(),
            status=RunStatus.QUEUED,
            queued_at=datetime.now(timezone.utc),
        )
    )
    with pytest.raises(IntegrityError):
        session.commit()
