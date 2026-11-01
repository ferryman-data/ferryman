from datetime import datetime

import sqlalchemy as sa

from dataroute.db.models.pipeline_run import PipelineRun


def since_move(moved_at):
    # The runs whose checkpoints a pipeline may still read: those queued since its connection last
    # moved it (#161), whose watermarks and positions describe where it reads and writes now. A
    # move is refused while the pipeline has a run queued or in progress, so every run before it
    # had finished. Takes the pipeline's moved_at, or the column for a query across pipelines.
    if moved_at is None:
        return sa.true()
    if isinstance(moved_at, datetime):
        return PipelineRun.queued_at >= moved_at
    return sa.or_(moved_at.is_(None), PipelineRun.queued_at >= moved_at)
