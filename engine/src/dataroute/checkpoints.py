from datetime import datetime, timezone

import sqlalchemy as sa

from dataroute.db.models.pipeline_run import PipelineRun

# Before any run: a pipeline never moved bounds its runs from here, so the condition stays one
# indexed range on queued_at rather than an OR the planner can't bound.
_NEVER = datetime(1970, 1, 1, tzinfo=timezone.utc)


def since_move(moved_at):
    # The runs whose checkpoints a pipeline may still read: those queued since its connection last
    # moved it (#161), whose watermarks and positions describe where it reads and writes now. A
    # move is refused while the pipeline has a run queued or in progress, so every run before it
    # had finished. Takes the pipeline's moved_at, or the column for a query across pipelines.
    if moved_at is None:
        return sa.true()
    if isinstance(moved_at, datetime):
        return PipelineRun.queued_at >= moved_at
    return PipelineRun.queued_at >= sa.func.coalesce(moved_at, _NEVER)
