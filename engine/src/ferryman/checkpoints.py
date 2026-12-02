from datetime import datetime, timezone

import sqlalchemy as sa

from ferryman.db.models.pipeline_run import PipelineRun
from ferryman.latest import latest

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


def holds_checkpoint(moved_at):
    # A run whose checkpoint its pipeline may still read.
    return PipelineRun.checkpoint_data.is_not(None), since_move(moved_at)


def latest_checkpoint(pipeline_id, moved_at, *also, columns=(PipelineRun.checkpoint_data,)):
    # The run a pipeline's next read starts from: its newest holding a checkpoint, queued since
    # its last move. Every read of a past run's checkpoint is this one, with whatever it adds.
    return latest(
        PipelineRun, PipelineRun.pipeline_id == pipeline_id, *holds_checkpoint(moved_at), *also, columns=columns
    )
