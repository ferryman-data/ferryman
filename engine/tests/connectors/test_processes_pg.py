import uuid
from datetime import datetime, timedelta, timezone

import sqlalchemy as sa
from sqlalchemy.orm import Session

from ferryman import VERSION
from ferryman.db.base import Base
from ferryman.db.models.process import Process
from ferryman.enums import ProcessRole
from ferryman.processes import purge_silent


def test_the_purge_leaves_a_row_another_connection_holds_locked_and_never_waits_for_it(pg_config):
    # The scheduler purges from its loop. A process stopped mid-beat keeps its row locked for as
    # long as its connection lives: the purge takes the rows it can and comes back.
    engine = sa.create_engine(
        f"postgresql+psycopg2://{pg_config['user']}:{pg_config['password']}"
        f"@{pg_config['host']}:{pg_config['port']}/{pg_config['dbname']}"
    )
    Base.metadata.create_all(engine)
    long_ago = datetime.now(timezone.utc) - timedelta(days=2)
    held, free = uuid.uuid4(), uuid.uuid4()
    with Session(engine) as s:
        for id_ in (held, free):
            s.add(
                Process(
                    id=id_,
                    role=ProcessRole.WORKER,
                    name=f"w-{id_.hex[:6]}",
                    version=VERSION,
                    started_at=long_ago,
                    last_seen_at=long_ago,
                    state={},
                )
            )
        s.commit()

    with engine.connect() as holder, Session(engine) as s:
        holder.execute(sa.update(Process).where(Process.id == held).values(state={"beat": "unfinished"}))
        s.execute(sa.text("SET lock_timeout = '2s'"))
        assert purge_silent(s) == 1
        holder.rollback()

    with Session(engine) as s:
        assert set(s.scalars(sa.select(Process.id).where(Process.id.in_([held, free])))) == {held}
        assert purge_silent(s) == 1
    engine.dispose()
