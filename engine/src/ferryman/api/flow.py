import uuid
from datetime import datetime, timedelta, timezone

from sqlalchemy import exists, func, select
from sqlalchemy.orm import Session

from ferryman import jobs
from ferryman.api.pipelines import _latest_runs, _places, _run_summary, holding_connections
from ferryman.db.models.pipeline import Pipeline
from ferryman.db.models.pipeline_run import PipelineRun
from ferryman.enums import RunStatus
from ferryman.retention import _protected_runs
from ferryman.utc import aware

WINDOWS = {"24h": timedelta(hours=24), "7d": timedelta(days=7), "30d": timedelta(days=30)}


def _history_from(db: Session, tenant_id: uuid.UUID):
    # Where the run history still kept starts. Retention keeps each pipeline's latest run, latest
    # success and latest checkpoint run whatever their age (retention._protected_runs), so an idle pipeline's
    # can be far older than what was purged; the oldest of the other runs is where purging
    # stopped. With only those runs left, the oldest of them (a young deployment's first run).
    def oldest(*also):
        found = db.scalar(select(func.min(PipelineRun.queued_at)).where(PipelineRun.tenant_id == tenant_id, *also))
        return aware(found)

    protected = _protected_runs()
    return oldest(~exists().where(protected.c.id == PipelineRun.id)) or oldest()


def data_flow(db: Session, tenant_id: uuid.UUID, window: str) -> dict:
    since = datetime.now(timezone.utc) - WINDOWS[window]
    pipelines = db.scalars(select(Pipeline).where(Pipeline.tenant_id == tenant_id)).all()
    # Each pipeline's latest run is read before its totals: a run that finishes between the two
    # reads then shows as still running, and the page's next poll counts it. Read the other way
    # round, it showed as finished with its rows missing, and the page stopped asking.
    latest = _latest_runs(db, [p.id for p in pipelines])
    # Rows moved are rows read by successful runs, as the record totals count them (_stats): a
    # failed run's count is partial and its retry reads the same rows again. Runs are placed in
    # the window by queued_at, the column retention purges by and the tenant's runs are indexed on.
    moved = {
        pipeline_id: (runs, int(rows))
        for pipeline_id, runs, rows in db.execute(
            select(
                PipelineRun.pipeline_id,
                func.count(),
                func.coalesce(func.sum(PipelineRun.records_extracted), 0),
            )
            .where(
                PipelineRun.tenant_id == tenant_id,
                PipelineRun.queued_at >= since,
                PipelineRun.status == RunStatus.SUCCEEDED,
            )
            .group_by(PipelineRun.pipeline_id)
        )
    }
    oldest = _history_from(db, tenant_id)
    places = _places(db, pipelines)
    held = holding_connections(db, [p.id for p in pipelines])
    in_job = jobs.job_of_pipeline(db, [p.id for p in pipelines])
    items = []
    for p in pipelines:
        reads_from, writes_to, source_connector, destination_connector, source_name, destination_name = places[p.id]
        runs, rows = moved.get(p.id, (0, 0))
        items.append(
            {
                "id": str(p.id),
                "name": p.name,
                "status": p.status.value,
                "held_by": held.get(p.id),
                "job": in_job.get(p.id),
                "last_run": _run_summary(latest.get(p.id)),
                "source_connection_id": str(p.source_config_id),
                "source_connection_name": source_name,
                "source_connector": source_connector,
                "destination_connection_id": str(p.destination_config_id),
                "destination_connection_name": destination_name,
                "destination_connector": destination_connector,
                "reads_from": reads_from,
                "writes_to": writes_to,
                "succeeded_runs": runs,
                "rows": rows,
            }
        )
    return {
        "window": window,
        "since": since.isoformat(),
        "history_from": oldest.isoformat() if oldest is not None and oldest > since else None,
        "pipelines": items,
    }
