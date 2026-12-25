import dataclasses
import json
import logging
import math
import time as time_module
import traceback
import uuid
from collections.abc import Callable
from datetime import date, datetime, time, timezone
from decimal import Decimal
from typing import Any, cast

import sqlalchemy as sa
from prometheus_client import Counter, Histogram
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from ferryman import data_loss
from ferryman.alerts import record_run_finished
from ferryman.checkpoints import latest_checkpoint
from ferryman.connectors.base import ChangeRead, IncrementalRead, Read, SchemaChanges, WriteResult, can_be_a_watermark
from ferryman.connectors.registry import ConnectorRegistry
from ferryman.connectors.validation import (
    accepted_key,
    apply_namespace,
    check_column_names,
    checked_read_options,
    chosen_columns,
    effective_target,
    make_destination,
    validate_capabilities,
    validate_chosen_columns,
    validate_connector_config,
    validate_key_acceptance,
    validate_row_cap,
    validate_source_stream,
)
from ferryman.db.models.connection import Connection
from ferryman.db.models.pipeline import Pipeline
from ferryman.db.models.pipeline_run import PipelineRun
from ferryman.db.models.run_claim import RunClaim
from ferryman.db.models.schema_change import SchemaChangeEvent
from ferryman.db.session import rows_changed, storable
from ferryman.enums import (
    ACTIVE_RUN_STATUSES,
    CHANGE_READS,
    TERMINAL_RUN_STATUSES,
    CancelCause,
    PipelineStatus,
    ReadStrategy,
    RunStatus,
    SchemaChangeKind,
    WriteMode,
)
from ferryman.errors import PipelineConfigError
from ferryman.latest import latest
from ferryman.logs import bind_log_context, log_context
from ferryman.ops import Progress
from ferryman.records import Batch, Record
from ferryman.run_limits import let_go
from ferryman.secrets import EnvSecretResolver, SecretResolver, resolve_connection
from ferryman.slots import unused_slots
from ferryman.worker.heartbeat import ClaimHeartbeat, ClaimLost, owns_run, time_limit
from ferryman.worker.seen_keys import SeenKeys
from ferryman.worker.signals import ShutdownFlag


def staging_table_name(pipeline_id: uuid.UUID | str) -> str:
    return f"_dr_staging_{str(pipeline_id).replace('-', '')}"


log = logging.getLogger(__name__)

# A terminal status that can't be written leaves the claim in place, so the stale-claim
# sweep re-queues the run once the heartbeat has stopped refreshing it.
_FINISH_ATTEMPTS = 3
_FINISH_RETRY_DELAY = 2.0

RUNS_FINISHED = Counter(
    "ferryman_runs_finished",
    "Runs this worker stopped executing, by how they ended: succeeded, failed, config_error, "
    "canceled, timed_out (past its time limit), handed_back (a graceful stop) or claim_lost "
    "(canceled or re-queued under it).",
    ["outcome"],
)
RUN_SECONDS = Histogram(
    "ferryman_run_duration_seconds",
    "Time this worker spent executing a run, by how it ended.",
    ["outcome"],
    buckets=(1, 5, 15, 30, 60, 120, 300, 600, 1800, 3600, 7200, 21600),
)
ROWS = Counter(
    "ferryman_rows",
    "Rows moved by runs that succeeded: extracted from the source, and inserted, updated and "
    "deleted at the destination where it can tell.",
    ["kind"],
)


def _cancel_calls(connectors: list) -> None:
    for connector in connectors:
        try:
            connector.cancel()
        except Exception:
            log.warning("Could not cancel a %s call", type(connector).__name__, exc_info=True)


class _ShuttingDown(Exception):
    pass


class _PipelineDisabled(Exception):
    # The pipeline doesn't take this run any more (disabled, or paused for a scheduled one): its
    # message says which, and `cause` what the run keeps of it (CancelCause).
    def __init__(self, message: str, cause: CancelCause) -> None:
        super().__init__(message)
        self.cause = cause


def _serialize_cursor(value: object) -> object:
    # Stored as JSON and bound back as a text parameter; the source compares it against the
    # column's own type, so these strings round-trip.
    if isinstance(value, (date, time)):
        return value.isoformat()
    if isinstance(value, (Decimal, uuid.UUID)):
        return str(value)
    if isinstance(value, float) and not math.isfinite(value):
        # Where a capped read stopped, never a watermark: JSON has no NaN or infinity, and
        # Postgres refuses the ones Python writes.
        return str(value)
    if isinstance(value, bytes):
        # Postgres's bytea hex literal; a source with binary cursors converts it back.
        return "\\x" + value.hex()
    return value


def _copied(schema, columns: list[str] | None):
    # What a run copies of the source's schema: the chosen columns it still has (#210), or all.
    if columns is None:
        return schema
    keep = [c for c in schema.columns if c in set(columns)]
    return dataclasses.replace(
        schema, columns={c: schema.columns[c] for c in keep}, not_null=schema.not_null & set(keep)
    )


def _by_batches(source, destination, read: Read | None, seen: SeenKeys | None, stream: str, columns: dict) -> bool:
    # Whether a run's rows go over as batches of the source's own text (records.Batch) rather
    # than as records: a full read or an incremental one that reads to its end, of a source that
    # hands its text over, into a destination that reads that text, with no key to check on the
    # way, and only when every column lands from that text as it lands from a record. A change
    # read only when it has no place to read changes from, so that it reads every row, and its
    # source hands that snapshot over (snapshot_by_batches).
    text = source.batch_text
    if not isinstance(text, str) or text not in destination.reads_text or seen is not None:
        return False
    if isinstance(read, ChangeRead):
        if read.checkpoint or read.lsn or read.parts or not source.snapshot_by_batches:
            return False
    elif read is not None and not (isinstance(read, IncrementalRead) and not read.row_limit):
        return False
    if isinstance(read, IncrementalRead) and read.parts and not source.parts_by_batches:
        return False
    if not source.hands_over(stream, list(columns)):
        return False
    held = [name for name, kind in columns.items() if not destination.reads_column(kind, text)]
    if not held:
        return True
    if not all(destination.holds_as_text(columns[name]) for name in held):
        return False
    return set(held) <= source.carried_as_text(stream, held)


def _full_read(pipeline: Pipeline, read: Read | None) -> Read | None:
    # The read of a restart from the beginning: no watermark, no change position (a new
    # snapshot). A full load reads in full already. Uncapped, and without the source's own early
    # end or the place it found its files at: the refill it serves is cleared by the merge, which
    # must have every row.
    if isinstance(read, ChangeRead):
        return dataclasses.replace(read, lsn=None, checkpoint=None, parts=False)
    if isinstance(read, IncrementalRead):
        return IncrementalRead(cursor_column=read.cursor_column, cursor_value=None, inclusive=read.inclusive)
    return read


def _carried_on(read: Read | None, resume: dict) -> bool:
    # Whether a read that stopped early began where a part before it stopped. A change read's
    # source says so itself: it may not take the place it was given (a container made again).
    if isinstance(read, IncrementalRead):
        return read.resume is not None
    return isinstance(read, ChangeRead) and bool(resume.get("carried_on"))


def _backfill(pipeline: Pipeline, run, read: Read | None, resume, rows: int) -> dict | None:
    # The pass a capped run is part of, as the pipeline shows it: rows read so far and when it
    # began. A run that carried on adds to it; one that didn't (a first run, a restart, a new
    # cursor or key) starts it; one that read to the end ends it.
    if resume is None:
        return None
    prior = pipeline.backfill if _carried_on(read, resume) else None
    if prior:
        return {"rows": prior.get("rows", 0) + rows, "since": prior.get("since")}
    started = run.queued_at or datetime.now(timezone.utc)
    return {"rows": rows, "since": started.isoformat()}


@dataclasses.dataclass
class _Work:
    # One execution of a run, as its stages hand it on: what the worker claimed, then what each
    # stage made for the ones after it.
    run_id: uuid.UUID
    token: uuid.UUID
    run: PipelineRun
    # The detached copy the whole run reads; None when the pipeline is gone.
    pipeline: Pipeline | None
    started: float
    # The connectors a timed-out run's calls are canceled on, once they exist: the heartbeat
    # holds this list.
    connectors: list
    heartbeat: ClaimHeartbeat | None = None
    source: Any = None
    destination: Any = None
    read: Read | None = None
    staging_table: str = ""
    target_table: str = ""
    # The columns the pipeline chose to copy (#210), None for every one, and what the
    # destination made of its table for them.
    keep: list[str] | None = None
    # The source's columns the run stages, each with its type, in the source's order.
    columns: dict[str, str] = dataclasses.field(default_factory=dict)
    prepared: SchemaChanges = dataclasses.field(default_factory=SchemaChanges)
    # What the destination would hold less of, as the run that stopped on it found it (#264).
    data_loss: list[dict] | None = None
    records_extracted: int = 0
    # Of the extract: the seconds spent inside the destination's staging writes.
    stage_seconds: float = 0.0
    # Where a capped read, or one its source ended early, stopped; None when it read to the end.
    resume: dict | None = None
    watermark: dict | None = None
    # Whether this execution recorded the run's terminal status, and how it ended, for the
    # metrics and the log; None while it has not ended.
    finished: bool = False
    outcome: str | None = None

    @property
    def cursor_column(self) -> str | None:
        return self.read.cursor_column if isinstance(self.read, IncrementalRead) else None


class RunExecutor:
    def __init__(
        self,
        session: Session,
        registry: ConnectorRegistry,
        worker_id: str,
        batch_size: int = 20_000,
        secret_resolver: SecretResolver | None = None,
        heartbeat_interval_seconds: float | None = None,
        shutdown: ShutdownFlag | None = None,
        progress: Progress | None = None,
        run_timeout_seconds: float | None = None,
        stale_claim_threshold_seconds: float | None = None,
    ) -> None:
        # How long a run expired at its time limit keeps its place under its connections' limits,
        # unless this executor lets go first (_let_go).
        self._release_hold = stale_claim_threshold_seconds
        self._session = session
        self._registry = registry
        self._worker_id = worker_id
        self._batch_size = batch_size
        self._secret_resolver = secret_resolver or EnvSecretResolver()
        self._heartbeat_interval = heartbeat_interval_seconds
        self._shutdown = shutdown
        self._progress = progress
        self._run_timeout = run_timeout_seconds

    def execute(self, run_id: uuid.UUID, claim_token: uuid.UUID | None = None) -> None:
        # claim_token: the claim this execution runs under, as the worker took it. The row no
        # longer has it once the run is canceled.
        with log_context(run_id=run_id):
            self._execute(run_id, claim_token)

    def _execute(self, run_id: uuid.UUID, claimed: uuid.UUID | None = None) -> None:
        run = self._session.get(PipelineRun, run_id)
        if run is None:
            self._session.execute(sa.delete(RunClaim).where(RunClaim.run_id == run_id))
            self._session.commit()
            return
        bind_log_context(pipeline_id=run.pipeline_id)

        # Every write below is conditioned on this token. If the stale-claim sweep re-queued
        # the run and another worker claimed it, the writes stop matching and this execution
        # stops without touching the new owner's status, checkpoint or claim.
        token = run.claim_token
        if token is None:
            # Cancel and the stale-claim sweep clear the token, and `claim_token = NULL`
            # would match it, so every fenced write below would resurrect the run.
            # A cancel that came between the claim and here kept the run's place under its
            # connections' limits for a worker with nothing open: give it up at once.
            self._give_up_place(run_id, claimed)
            return
        if claimed is not None and token != claimed:
            # Taken back and claimed again by another worker before this one got here: the row's
            # token is that claim's. Run under it, this execution would fence its writes on, and
            # at its end give up the hold of, a claim that is not its own. It opens nothing.
            log.info("Run not started: another worker has claimed it since")
            return
        log.info("Run started (attempt %d)", run.attempt)
        pipeline = self._session.get(Pipeline, run.pipeline_id)
        if pipeline is not None:
            # A copy outside the session, so the commits below can't expire it: the run
            # validates, stages and applies under one config even if an edit commits mid-run.
            pipeline = Pipeline(**{c.key: getattr(pipeline, c.key) for c in sa.inspect(Pipeline).column_attrs})
        work = _Work(run_id, token, run, pipeline, started=time_module.monotonic(), connectors=[])
        work.heartbeat = self._start_heartbeat(work)

        try:
            self._run_stages(work)

        except ClaimLost:
            work.outcome = "timed_out" if work.heartbeat is not None and work.heartbeat.timed_out else "claim_lost"
            self._session.rollback()

        except _ShuttingDown:
            work.outcome = "handed_back"
            self._hand_back(run_id, token)

        except _PipelineDisabled as exc:
            work.outcome = "canceled"
            work.finished = self._finish(run_id, token, RunStatus.CANCELED, str(exc), cancel_cause=exc.cause)

        except PipelineConfigError as exc:
            work.outcome = "config_error"
            log.warning("Run stopped on a configuration error: %s", exc)
            found = work.data_loss
            work.finished = self._finish(
                run_id,
                token,
                RunStatus.CONFIG_ERROR,
                traceback.format_exc(),
                # Kept with the run's end, for the pipeline's page to ask for.
                before=(lambda: self._unaccepted(cast(Pipeline, work.pipeline), found)) if found is not None else None,
            )

        except (KeyboardInterrupt, SystemExit):
            raise

        # Not only Exception: a Rust panic inside a connector's library (delta-rs) arrives as a
        # BaseException, and one that went by left the run active and ended the worker.
        except BaseException:
            if work.heartbeat is not None and work.heartbeat.timed_out:
                # The canceled call raising: the run is already recorded FAILED, and this
                # finish only finds its claim revoked.
                work.outcome = "timed_out"
                self._session.rollback()
            elif work.heartbeat is not None and work.heartbeat.lost:
                # The same, for a run canceled or reclaimed while a call was blocked: whoever
                # took the claim recorded what became of the run.
                work.outcome = "claim_lost"
                self._session.rollback()
            else:
                work.outcome = "failed"
                log.exception("Run failed")
                work.finished = self._finish(run_id, token, RunStatus.FAILED, traceback.format_exc())

        finally:
            self._wind_up(work)

    def _run_stages(self, work: _Work) -> None:
        # A run's stages, in order (QUEUED and CLAIMED are the scheduler's and the worker's): each
        # takes what the ones before it left on `work`. Whatever one raises is _execute's to
        # record.
        pipeline = self._check_it_may_start(work)
        source_cfg, dest_cfg = self._make_connectors(work, pipeline)
        self._connect(work, pipeline, source_cfg, dest_cfg)
        self._prepare(work, pipeline)
        self._extract(work, pipeline)
        result = self._merge(work, pipeline)
        changed = self._succeed(work, pipeline, result)
        self._after_success(work, changed)

    def _start_heartbeat(self, work: _Work) -> ClaimHeartbeat | None:
        if not self._heartbeat_interval:
            return None
        limit = (work.pipeline.run_timeout_seconds if work.pipeline is not None else None) or self._run_timeout
        connectors = work.connectors
        # The worker's loop is blocked in this call for the whole run, so the heartbeat
        # thread is what tells the liveness probe the worker is still going, and what
        # enforces the time limit.
        heartbeat = ClaimHeartbeat(
            cast(sa.Engine, self._session.get_bind()),
            work.run_id,
            work.token,
            self._heartbeat_interval,
            on_beat=self._progress.beat if self._progress else None,
            deadline=work.started + limit if limit else None,
            timeout_message=(
                f"The run exceeded its time limit of {time_limit(limit)} and was stopped." if limit else ""
            ),
            on_timeout=lambda: _cancel_calls(connectors),
            on_lost=lambda: _cancel_calls(connectors),
            release_hold_seconds=self._release_hold,
        )
        heartbeat.start()
        return heartbeat

    def _check_it_may_start(self, work: _Work) -> Pipeline:
        pipeline, run = work.pipeline, work.run
        if pipeline is None:
            raise PipelineConfigError(f"Pipeline {run.pipeline_id} not found for run {work.run_id}")
        # DISABLED is a hard stop (a delete relies on it to keep new work out), but a run
        # queued before the disable is still claimed. Paused stops the schedule: a run the
        # scheduler queued is canceled, as the pause cancels those already queued (#127), and
        # this one was queued by a scheduler that read the pipeline before the pause
        # committed. A manual run still runs while paused.
        if pipeline.status == PipelineStatus.DISABLED:
            raise _PipelineDisabled("The pipeline was disabled before this run started.", CancelCause.DISABLE)
        if pipeline.status == PipelineStatus.PAUSED and (run.scheduled_for is not None or run.job_run_id is not None):
            raise _PipelineDisabled("The pipeline was paused before this run started.", CancelCause.PAUSE)
        return pipeline

    def _make_connectors(self, work: _Work, pipeline: Pipeline) -> tuple[Connection, Connection]:
        # Every check of the pipeline's own settings, then the two connectors, each made with the
        # settings it is given: all of it before anything is connected to, so a misconfiguration
        # fails fast without opening connections or creating tables.
        source_cfg = self._session.get(Connection, pipeline.source_config_id)
        dest_cfg = self._session.get(Connection, pipeline.destination_config_id)
        if source_cfg is None or dest_cfg is None:
            raise PipelineConfigError(f"Source or destination config missing for pipeline {pipeline.id}")
        for cfg, role in ((source_cfg, "source"), (dest_cfg, "destination")):
            if role not in cfg.roles:
                raise PipelineConfigError(f"Connection '{cfg.name}' is no longer a {role}")

        source_type = self._registry.source_type(source_cfg.connector)
        destination_type = self._registry.destination_type(dest_cfg.connector)
        validate_capabilities(pipeline, source_type, destination_type)
        validate_row_cap(pipeline, source_type)
        validate_key_acceptance(pipeline, source_type)
        validate_chosen_columns(pipeline.read_config, pipeline.read_strategy, pipeline.primary_key_columns)
        work.destination = make_destination(
            self._registry, dest_cfg.connector, pipeline.target_config, pipeline, work.run_id
        )
        read_options = checked_read_options(source_type, pipeline.read_config)
        work.read = self._build_read(pipeline, work.run_id, source_type)
        work.source = self._registry.get_source(
            source_cfg.connector,
            read_options=read_options,
            # Where the last run found what changed (a folder's place in the change feed), which
            # discover already needs.
            discovery_position=work.read.discovery if isinstance(work.read, IncrementalRead) else None,
        )
        work.connectors.extend([work.source, work.destination])
        work.staging_table = staging_table_name(pipeline.id)
        return source_cfg, dest_cfg

    def _connect(self, work: _Work, pipeline: Pipeline, source_cfg: Connection, dest_cfg: Connection) -> None:
        source, destination = work.source, work.destination
        target = pipeline.target_config or {}
        resolved_source = resolve_connection(
            source_cfg.config,
            source_cfg.cloud_credential_id,
            self._secret_resolver,
            self._session,
            connector=source,
            tenant_id=source_cfg.tenant_id,
        )
        resolved_dest = resolve_connection(
            dest_cfg.config,
            dest_cfg.cloud_credential_id,
            self._secret_resolver,
            self._session,
            connector=destination,
            tenant_id=dest_cfg.tenant_id,
        )
        resolved_source = apply_namespace(source, resolved_source, (pipeline.read_config or {}).get("namespace"))
        resolved_dest = apply_namespace(destination, resolved_dest, target.get("namespace"))
        _, work.target_table = effective_target(destination, resolved_dest, pipeline.target_config, pipeline.stream)
        validate_connector_config(source, resolved_source)
        validate_connector_config(destination, resolved_dest)
        source.connect(resolved_source)
        destination.connect(resolved_dest)
        self._require_namespace(destination, resolved_dest)

    def _prepare(self, work: _Work, pipeline: Pipeline) -> None:
        # The source's columns, the destination's table made ready for them, and what that changed,
        # committed with the run's RUNNING status.
        source, destination = work.source, work.destination
        schema = source.discover(pipeline.stream)
        # Only the chosen columns are staged, so the destination writes no other (#210): a
        # column left out keeps the values it has, and a row inserted from now on has none.
        work.keep = keep = chosen_columns(pipeline.read_config)
        copied = _copied(schema, keep)
        work.columns = dict(copied.columns)
        source.copied_columns = list(copied.columns) if keep is not None else None
        validate_source_stream(pipeline, source, schema)
        check_column_names(destination, copied.columns)
        # What the destination's types cut of these columns (#264), before its table is touched.
        # Read with no lock on the pipeline's row, which preparing the table must never wait under:
        # a run that stops takes it only as it ends (_finish), where the list is read again.
        found = data_loss.found(destination, copied.columns, pipeline.primary_key_columns)
        self._refuse_data_loss(work, found, self._unaccepted(pipeline, found, lock=False))
        work.prepared = prepared = destination.prepare_staging_table(
            work.staging_table,
            work.target_table,
            copied,
            pipeline.primary_key_columns,
            type_change=pipeline.type_change,
        )
        # A column left out is still the source's: not one it no longer has.
        # The destination's names: under Snowflake's upper snake case, unitPrice is UNIT_PRICE there.
        written_as = {destination.column_name(c) for c in schema.columns}
        gone = [c for c in prepared.not_in_source if c not in written_as]
        if prepared.refill:
            # A rebuilt column is NULL in the rows that existed before its type changed:
            # this run reads the source in full, as a restart from the beginning would,
            # and the merge fills it. Nothing has been read yet.
            work.read = _full_read(pipeline, work.read)
            source.discovery_position = None
        # Before anything here writes to the pipeline's row: a cleanup waits on the customer's
        # databases, and an edit, a pause or a cancel would wait on that row meanwhile.
        self._housekeep(
            "stale staging tables",
            lambda: destination.cleanup_stale_staging_tables(self._get_active_pipeline_ids()),
        )
        self._housekeep(
            "stale replication slots",
            lambda: source.drop_slots(unused_slots(self._session)),
        )
        # And what it found against the table as it is: a key column kept narrower. The run stops
        # on it below, once what preparing changed is recorded with its RUNNING status.
        found = data_loss.found(destination, copied.columns, pipeline.primary_key_columns, prepared.data_loss)
        losses = self._unaccepted(pipeline, found)
        known_missing = set(pipeline.columns_not_in_source or [])
        schema_changes = list(prepared.changes) + [
            {"column": c, "change": SchemaChangeKind.NO_LONGER_IN_SOURCE.value} for c in gone if c not in known_missing
        ]
        if set(gone) != known_missing:
            # Committed with the run's RUNNING status below, and rolled back with it if the
            # claim was lost.
            self._set_pipeline(pipeline, columns_not_in_source=gone or None)
        # Ferryman's own columns the table keeps and the pipeline no longer writes (#451), for its
        # page: committed the same way.
        if set(prepared.not_written) != set(pipeline.columns_not_written or []):
            self._set_pipeline(pipeline, columns_not_written=sorted(prepared.not_written) or None)

        started_at = datetime.now(timezone.utc)
        if schema_changes:
            schema_changes = self._record_schema_changes(pipeline, work.run_id, schema_changes, started_at)
        self._set_run(
            work.run_id,
            work.token,
            status=RunStatus.RUNNING,
            started_at=started_at,
            records_extracted=0,
            # Only when this preparation changed something: a run handed back and taken again
            # prepares a second time, finds nothing left to change, and keeps what it changed.
            **({"schema_changes": schema_changes} if schema_changes else {}),
        )
        self._refuse_data_loss(work, found, losses)

    def _record_schema_changes(
        self, pipeline: Pipeline, run_id: uuid.UUID, changes: list[dict], at: datetime
    ) -> list[dict]:
        # The table's history, which outlives the run (retention.purge_runs): one row a run, pending
        # until the run's RUNNING status commits it, and rolled back with it if the claim was lost.
        # A run that prepared before (handed back, reclaimed) adds to what it changed then, on
        # its own row and in the history alike.
        earlier = self._session.scalar(sa.select(PipelineRun.schema_changes).where(PipelineRun.id == run_id)) or []
        every = [*earlier, *changes]
        updated = self._session.execute(
            sa.update(SchemaChangeEvent)
            .where(SchemaChangeEvent.run_id == run_id)
            .values(changes=every)
            .execution_options(synchronize_session=False)
        )
        if rows_changed(updated) == 0:
            self._session.execute(
                sa.insert(SchemaChangeEvent).values(
                    id=uuid.uuid4(),
                    tenant_id=pipeline.tenant_id,
                    pipeline_id=pipeline.id,
                    run_id=run_id,
                    changed_at=at,
                    changes=every,
                )
            )
        return every

    def _unaccepted(self, pipeline: Pipeline, found: list[dict], lock: bool = True) -> list[dict]:
        # Which of these losses nobody accepted, kept on the pipeline for its page to ask for.
        # Read from the row, locked until the run's next commit, never from the run's copy: an
        # acknowledgement saved since the run began (which locks the row too) would otherwise be
        # written back as unacknowledged. Without the lock it only reads, and writes nothing.
        rows = sa.select(Pipeline.data_loss_acknowledged, Pipeline.data_loss_unacknowledged).where(
            Pipeline.id == pipeline.id
        )
        accepted, waiting = self._session.execute(rows.with_for_update() if lock else rows).one()
        losses = data_loss.unacknowledged(found, accepted)
        if lock and not data_loss.same(losses, waiting):
            self._set_pipeline(pipeline, data_loss_unacknowledged=losses or None)
        return losses

    def _refuse_data_loss(self, work: _Work, found: list[dict], losses: list[dict]) -> None:
        # A column the destination holds less of than the source has is written only once someone
        # accepted it (#264): the run stops before it stages a row, and its end keeps the losses
        # on the pipeline (_execute). The message names columns, never values.
        if not losses:
            return
        work.data_loss = found
        columns = ", ".join(dict.fromkeys(loss["column"] for loss in losses))
        in_key = " A key column among them can make two source rows one." if any(loss["key"] for loss in losses) else ""
        raise PipelineConfigError(
            f"The destination holds less than the source has in {columns}, and nobody has accepted that.{in_key} "
            "Accept the data loss on the pipeline's page, or stop copying the column, then run it again."
        )

    def _set_pipeline(self, pipeline: Pipeline, *where, **values) -> None:
        # A write to the pipeline's row from inside a run: pending until the run's next fenced
        # write commits it (_set_run), and rolled back with that write if the claim was lost.
        self._session.execute(
            sa.update(Pipeline)
            .where(Pipeline.id == pipeline.id, *where)
            .values(**values)
            .execution_options(synchronize_session=False)
        )

    def _extract(self, work: _Work, pipeline: Pipeline) -> None:
        # The source's rows into staging, never the final table, then the watermark the run will
        # save if it succeeds.
        source, read = work.source, work.read
        run_id, token = work.run_id, work.token
        cursor_column = work.cursor_column

        kept = set(work.keep) if work.keep is not None else None
        # A key nobody could prove unique (#580): the run stops on two rows with one key.
        seen = (
            SeenKeys(pipeline.stream, pipeline.primary_key_columns)
            if source.declares_keys and accepted_key(pipeline) is not None
            else None
        )
        began = time_module.monotonic()
        try:
            records_extracted, max_cursor = self._stage(work, pipeline, kept, seen)
        finally:
            if seen is not None:
                seen.close()
        # What was not spent writing to staging was spent getting rows from the source.
        read_seconds = max(0.0, time_module.monotonic() - began - work.stage_seconds)
        # A capped read that stopped at its cap, or a source that ended its read early by a
        # rule of its own, says where; the next run carries on there.
        capped = isinstance(read, IncrementalRead) and bool(read.row_limit)
        in_parts = capped or (read is not None and read.parts)
        work.resume = resume = source.resume_position() if in_parts else None
        work.records_extracted = records_extracted

        stats = source.source_stats()
        self._set_run(
            run_id,
            token,
            status=RunStatus.STAGED,
            staged_at=datetime.now(timezone.utc),
            read_seconds=read_seconds,
            stage_seconds=work.stage_seconds,
            records_extracted=records_extracted,
            source_stats=stats if isinstance(stats, dict) and stats else None,
            read_from=read.cursor_value if isinstance(read, IncrementalRead) else None,
        )
        if pipeline.read_strategy in CHANGE_READS or not isinstance(read, IncrementalRead):
            return
        watermark: dict[str, Any] = {
            "cursor_column": cursor_column,
            # The read's own watermark when it found no later one: None after a refill.
            "cursor_value": (_serialize_cursor(max_cursor) if max_cursor is not None else read.cursor_value),
        }
        if resume is not None:
            watermark["resume"] = {
                "cursor": _serialize_cursor(resume["cursor"]),
                "key": [_serialize_cursor(v) for v in resume["key"]],
            }
            watermark["key_columns"] = read.key_columns
        discovery = source.discovery_checkpoint()
        if discovery is not None:
            watermark["discovery"] = discovery
        # Checked before the merge: failing at the SUCCEEDED commit left the data
        # written but no watermark, so every retry reloaded the table and failed.
        try:
            json.dumps(watermark)
        except TypeError:
            raise PipelineConfigError(
                f"cursor column {cursor_column!r} holds {type(max_cursor).__name__} "
                f"values, which can't be stored as a watermark; use a date/time, "
                f"numeric, uuid or text column"
            )
        work.watermark = watermark

    def _stage(self, work: _Work, pipeline: Pipeline, kept: set[str] | None, seen: SeenKeys | None) -> tuple[int, Any]:
        # Every record the read gives, into staging: how many, and the highest cursor value.
        source, destination, read = work.source, work.destination, work.read
        run_id, token, heartbeat = work.run_id, work.token, work.heartbeat
        cursor_column = work.cursor_column
        if _by_batches(source, destination, read, seen, pipeline.stream, work.columns):
            rows = self._stage_batches(work, pipeline, kept)
            return rows, (source.highest_cursor() if cursor_column is not None else None)
        records_extracted = 0
        batch: list[Record] = []
        max_cursor = None
        for raw_record in source.extract(pipeline.stream, read):
            if kept is not None:
                raw_record = dataclasses.replace(
                    raw_record, data={k: v for k, v in raw_record.data.items() if k in kept}
                )
            # Per record, not per batch: both are flag reads, and a source that trickles
            # rows would otherwise keep a revoked or stopping run going until a batch fills.
            if heartbeat is not None and heartbeat.lost:
                raise ClaimLost(run_id)
            self._stop_if_shutting_down()
            if cursor_column is not None:
                value = raw_record.data.get(cursor_column)
                # An infinity would freeze the watermark past every later row, and a NaN would
                # leave it on whatever came first; a row with one is simply re-read each run.
                if value is not None and can_be_a_watermark(value) and (max_cursor is None or value > max_cursor):
                    max_cursor = value
            if seen is not None:
                seen.add(raw_record.data)
            batch.append(raw_record)
            records_extracted += 1

            if len(batch) >= self._batch_size:
                self._write_staging(work, batch)
                batch = []
                self._set_run(run_id, token, records_extracted=records_extracted)

        if batch:
            self._write_staging(work, batch)
        if seen is not None:
            seen.flush()
        return records_extracted, max_cursor

    def _write_staging(self, work: _Work, batch: list[Record]) -> None:
        began = time_module.monotonic()
        try:
            work.destination.write_staging(work.staging_table, iter(batch))
        finally:
            work.stage_seconds += time_module.monotonic() - began

    def _stage_batches(self, work: _Work, pipeline: Pipeline, kept: set[str] | None) -> int:
        # A read handed over as batches of the source's own text (_by_batches): how many rows.
        # The claim and a stop are looked at once a batch, which a source that reads this way
        # hands over as fast as its server writes rows. Rows the source has no text for come
        # among the batches as records, and are staged as records are: the changes a change
        # read's source reads after its snapshot too.
        rows = 0
        source, columns = work.source, list(work.columns)
        if isinstance(work.read, ChangeRead):
            batches = source.extract_snapshot(pipeline.stream, columns, work.read)
        else:
            batches = source.extract_batches(pipeline.stream, columns, work.read)
        for batch in batches:
            if work.heartbeat is not None and work.heartbeat.lost:
                raise ClaimLost(work.run_id)
            self._stop_if_shutting_down()
            if isinstance(batch, Batch):
                began = time_module.monotonic()
                try:
                    work.destination.write_batch(work.staging_table, batch)
                finally:
                    work.stage_seconds += time_module.monotonic() - began
                rows += batch.count
            else:
                if kept is not None:
                    batch = [dataclasses.replace(r, data={k: v for k, v in r.data.items() if k in kept}) for r in batch]
                self._write_staging(work, batch)
                rows += len(batch)
            self._set_run(work.run_id, work.token, records_extracted=rows)
        return rows

    def _merge(self, work: _Work, pipeline: Pipeline) -> WriteResult:
        # The last point a stop can hand the run back; a merge already under way is
        # left to finish within the container's stop grace period.
        self._stop_if_shutting_down()
        self._set_run(work.run_id, work.token, status=RunStatus.MERGING)

        if pipeline.read_strategy in CHANGE_READS:
            return work.destination.apply_changes(
                work.staging_table,
                work.target_table,
                pipeline.primary_key_columns,
                pipeline.delete_strategy,
                full_snapshot=work.source.extracted_full_snapshot(),
                refill=work.prepared.refill,
            )
        return work.destination.merge_to_final(
            staging_table=work.staging_table,
            stream=work.target_table,
            primary_key_columns=pipeline.primary_key_columns,
            write_mode=pipeline.write_mode,
            delete_strategy=pipeline.delete_strategy,
            refill=work.prepared.refill,
        )

    def _succeed(self, work: _Work, pipeline: Pipeline, result: WriteResult) -> dict:
        # The run's SUCCEEDED status and everything that commits with it: its counts, its
        # checkpoint, the pass it is part of and the restart it clears.
        run_id = work.run_id
        # A count a driver reports as negative is "unknown" (-1), which is None here: stored
        # as it came, it was subtracted from the totals the API sums.
        changed = {
            kind: count if count is None or count >= 0 else None
            for kind in ("inserted", "updated", "deleted")
            for count in (getattr(result, f"records_{kind}"),)
        }
        succeeded: dict[str, Any] = {
            "status": RunStatus.SUCCEEDED,
            "completed_at": datetime.now(timezone.utc),
            "records_written": result.records_written,
            "records_skipped": result.records_skipped,
            **{f"records_{kind}": changed[kind] for kind in changed},
        }
        if pipeline.read_strategy in CHANGE_READS:
            cp = work.source.checkpoint()
            if cp is not None:
                succeeded["checkpoint_data"] = cp
        elif work.watermark is not None:
            succeeded["checkpoint_data"] = work.watermark
        if "checkpoint_data" in succeeded:
            succeeded["checkpoint_data"] = self._keep_one_discovery(
                pipeline.id, run_id, work.run.queued_at, succeeded["checkpoint_data"]
            )
        backfill = _backfill(pipeline, work.run, work.read, work.resume, work.records_extracted)
        if backfill != pipeline.backfill:
            # Committed with SUCCEEDED, as the checkpoint holding the position is.
            self._set_pipeline(pipeline, backfill=backfill)
        if pipeline.restart_id is not None:
            # Committed with SUCCEEDED by _set_run, and rolled back with it if the claim was
            # lost; guarded on the id, so a restart set again during this run stays.
            self._set_pipeline(pipeline, Pipeline.restart_id == pipeline.restart_id, restart_from=None, restart_id=None)
        self._set_run(run_id, work.token, **succeeded)
        work.finished = True
        work.outcome = "succeeded"
        return changed

    def _after_success(self, work: _Work, changed: dict) -> None:
        # The run is recorded: nothing from here on may fail it.
        try:
            ROWS.labels("extracted").inc(work.records_extracted)
            for kind, count in changed.items():
                if count is not None:
                    ROWS.labels(kind).inc(count)
        except Exception:
            log.warning("Run %s: could not count its rows", work.run_id, exc_info=True)
        # Nothing reads staging once the apply has committed (a retry re-extracts into a
        # new one). Left until another pipeline's run in the schema dropped it, a pipeline
        # alone in its schema kept a second copy of its last load there for good.
        self._housekeep(
            "this run's staging table",
            lambda: work.destination.drop_staging_table(work.staging_table),
        )

    def _wind_up(self, work: _Work) -> None:
        # However the run ended: count it, stop the heartbeat, close both connectors, and let go
        # of the claim or of the run's place.
        run_id, token = work.run_id, work.token
        if work.outcome is not None:
            elapsed = time_module.monotonic() - work.started
            RUNS_FINISHED.labels(work.outcome).inc()
            RUN_SECONDS.labels(work.outcome).observe(elapsed)
            log.info("Run finished: %s after %.1fs", work.outcome, elapsed)
        if work.heartbeat is not None:
            work.heartbeat.stop()
        closed = True
        if work.source is not None:
            try:
                work.source.close()
            except Exception:
                closed = False
                log.warning("Run %s: could not close the source connection", run_id, exc_info=True)
        if work.destination is not None:
            try:
                work.destination.close()
            except Exception:
                closed = False
                log.warning("Run %s: could not close the destination connection", run_id, exc_info=True)
        try:
            self._session.rollback()
            # Only a recorded terminal status releases the claim. Without one the claim
            # is what lets the sweep find the run; with a lost claim it is someone else's.
            if work.finished:
                self._delete_claim(run_id, token)
        except Exception:
            log.warning(
                "Run %s: could not release the claim; it stays until the stale-claim sweep",
                run_id,
                exc_info=True,
            )
        # A run ended from outside this thread (canceled, or expired at its time limit) kept
        # its place under its connections' limits: only here, with both connectors closed, is
        # the database let go of. Not for a run this thread ended itself, which was never held
        # so (a hand-back that found the claim revoked was, and matching the claim's token
        # makes it nothing for one that wasn't); and not after a close that failed, which may
        # have left a session open.
        if not work.finished and closed:
            self._give_up_place(run_id, token)

    def _give_up_place(self, run_id: uuid.UUID, token: uuid.UUID | None) -> None:
        if token is None:
            return
        try:
            self._let_go(run_id, token)
        except Exception:
            log.warning(
                "Run %s: could not give up its place under its connections' limits; it runs out by itself",
                run_id,
                exc_info=True,
            )
            self._session.rollback()

    def _let_go(self, run_id: uuid.UUID, token: uuid.UUID) -> None:
        # Matched on the claim that was ended, kept beside the hold: the row's own token is
        # cleared, and a later claim's hold on this row is that claim's to give up.
        let_go(self._session, run_id, token)
        self._session.commit()

    def _stop_if_shutting_down(self) -> None:
        if self._shutdown is not None and self._shutdown.is_set():
            raise _ShuttingDown()

    def _hand_back(self, run_id: uuid.UUID, token: uuid.UUID | None) -> None:
        # A stop requested before the merge re-queues the run at once, without spending an
        # attempt (nothing failed). The staged rows are discarded: the next run's
        # prepare_staging_table recreates staging. If this write fails, the claim stays for
        # the stale-claim sweep, as for any worker that dies.
        self._session.rollback()
        try:
            requeued = self._session.execute(
                sa.update(PipelineRun)
                .where(PipelineRun.id == run_id, PipelineRun.claim_token == token)
                .values(status=RunStatus.QUEUED, worker_id=None, claim_token=None)
                .execution_options(synchronize_session=False)
            )
            if rows_changed(requeued) == 1:
                self._session.execute(sa.delete(RunClaim).where(RunClaim.run_id == run_id))
            self._session.commit()
            log.info("Run %s: worker stopping; returned the run to the queue", run_id)
        except SQLAlchemyError:
            log.warning("Run %s: could not return the run to the queue", run_id, exc_info=True)
            self._session.rollback()

    def _housekeep(self, what: str, cleanup) -> None:
        # Cleanup of leftovers, this run's or other pipelines'; its failure (a table another
        # role owns, a lock timeout) is not this run's failure. A savepoint, so a read of the
        # control plane that fails in it leaves the session usable.
        try:
            with self._session.begin_nested():
                cleanup()
        except Exception:
            log.warning("Could not clean up %s", what, exc_info=True)

    @staticmethod
    def _require_namespace(destination, resolved: dict) -> None:
        # A namespace is created in the wizard, never by a run: one that is missing is a
        # setup problem to fix once, so it is terminal, not a failure to retry.
        key = getattr(destination, "namespace_key", None)
        if key is None or not destination.namespace_creatable:
            return
        namespace = resolved.get(key) or destination.default_namespace
        if namespace not in destination.list_namespaces():
            raise PipelineConfigError(
                f"{destination.namespace_label} '{namespace}' does not exist on the destination "
                "(or the login cannot see it). Create it in the pipeline's destination step."
            )

    def _set_run(self, run_id: uuid.UUID, token: uuid.UUID | None, **values) -> None:
        # Fenced on the token, and on an active status as every other writer of a terminal
        # status is: a run that ended, by this executor included, is never rewritten.
        result = self._session.execute(
            sa.update(PipelineRun)
            .where(
                PipelineRun.id == run_id,
                PipelineRun.claim_token == token,
                PipelineRun.status.in_(list(ACTIVE_RUN_STATUSES)),
            )
            .values(**values)
            .execution_options(synchronize_session=False)
        )
        if rows_changed(result) != 1:
            self._session.rollback()
            raise ClaimLost(run_id)
        if values.get("status") in TERMINAL_RUN_STATUSES:
            record_run_finished(self._session, run_id)
        self._session.commit()

    def _finish(
        self,
        run_id: uuid.UUID,
        token: uuid.UUID | None,
        status: RunStatus,
        message: str,
        before: Callable[[], object] | None = None,
        **more,
    ) -> bool:
        # `before`: a write to commit with the terminal status, made again on each attempt.
        for attempt in range(1, _FINISH_ATTEMPTS + 1):
            self._session.rollback()
            try:
                if before is not None:
                    before()
                self._set_run(
                    run_id,
                    token,
                    status=status,
                    error_message=storable(message),
                    completed_at=datetime.now(timezone.utc),
                    **more,
                )
                return True
            except ClaimLost:
                return False
            except SQLAlchemyError:
                log.warning("Run %s: recording %s failed (attempt %d)", run_id, status.value, attempt)
                if attempt < _FINISH_ATTEMPTS:
                    time_module.sleep(_FINISH_RETRY_DELAY)
        log.error(
            "Run %s: could not record %s; leaving its claim for the stale-claim sweep",
            run_id,
            status.value,
        )
        return False

    def _build_read(self, pipeline: Pipeline, run_id: uuid.UUID, source) -> Read | None:
        # How this run reads its source: a change read from the last position, an INCREMENTAL read
        # from the last watermark, or None, a full read. source: the connector's class.
        # A restart set from the UI takes the place of the stored checkpoint until a run succeeds.
        restart = pipeline.restart_from
        rewind = restart is not None and restart.get("from") == "run"
        if pipeline.read_strategy in CHANGE_READS:
            if rewind:
                raise PipelineConfigError(
                    "This pipeline is set to restart from a past run, which only an INCREMENTAL "
                    "read can do. Cancel the restart, or restart it from the beginning."
                )
            # No position: the source re-snapshots, then reads changes, as on a first run. The
            # whole checkpoint goes too, for a source whose position isn't an LSN (a Delta table's
            # version, SQL Server's change tracking version).
            prior = None if restart is not None else self._load_checkpoint(pipeline, run_id)
            return ChangeRead(
                slot=f"dr_slot_{pipeline.id.hex}",
                lsn=prior.get("lsn") if prior else None,
                table=pipeline.stream,
                checkpoint=prior,
                key_columns=list(pipeline.primary_key_columns),
                # The source may end the read early by a rule of its own (BaseSource.reads_in_parts).
                parts=bool(source.reads_in_parts),
            )

        if pipeline.read_strategy != ReadStrategy.INCREMENTAL:
            return None

        cursor_column = (pipeline.read_config or {}).get("cursor_column")
        if not cursor_column:
            raise PipelineConfigError("read_config.cursor_column is required for INCREMENTAL pipelines")

        checkpoint = self._load_checkpoint(pipeline, run_id) if restart is None else None
        if restart is None:
            # A watermark only means something for the column it was measured on. If the
            # cursor column changed, start fresh: re-reading dedups on the PK, but carrying
            # the old column's high-water mark would skip rows permanently.
            if checkpoint is not None and checkpoint.get("cursor_column") == cursor_column:
                prior_value = checkpoint.get("cursor_value")
            else:
                prior_value = None
        elif not rewind:
            prior_value = None
        elif restart.get("cursor_column") != cursor_column:
            raise PipelineConfigError(
                f"This pipeline is set to restart from a past run's {restart.get('cursor_column')!r} "
                f"watermark, but it now reads cursor column {cursor_column!r}. Cancel the restart "
                "or set it again."
            )
        else:
            prior_value = restart.get("cursor_value")
        # The source may end the read early by a rule of its own (BaseSource.reads_in_parts).
        parts = bool(source.reads_in_parts)
        key_columns = None
        resume = None
        if pipeline.max_rows_per_run or parts:
            key_columns = list(pipeline.primary_key_columns)
            # Carries on only where the last run stopped on this cursor and key: a position on
            # another is no position at all. A restart starts a new pass.
            if (
                checkpoint
                and checkpoint.get("resume") is not None
                and checkpoint.get("cursor_column") == cursor_column
                and checkpoint.get("key_columns") == key_columns
            ):
                resume = checkpoint["resume"]
        # A capped pass that stopped inside a tie left rows at its watermark unread. A read that
        # doesn't carry on from its position (the cap gone, a new key, a restart from that part)
        # reads at the watermark again, whatever the write mode: APPEND's DO NOTHING absorbs the
        # rows read twice.
        if rewind:
            partial = bool(cast(dict, restart).get("partial_watermark"))
        else:
            partial = bool(
                checkpoint and checkpoint.get("resume") is not None and checkpoint.get("cursor_column") == cursor_column
            )
        partial_watermark = partial and resume is None
        # Kept only with the watermark it was measured with; a restart starts without one, and the
        # source finds its files as on a first run (a folder is listed).
        discovery = None
        if checkpoint and checkpoint.get("discovery") is not None and checkpoint.get("cursor_column") == cursor_column:
            discovery = checkpoint["discovery"]
        return IncrementalRead(
            cursor_column=cursor_column,
            cursor_value=prior_value,
            inclusive=pipeline.write_mode != WriteMode.APPEND or partial_watermark,
            row_limit=pipeline.max_rows_per_run or None,
            key_columns=key_columns,
            resume=resume,
            partial_watermark=partial_watermark,
            parts=parts,
            # Whether a row read again replaces the one written: a source that ends a read inside
            # something it reads again whole (a folder's file) may only then.
            rewrites=parts and pipeline.write_mode != WriteMode.APPEND,
            discovery=discovery,
        )

    def _keep_one_discovery(
        self, pipeline_id: uuid.UUID, run_id: uuid.UUID, queued_at: datetime, checkpoint: dict
    ) -> dict:
        # Only the latest checkpoint's discovery is ever read (_load_checkpoint, the edit form's
        # saved columns): every other copy is dead. A Blob Storage folder's is every file read in the
        # last _LOOKBACK, and kept on every run it grew the runs table by the folder's file rate
        # (#205). So this run's checkpoint, once the latest, takes it from the one before it, any move
        # aside; and one that isn't the latest keeps none. Latest in the readers' (queued_at, id)
        # order, not the order runs finish. Committed with SUCCEEDED by _set_run, so a lost claim
        # leaves every copy as it was.
        mine = (PipelineRun.pipeline_id == pipeline_id, PipelineRun.checkpoint_data.is_not(None))
        later = sa.or_(
            PipelineRun.queued_at > queued_at,
            sa.and_(PipelineRun.queued_at == queued_at, PipelineRun.id > run_id),
        )
        if self._session.scalar(sa.select(sa.exists().where(*mine, later))):
            return {k: v for k, v in checkpoint.items() if k != "discovery"}
        prior = self._session.execute(
            latest(PipelineRun, *mine, PipelineRun.id != run_id, columns=(PipelineRun.id, PipelineRun.checkpoint_data))
        ).first()
        if prior is not None and "discovery" in prior.checkpoint_data:
            self._session.execute(
                sa.update(PipelineRun)
                .where(PipelineRun.id == prior.id)
                .values(checkpoint_data={k: v for k, v in prior.checkpoint_data.items() if k != "discovery"})
                .execution_options(synchronize_session=False)
            )
        return checkpoint

    def _load_checkpoint(self, pipeline: Pipeline, run_id: uuid.UUID) -> dict | None:
        return self._session.scalar(latest_checkpoint(pipeline.id, pipeline.moved_at, PipelineRun.id != run_id))

    def _delete_claim(self, run_id: uuid.UUID, token: uuid.UUID | None) -> None:
        self._session.execute(
            sa.delete(RunClaim)
            .where(RunClaim.run_id == run_id, owns_run(run_id, token))
            .execution_options(synchronize_session=False)
        )
        self._session.commit()

    def _get_active_pipeline_ids(self) -> list[str]:
        rows = self._session.scalars(
            sa.select(PipelineRun.pipeline_id).where(PipelineRun.status.in_(list(ACTIVE_RUN_STATUSES))).distinct()
        ).all()
        return [str(pid) for pid in rows]
