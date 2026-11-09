from datetime import datetime, timedelta, timezone

from sqlalchemy import func, select

from dataroute.api.pipelines import _latest_runs, _places, _run_summary
from dataroute.db.models.pipeline import Pipeline
from dataroute.db.models.pipeline_run import PipelineRun
from dataroute.enums import RunStatus

WINDOWS = {"24h": timedelta(hours=24), "7d": timedelta(days=7), "30d": timedelta(days=30)}


def data_flow(session, tenant_id, window: str) -> dict:
    since = datetime.now(timezone.utc) - WINDOWS[window]
    pipelines = session.scalars(select(Pipeline).where(Pipeline.tenant_id == tenant_id)).all()
    # Each pipeline's latest run is read before its totals: a run that finishes between the two
    # reads then shows as still running, and the page's next poll counts it. Read the other way
    # round, it showed as finished with its rows missing, and the page stopped asking.
    latest = _latest_runs(session, [p.id for p in pipelines])
    # Rows moved are rows read by successful runs, as the record totals count them (_stats): a
    # failed run's count is partial and its retry reads the same rows again. Runs are placed in
    # the window by queued_at, the column retention purges by and the tenant's runs are indexed on.
    moved = {
        pipeline_id: (runs, int(rows))
        for pipeline_id, runs, rows in session.execute(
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
    # The oldest run kept: when it is inside the window, retention (or a young deployment) means
    # the totals start there, not at the window's start.
    oldest = session.scalar(select(func.min(PipelineRun.queued_at)).where(PipelineRun.tenant_id == tenant_id))
    if oldest is not None and oldest.tzinfo is None:
        oldest = oldest.replace(tzinfo=timezone.utc)
    places = _places(session, pipelines)
    items = []
    for p in pipelines:
        reads_from, writes_to, source_connector, destination_connector, source_name, destination_name = places[p.id]
        runs, rows = moved.get(p.id, (0, 0))
        items.append({
            "id": str(p.id),
            "name": p.name,
            "status": p.status.value,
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
        })
    return {
        "window": window,
        "since": since.isoformat(),
        "counted_since": oldest.isoformat() if oldest is not None and oldest > since else None,
        "pipelines": items,
    }
