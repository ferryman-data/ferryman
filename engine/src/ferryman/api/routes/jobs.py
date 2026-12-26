import uuid

from fastapi import APIRouter, Depends, HTTPException, Response
from sqlalchemy.orm import Session

from ferryman.api import audit
from ferryman.api import connection_access as access
from ferryman.api import jobs as svc
from ferryman.api.deps import get_session, require
from ferryman.api.paging import DEFAULT_LIMIT
from ferryman.api.principal import Principal
from ferryman.api.schemas import JobCreate, JobOut, JobRunOut, JobRunPage, JobRunStart, JobUpdate

router = APIRouter()


def _require_sql(actor: Principal) -> None:
    # Apart from jobs:create and jobs:update: SQL sent with a connection's own sign-in does
    # whatever that sign-in may, and only jobs:sql lets someone write it.
    if "jobs:sql" not in actor.permissions:
        raise HTTPException(status_code=403, detail="Missing permission: jobs:sql")


def _require_use(db: Session, actor: Principal, connection_ids, *, referenced: bool = False) -> None:
    for connection_id in sorted(connection_ids):
        access.require_use(db, actor, connection_id, referenced=referenced)


def _steps_named(job: dict) -> list[dict]:
    # A job's steps for the audit log, a SQL step's text included: what ran with a connection's
    # sign-in is exactly what the log is for.
    return [
        {"kind": step["kind"], "pipeline": step["pipeline_name"]}
        if step["kind"] == "PIPELINE"
        else {
            "kind": step["kind"],
            "name": step["name"],
            "connection": step["connection_name"],
            "statement": step["statement"],
        }
        for step in job["steps"]
    ]


def _job_name(db: Session, actor: Principal, job_id: uuid.UUID) -> str | None:
    return audit.name_of(db, actor.tenant_id, "job", job_id)


@router.get("/jobs", response_model=list[JobOut])
def list_jobs(actor: Principal = Depends(require("jobs:view")), db: Session = Depends(get_session)):
    return svc.list_jobs(db, actor)


@router.post("/jobs", response_model=JobOut, status_code=201)
def create_job(
    body: JobCreate,
    actor: Principal = Depends(require("connections:use", "jobs:create")),
    db: Session = Depends(get_session),
):
    if svc.writes_sql(db, actor.tenant_id, None, body.steps) or svc.changes_parameters(
        db, actor.tenant_id, None, body.parameters
    ):
        _require_sql(actor)
    svc.lock_sql_connections(db, actor, body.steps)
    _require_use(db, actor, svc.connections_named(db, actor.tenant_id, body.steps), referenced=True)
    out = svc.create_job(db, actor, body)
    detail = {"steps": _steps_named(out)} | ({"parameters": out["parameters"]} if out["parameters"] else {})
    audit.record(db, actor, "job.create", "job", out["id"], out["name"], detail)
    return out


@router.get("/jobs/{job_id}", response_model=JobOut)
def get_job(job_id: uuid.UUID, actor: Principal = Depends(require("jobs:view")), db: Session = Depends(get_session)):
    return svc.get_job(db, actor, job_id)


@router.patch("/jobs/{job_id}", response_model=JobOut)
def update_job(
    job_id: uuid.UUID,
    body: JobUpdate,
    actor: Principal = Depends(require("jobs:update")),
    db: Session = Depends(get_session),
):
    svc.lock_job(db, actor.tenant_id, job_id)
    if body.steps is not None:
        if svc.writes_sql(db, actor.tenant_id, job_id, body.steps):
            _require_sql(actor)
        svc.lock_sql_connections(db, actor, body.steps)
    _require_use(db, actor, svc.connections_of(db, actor.tenant_id, job_id))
    if body.steps is not None:
        _require_use(db, actor, svc.connections_named(db, actor.tenant_id, body.steps), referenced=True)
    if body.parameters is not None and svc.changes_parameters(db, actor.tenant_id, job_id, body.parameters):
        _require_sql(actor)
    out = svc.update_job(db, actor, job_id, body)
    detail = audit.changed_fields(body)
    if body.steps is not None:
        detail = {**detail, "steps": _steps_named(out)}
    if body.parameters is not None:
        # As a SQL step's text: a parameter's default is configuration, never a row's value.
        detail = {**detail, "parameters": out["parameters"]}
    audit.record(db, actor, "job.update", "job", out["id"], out["name"], detail)
    return out


@router.post("/jobs/{job_id}/pause", response_model=JobOut)
def pause_job(
    job_id: uuid.UUID, actor: Principal = Depends(require("jobs:operate")), db: Session = Depends(get_session)
):
    svc.lock_job(db, actor.tenant_id, job_id)
    _require_use(db, actor, svc.connections_of(db, actor.tenant_id, job_id))
    out = svc.set_status(db, actor, job_id, "pause")
    audit.record(db, actor, "job.pause", "job", out["id"], out["name"])
    return out


@router.post("/jobs/{job_id}/resume", response_model=JobOut)
def resume_job(
    job_id: uuid.UUID, actor: Principal = Depends(require("jobs:operate")), db: Session = Depends(get_session)
):
    svc.lock_job(db, actor.tenant_id, job_id)
    _require_use(db, actor, svc.connections_of(db, actor.tenant_id, job_id))
    out = svc.set_status(db, actor, job_id, "resume")
    audit.record(db, actor, "job.resume", "job", out["id"], out["name"])
    return out


@router.delete("/jobs/{job_id}", status_code=204)
def delete_job(
    job_id: uuid.UUID, actor: Principal = Depends(require("jobs:delete")), db: Session = Depends(get_session)
):
    svc.lock_job(db, actor.tenant_id, job_id)
    before = svc.get_job(db, actor, job_id)
    _require_use(db, actor, svc.connections_of(db, actor.tenant_id, job_id))
    svc.delete_job(db, actor.tenant_id, job_id)
    audit.record(db, actor, "job.delete", "job", job_id, before["name"])
    return Response(status_code=204)


@router.get("/jobs/{job_id}/runs", response_model=JobRunPage)
def list_job_runs(
    job_id: uuid.UUID,
    limit: int = DEFAULT_LIMIT,
    offset: int = 0,
    actor: Principal = Depends(require("jobs:view")),
    db: Session = Depends(get_session),
):
    return svc.list_runs(db, actor, job_id, limit, offset)


@router.post("/jobs/{job_id}/runs", response_model=JobRunOut, status_code=201)
def trigger_job_run(
    job_id: uuid.UUID,
    body: JobRunStart | None = None,
    actor: Principal = Depends(require("jobs:operate")),
    db: Session = Depends(get_session),
):
    svc.lock_job(db, actor.tenant_id, job_id)
    _require_use(db, actor, svc.connections_of(db, actor.tenant_id, job_id))
    from_step = body.from_step if body is not None else None
    given = body.parameters if body is not None else None
    out = svc.trigger_run(db, actor, job_id, from_step, given)
    detail: dict = {"job_id": str(job_id)} | ({"from_step": from_step} if from_step is not None else {})
    if given:
        # Which parameters the run was given, never their values: those are on the run.
        detail["parameters"] = sorted(given)
    audit.record(db, actor, "job_run.trigger", "job_run", out["id"], _job_name(db, actor, job_id), detail)
    return out


@router.get("/job-runs/{run_id}", response_model=JobRunOut)
def get_job_run(
    run_id: uuid.UUID, actor: Principal = Depends(require("jobs:view")), db: Session = Depends(get_session)
):
    return svc.get_run(db, actor, run_id)


@router.post("/job-runs/{run_id}/retry", response_model=JobRunOut, status_code=201)
def retry_job_run(
    run_id: uuid.UUID, actor: Principal = Depends(require("jobs:operate")), db: Session = Depends(get_session)
):
    # A new run of the job as it is now, so by the job's steps now, as Run now asks. An unknown
    # run is the service's 404.
    job_id = svc.job_of_run(db, actor.tenant_id, run_id)
    svc.lock_job(db, actor.tenant_id, job_id)
    _require_use(db, actor, svc.connections_of(db, actor.tenant_id, job_id))
    out = svc.retry_run(db, actor, run_id)
    detail = {"job_id": str(job_id), "retry_of": str(run_id), "from_step": out["start_step"]}
    audit.record(db, actor, "job_run.retry", "job_run", out["id"], _job_name(db, actor, job_id), detail)
    return out


@router.post("/job-runs/{run_id}/cancel", response_model=JobRunOut)
def cancel_job_run(
    run_id: uuid.UUID, actor: Principal = Depends(require("jobs:operate")), db: Session = Depends(get_session)
):
    # By the steps the run was queued with, whatever its job's are now. An unknown run is the
    # service's 404.
    _require_use(db, actor, svc.connections_of_run(db, actor.tenant_id, run_id))
    out = svc.cancel_run(db, actor, run_id)
    name = _job_name(db, actor, uuid.UUID(str(out["job_id"])))
    audit.record(db, actor, "job_run.cancel", "job_run", run_id, name, {"job_id": str(out["job_id"])})
    return out
