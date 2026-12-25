import logging
import time as time_module
import uuid
from datetime import datetime, timezone
from typing import cast

import sqlalchemy as sa
from prometheus_client import Counter
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from ferryman import parameters
from ferryman.connectors.base import close_quietly
from ferryman.connectors.registry import ConnectorRegistry
from ferryman.connectors.validation import validate_connector_config
from ferryman.db.models.connection import Connection
from ferryman.db.models.job import JobRun, SqlStepRun
from ferryman.db.session import rows_changed, storable
from ferryman.enums import ConnectionStatus, RunStatus
from ferryman.errors import PipelineConfigError
from ferryman.logs import log_context
from ferryman.ops import Progress
from ferryman.secrets import EnvSecretResolver, SecretResolver, resolve_connection
from ferryman.utc import aware
from ferryman.worker.heartbeat import ClaimHeartbeat, ClaimLost, time_limit
from ferryman.worker.signals import ShutdownFlag

# A job's SQL step (#431), run by a worker: one attempt is one sql_step_runs row, claimed with a
# fresh token that fences every write to it, as a pipeline run's is. It has no staging and no
# stages: QUEUED, RUNNING, then how it ended. Its liveness is on its own row (heartbeat_at), since
# run_claims belongs to pipeline runs.

log = logging.getLogger(__name__)

_RECORD_ATTEMPTS = 3
_RECORD_RETRY_DELAY = 2.0

SQL_STEPS_FINISHED = Counter(
    "ferryman_sql_steps_finished",
    "SQL steps of job runs this worker stopped executing, by how they ended: succeeded, failed, "
    "config_error (an error a retry would repeat), timed_out, handed_back (a graceful stop) or "
    "claim_lost (canceled, or ended under it).",
    ["outcome"],
)


def _held() -> sa.ColumnElement[bool]:
    # Its connection paused or disabled (#484): the step stays queued until the connection is back.
    return sa.exists().where(Connection.id == SqlStepRun.connection_id, Connection.status != ConnectionStatus.ACTIVE)


def claim_next(
    session: Session, worker_id: str, process_id: uuid.UUID | None = None
) -> tuple[uuid.UUID, uuid.UUID] | None:
    # The oldest queued step that is due, in a transaction of its own: its id and the token it
    # runs under. A status-guarded UPDATE, so two workers never take one step.
    now = datetime.now(timezone.utc)
    due = sa.or_(SqlStepRun.scheduled_for.is_(None), SqlStepRun.scheduled_for <= now)
    candidates = session.scalars(
        sa.select(SqlStepRun.id)
        .where(SqlStepRun.status == RunStatus.QUEUED, due, ~_held())
        .order_by(SqlStepRun.queued_at.asc())
        .limit(10)
    ).all()
    for run_id in candidates:
        token = uuid.uuid4()
        claimed = session.execute(
            sa.update(SqlStepRun)
            .where(SqlStepRun.id == run_id, SqlStepRun.status == RunStatus.QUEUED, ~_held())
            .values(
                status=RunStatus.RUNNING,
                worker_id=worker_id,
                process_id=process_id,
                claim_token=token,
                heartbeat_at=now,
                started_at=now,
            )
            .execution_options(synchronize_session=False)
        )
        session.commit()
        if rows_changed(claimed) == 1:
            return run_id, token
    session.rollback()
    return None


def _owned(run_id: uuid.UUID, token: uuid.UUID):
    return (SqlStepRun.id == run_id, SqlStepRun.claim_token == token, SqlStepRun.status == RunStatus.RUNNING)


class SqlStepHeartbeat(ClaimHeartbeat):
    # The claim heartbeat's thread, deadline and callbacks, over a SQL step's own row.
    def beat(self) -> None:
        with Session(self._engine) as session:
            result = session.execute(
                sa.update(SqlStepRun)
                .where(*_owned(self._run_id, cast(uuid.UUID, self._claim_token)))
                .values(heartbeat_at=datetime.now(timezone.utc))
                .execution_options(synchronize_session=False)
            )
            session.commit()
        if rows_changed(result) == 0:
            self._lost.set()

    def expire(self) -> bool:
        with Session(self._engine) as session:
            result = session.execute(
                sa.update(SqlStepRun)
                .where(*_owned(self._run_id, cast(uuid.UUID, self._claim_token)))
                .values(
                    status=RunStatus.FAILED,
                    completed_at=datetime.now(timezone.utc),
                    error_message=self._timeout_message,
                    claim_token=None,
                    worker_id=None,
                )
                .execution_options(synchronize_session=False)
            )
            session.commit()
        return rows_changed(result) == 1


class SqlStepExecutor:
    def __init__(
        self,
        session: Session,
        registry: ConnectorRegistry,
        secret_resolver: SecretResolver | None = None,
        heartbeat_interval_seconds: float | None = None,
        shutdown: ShutdownFlag | None = None,
        progress: Progress | None = None,
        run_timeout_seconds: float | None = None,
    ) -> None:
        self._session = session
        self._registry = registry
        self._secret_resolver = secret_resolver or EnvSecretResolver()
        self._heartbeat_interval = heartbeat_interval_seconds
        self._shutdown = shutdown
        self._progress = progress
        self._run_timeout = run_timeout_seconds

    def execute(self, run_id: uuid.UUID, token: uuid.UUID) -> None:
        with log_context(sql_step_run_id=run_id):
            self._execute(run_id, token)

    def _execute(self, run_id: uuid.UUID, token: uuid.UUID) -> None:
        run = self._session.get(SqlStepRun, run_id, populate_existing=True)
        if run is None or run.claim_token != token:
            # Canceled between the claim and here: nothing was opened.
            self._session.rollback()
            return
        job_run = self._session.get(JobRun, run.job_run_id)
        # Copied out of the session: nothing below reads the control plane for what to run.
        steps = [dict(s) for s in job_run.steps] if job_run is not None else []
        position = run.position
        step = steps[position] if job_run is not None else {}
        named = (
            {
                "run": {
                    "id": str(job_run.id),
                    "scheduled_for": aware(job_run.scheduled_for),
                    "started_at": aware(job_run.queued_at),
                },
                "custom": dict(job_run.parameters or {}),
                "outputs": dict(job_run.outputs or {}),
            }
            if job_run is not None
            else None
        )
        tenant_id, connection_id = run.tenant_id, run.connection_id
        started = time_module.monotonic()
        if self._shutdown is not None and self._shutdown.is_set():
            self._hand_back(run_id, token)
            SQL_STEPS_FINISHED.labels("handed_back").inc()
            return
        log.info("SQL step started (attempt %d)", run.attempt)
        destination = None
        connectors: list = []
        heartbeat = None
        outcome = "failed"
        if self._heartbeat_interval:
            limit = self._run_timeout
            heartbeat = SqlStepHeartbeat(
                cast(sa.Engine, self._session.get_bind()),
                run_id,
                token,
                self._heartbeat_interval,
                on_beat=self._progress.beat if self._progress else None,
                deadline=started + limit if limit else None,
                timeout_message=(
                    f"The step exceeded its time limit of {time_limit(limit)} and was stopped." if limit else ""
                ),
                on_timeout=lambda: _cancel(connectors),
                on_lost=lambda: _cancel(connectors),
            )
            heartbeat.start()
        try:
            statement = step.get("statement")
            if not statement:
                raise PipelineConfigError("The step has no SQL to run")
            connection = self._session.get(Connection, connection_id)
            if connection is None or connection.tenant_id != tenant_id:
                raise PipelineConfigError("The step's connection no longer exists")
            if "destination" not in connection.roles:
                raise PipelineConfigError(f"Connection '{connection.name}' is no longer a destination")
            destination = self._registry.get_destination(connection.connector)
            if not destination.runs_sql:
                raise PipelineConfigError(f"{destination.display_name or destination.name} can't run SQL")
            connectors.append(destination)
            resolved = resolve_connection(
                connection.config,
                connection.cloud_credential_id,
                self._secret_resolver,
                self._session,
                connector=destination,
                tenant_id=tenant_id,
            )
            validate_connector_config(destination, resolved)
            # The parameters its text names (#582), worked out before anything is opened and kept
            # on the attempt: what it ran with is what its page shows.
            values = parameters.resolve(steps, position, **named) if named is not None else {}
            if values:
                self._keep(run_id, token, {key: value.stored() for key, value in values.items()})
            # Nothing of the control plane stays open while the statement runs, however long.
            self._session.rollback()
            destination.connect(resolved)
            # Ended while it was connecting (a cancel, its time limit): the cancel found no
            # statement to stop, so none is sent.
            if heartbeat is not None and (heartbeat.lost or heartbeat.timed_out):
                raise ClaimLost(run_id)
            rows = destination.run_sql(statement, values)
            self._record(run_id, token, status=RunStatus.SUCCEEDED, rows_affected=rows)
            outcome = "succeeded"
        except ClaimLost:
            outcome = "timed_out" if heartbeat is not None and heartbeat.timed_out else "claim_lost"
        except PipelineConfigError as exc:
            outcome = self._ended(run_id, token, heartbeat, RunStatus.CONFIG_ERROR, str(exc), "config_error")
        except (KeyboardInterrupt, SystemExit):
            raise
        except BaseException as exc:
            log.warning("SQL step failed", exc_info=True)
            outcome = self._ended(run_id, token, heartbeat, RunStatus.FAILED, f"{type(exc).__name__}: {exc}", "failed")
        finally:
            SQL_STEPS_FINISHED.labels(outcome).inc()
            log.info("SQL step finished: %s after %.1fs", outcome, time_module.monotonic() - started)
            if heartbeat is not None:
                heartbeat.stop()
            if destination is not None:
                close_quietly(destination)
            self._session.rollback()

    def _ended(self, run_id, token, heartbeat, status: RunStatus, message: str, outcome: str) -> str:
        # The canceled call raising: whoever ended the step recorded what became of it.
        if heartbeat is not None and heartbeat.timed_out:
            return "timed_out"
        if heartbeat is not None and heartbeat.lost:
            return "claim_lost"
        try:
            self._record(run_id, token, status=status, error_message=storable(message))
        except ClaimLost:
            return "claim_lost"
        return outcome

    def _keep(self, run_id: uuid.UUID, token: uuid.UUID, values: dict) -> None:
        kept = self._session.execute(
            sa.update(SqlStepRun)
            .where(*_owned(run_id, token))
            .values(parameters=values)
            .execution_options(synchronize_session=False)
        )
        self._session.commit()
        if rows_changed(kept) != 1:
            raise ClaimLost(run_id)

    def _record(self, run_id: uuid.UUID, token: uuid.UUID, **values) -> None:
        # Fenced on the token and RUNNING. A control plane that can't be reached is tried again:
        # left unrecorded, the step would be ended FAILED by the stale sweep though its SQL ran.
        for attempt in range(1, _RECORD_ATTEMPTS + 1):
            self._session.rollback()
            try:
                result = self._session.execute(
                    sa.update(SqlStepRun)
                    .where(*_owned(run_id, token))
                    .values(completed_at=datetime.now(timezone.utc), claim_token=None, **values)
                    .execution_options(synchronize_session=False)
                )
                self._session.commit()
            except SQLAlchemyError:
                log.warning("SQL step %s: recording its end failed (attempt %d)", run_id, attempt)
                if attempt == _RECORD_ATTEMPTS:
                    raise ClaimLost(run_id) from None
                time_module.sleep(_RECORD_RETRY_DELAY)
                continue
            if rows_changed(result) != 1:
                raise ClaimLost(run_id)
            return

    def _hand_back(self, run_id: uuid.UUID, token: uuid.UUID) -> None:
        # A stop asked for before anything was sent: back to the queue, no attempt spent.
        self._session.execute(
            sa.update(SqlStepRun)
            .where(*_owned(run_id, token))
            .values(status=RunStatus.QUEUED, worker_id=None, claim_token=None, heartbeat_at=None, started_at=None)
            .execution_options(synchronize_session=False)
        )
        self._session.commit()


def _cancel(connectors: list) -> None:
    for connector in list(connectors):
        connector.cancel()
