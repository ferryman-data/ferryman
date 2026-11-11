from datetime import datetime, timedelta, timezone

import sqlalchemy as sa
from sqlalchemy.orm import Session

from ferryman.db.session import database_now


def test_on_postgres_the_stamp_is_the_servers_clock_not_this_processs(pg_config, mocker):
    # The API and the scheduler both queue runs, and "the latest run" is read by queued_at: a
    # host whose clock ran ahead stamped runs that stayed latest (#251).
    engine = sa.create_engine(
        "postgresql://{user}:{password}@{host}:{port}/{dbname}".format(**pg_config)
    )
    skewed = mocker.patch("ferryman.db.session.datetime")
    skewed.now.return_value = datetime(2001, 1, 1, tzinfo=timezone.utc)
    try:
        with Session(engine) as session:
            session.execute(sa.text("SELECT 1"))
            first = database_now(session)
            server = session.scalar(sa.select(sa.func.clock_timestamp()))
            second = database_now(session)
    finally:
        engine.dispose()
    assert first <= server <= second
    assert first.tzinfo is not None and server - first < timedelta(seconds=5)


def test_elsewhere_it_is_this_processs_clock(session):
    before = datetime.now(timezone.utc)
    stamp = database_now(session)
    assert stamp.tzinfo is not None and before <= stamp <= datetime.now(timezone.utc)
