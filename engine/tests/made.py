import uuid
from datetime import datetime, timezone

from ferryman import data_loss
from ferryman.db.models.pipeline_run import PipelineRun
from ferryman.db.models.run_claim import RunClaim
from ferryman.enums import RunStatus


def made_with(monkeypatch, connector, **defaults):
    # Every instance of this connector a test makes gets these settings unless it gives its own:
    # they are given when a connector is made, so a class attribute would be hidden by the instance's.
    make = connector.__init__

    def init(self, **settings):
        make(self, **{**defaults, **settings})

    monkeypatch.setattr(connector, "__init__", init)


def claimed_run(session, pipeline, *, queued_at: datetime | None = None, **fields) -> PipelineRun:
    # A run as the executor is handed one: claimed by a worker, with the claim row its heartbeat keeps.
    run = PipelineRun(
        id=uuid.uuid4(),
        tenant_id=pipeline.tenant_id,
        pipeline_id=pipeline.id,
        status=RunStatus.CLAIMED,
        claim_token=uuid.uuid4(),
        queued_at=queued_at or datetime.now(timezone.utc),
        worker_id="w0",
        **fields,
    )
    session.add(run)
    session.commit()
    session.add(RunClaim(run_id=run.id, worker_id="w0"))
    session.commit()
    return run


def accept_found_loss(session, pipeline) -> bool:
    # What a person does on the pipeline's page after a run stopped on data loss nobody accepted.
    session.refresh(pipeline)
    found = pipeline.data_loss_unacknowledged
    if not found:
        return False
    pipeline.data_loss_acknowledged = data_loss.accepted(
        pipeline.data_loss_acknowledged, found, "tester", datetime.now(timezone.utc)
    )
    pipeline.data_loss_unacknowledged = None
    session.commit()
    return True
