from collections.abc import Iterable

import sqlalchemy as sa

from dataroute.db.models.pipeline import Pipeline
from dataroute.db.models.pipeline_slot import PipelineSlot
from dataroute.enums import ReadStrategy


def unused_slots(session, also: Iterable[str] = ()) -> list[str]:
    # The pipelines, as id hexes, whose replication slots (dr_slot_<hex>) nothing reads: this
    # deployment's, deleted or no longer CDC. A paused CDC pipeline keeps its slot. Every tenant's,
    # since slots live per source database, which tenants share. `also` adds pipelines known to be
    # this deployment's whose slot on one database is no longer read (deleted, or moved off it).
    cdc = sa.select(Pipeline.id).where(Pipeline.read_strategy == ReadStrategy.CDC)
    ids = session.scalars(sa.select(PipelineSlot.pipeline_id).where(PipelineSlot.pipeline_id.not_in(cdc)))
    return sorted({pid.hex for pid in ids} | set(also))
