import dataclasses
import json
import logging
import time as time_module
import traceback
import uuid
from datetime import date, datetime, time, timezone
from decimal import Decimal
from typing import Any, cast

import sqlalchemy as sa
from prometheus_client import Counter, Histogram
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from ferryman import data_loss
from ferryman.alerts import record_run_finished
from ferryman.checkpoints import since_move
from ferryman.connectors.base import ServerText
from ferryman.connectors.registry import ConnectorRegistry
from ferryman.connectors.validation import (
    apply_curated_columns,
    apply_namespace,
    apply_read_options,
    apply_target_options,
    check_column_names,
    chosen_columns,
    effective_target,
    validate_capabilities,
    validate_chosen_columns,
    validate_connector_config,
    validate_row_cap,
    validate_source_stream,
)
from ferryman.db.models.connection import Connection
from ferryman.db.models.pipeline import Pipeline
from ferryman.db.models.pipeline_run import PipelineRun
from ferryman.db.models.run_claim import RunClaim
from ferryman.db.session import rows_changed
from ferryman.enums import (
    ACTIVE_RUN_STATUSES,
    CHANGE_READS,
    TERMINAL_RUN_STATUSES,
    CancelCause,
    PipelineStatus,
    ReadStrategy,
    RunStatus,
    WriteMode,
)
from ferryman.errors import PipelineConfigError
from ferryman.logs import bind_log_context, log_context
from ferryman.ops import Progress
from ferryman.records import Record
from ferryman.run_limits import let_go
from ferryman.secrets import EnvSecretResolver, SecretResolver, resolve_connection
from ferryman.slots import unused_slots
from ferryman.worker.heartbeat import ClaimHeartbeat, owns_run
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


class _ClaimLost(Exception):
    pass


def _duration(seconds: float) -> str:
    hours, rest = divmod(int(seconds), 3600)
    minutes, secs = divmod(rest, 60)
    parts = [f"{hours}h" if hours else "", f"{minutes}m" if minutes else "", f"{secs}s" if secs else ""]
    return " ".join(p for p in parts if p) or "0s"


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
    def __init__(self, message: str, cause: CancelCause | None = None) -> None:
        super().__init__(message)
        self.cause = cause


def _serialize_cursor(value: object) -> object:
    # Stored as JSON and bound back as a text parameter; the source compares it against the
    # column's own type, so these strings round-trip.
    if isinstance(value, (date, time)):
        return value.isoformat()
    if isinstance(value, (Decimal, uuid.UUID)):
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


def _full_read(pipeline: Pipeline, state: dict | None) -> dict | None:
    # The read state of a restart from the beginning: no watermark, no change position (a new
    # snapshot). A full load reads in full already. Uncapped: the refill it serves is cleared by
    # the merge, which must have every row.
    if pipeline.read_strategy in CHANGE_READS:
        return {**cast(dict, state), "lsn": None, "checkpoint": None}
    if pipeline.read_strategy == ReadStrategy.INCREMENTAL:
        kept = {k: v for k, v in cast(dict, state).items() if k not in _CAPPED and k != "discovery"}
        return kept | {"cursor_value": None}
    return state


def _backfill(pipeline: Pipeline, run, state: dict | None, resume, rows: int) -> dict | None:
    # The pass a capped run is part of, as the pipeline shows it: rows read so far and when it
    # began. A run that carried on adds to it; one that didn't (a first run, a restart, a new
    # cursor or key) starts it; one that read to the end ends it.
    if resume is None:
        return None
    prior = pipeline.backfill if state and "resume" in state else None
    if prior:
        return {"rows": prior.get("rows", 0) + rows, "since": prior.get("since")}
    started = run.queued_at or datetime.now(timezone.utc)
    return {"rows": rows, "since": started.isoformat()}


# The read state of a capped run (Pipeline.max_rows_per_run): the cap, the key the read is
# ordered by after the cursor, and where the last run stopped.
_CAPPED = ("row_limit", "key_columns", "resume", "partial_watermark", "parts", "rewrites")


class RunExecutor:
    def __init__(
        self,
        session: Session,
        registry: ConnectorRegistry,
        worker_id: str,
        batch_size: int = 1000,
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
        source = None
        destination = None
        finished = False
        outcome = None
        started = time_module.monotonic()
        heartbeat = None
        # The connectors a timed-out run's calls are canceled on, once they exist.
        connectors: list = []
        limit = (pipeline.run_timeout_seconds if pipeline is not None else None) or self._run_timeout
        if self._heartbeat_interval:
            # The worker's loop is blocked in this call for the whole run, so the heartbeat
            # thread is what tells the liveness probe the worker is still going, and what
            # enforces the time limit.
            heartbeat = ClaimHeartbeat(
                cast(sa.Engine, self._session.get_bind()),
                run_id,
                token,
                self._heartbeat_interval,
                on_beat=self._progress.beat if self._progress else None,
                deadline=started + limit if limit else None,
                timeout_message=(
                    f"The run exceeded its time limit of {_duration(limit)} and was stopped." if limit else ""
                ),
                on_timeout=lambda: _cancel_calls(connectors),
                on_lost=lambda: _cancel_calls(connectors),
                release_hold_seconds=self._release_hold,
            )
            heartbeat.start()

        try:
            if pipeline is None:
                raise PipelineConfigError(f"Pipeline {run.pipeline_id} not found for run {run_id}")
            # DISABLED is a hard stop (a delete relies on it to keep new work out), but a run
            # queued before the disable is still claimed. Paused stops the schedule: a run the
            # scheduler queued is canceled, as the pause cancels those already queued (#127), and
            # this one was queued by a scheduler that read the pipeline before the pause
            # committed. A manual run still runs while paused.
            if pipeline.status == PipelineStatus.DISABLED:
                raise _PipelineDisabled("The pipeline was disabled before this run started.")
            if pipeline.status == PipelineStatus.PAUSED and (
                run.scheduled_for is not None or run.job_run_id is not None
            ):
                raise _PipelineDisabled("The pipeline was paused before this run started.", CancelCause.PAUSE)
            source_cfg = self._session.get(Connection, pipeline.source_config_id)
            dest_cfg = self._session.get(Connection, pipeline.destination_config_id)
            if source_cfg is None or dest_cfg is None:
                raise PipelineConfigError(f"Source or destination config missing for pipeline {pipeline.id}")
            for cfg, role in ((source_cfg, "source"), (dest_cfg, "destination")):
                if role not in cfg.roles:
                    raise PipelineConfigError(f"Connection '{cfg.name}' is no longer a {role}")

            source = self._registry.get_source(source_cfg.connector)
            destination = self._registry.get_destination(dest_cfg.connector)
            connectors.extend([source, destination])
            validate_capabilities(pipeline, source, destination)
            validate_row_cap(pipeline, source)
            validate_chosen_columns(pipeline.read_config, pipeline.read_strategy, pipeline.primary_key_columns)
            apply_target_options(destination, pipeline.target_config)
            apply_curated_columns(destination, pipeline, run_id)
            apply_read_options(source, pipeline.read_config)
            target = pipeline.target_config or {}
            # Resolve all config-level state before touching external systems, so a
            # misconfiguration fails fast without opening connections or creating tables.
            state, cursor_column, prior_cursor_value = self._build_extract_state(pipeline, run_id, source)
            staging_table = staging_table_name(pipeline.id)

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
            _, target_table = effective_target(destination, resolved_dest, pipeline.target_config, pipeline.stream)
            validate_connector_config(source, resolved_source)
            validate_connector_config(destination, resolved_dest)
            source.connect(resolved_source)
            destination.connect(resolved_dest)
            self._require_namespace(destination, resolved_dest)

            # Where the last run found what changed (a folder's place in the change feed), which
            # discover already needs.
            source.discovery_position = (state or {}).get("discovery")
            schema = source.discover(pipeline.stream)
            validate_source_stream(pipeline, source, schema)
            # Only the chosen columns are staged, so the destination writes no other (#210): a
            # column left out keeps the values it has, and a row inserted from now on has none.
            keep = chosen_columns(pipeline.read_config)
            copied = _copied(schema, keep)
            source.copied_columns = list(copied.columns) if keep is not None else None
            check_column_names(destination, copied.columns)
            prepared = destination.prepare_staging_table(
                staging_table,
                target_table,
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
                state, prior_cursor_value = _full_read(pipeline, state), None
                source.discovery_position = None
            # What the destination holds less of (#264) that nobody accepted: kept on the pipeline,
            # whose page asks for it to be acknowledged. The run writes as it always has. Read from
            # the row, locked until the RUNNING commit below, never from the run's copy: an
            # acknowledgement saved since the run began (which locks the row too) would otherwise
            # be written back as unacknowledged.
            accepted, waiting = self._session.execute(
                sa.select(Pipeline.data_loss_acknowledged, Pipeline.data_loss_unacknowledged)
                .where(Pipeline.id == pipeline.id)
                .with_for_update()
            ).one()
            losses = data_loss.unacknowledged(
                data_loss.found(destination, copied.columns, pipeline.primary_key_columns, prepared.data_loss),
                accepted,
            )
            if not data_loss.same(losses, waiting):
                self._session.execute(
                    sa.update(Pipeline)
                    .where(Pipeline.id == pipeline.id)
                    .values(data_loss_unacknowledged=losses or None)
                    .execution_options(synchronize_session=False)
                )
            known_missing = set(pipeline.columns_not_in_source or [])
            schema_changes = list(prepared.changes) + [
                {"column": c, "change": "no_longer_in_source"} for c in gone if c not in known_missing
            ]
            if set(gone) != known_missing:
                # Committed with the run's RUNNING status below, and rolled back with it if the
                # claim was lost.
                self._session.execute(
                    sa.update(Pipeline)
                    .where(Pipeline.id == pipeline.id)
                    .values(columns_not_in_source=gone or None)
                    .execution_options(synchronize_session=False)
                )
            # Ferryman's own columns the table keeps and the pipeline no longer writes (#451), for its
            # page: committed the same way.
            if set(prepared.not_written) != set(pipeline.columns_not_written or []):
                self._session.execute(
                    sa.update(Pipeline)
                    .where(Pipeline.id == pipeline.id)
                    .values(columns_not_written=sorted(prepared.not_written) or None)
                    .execution_options(synchronize_session=False)
                )
            self._housekeep(
                "stale staging tables",
                lambda: destination.cleanup_stale_staging_tables(self._get_active_pipeline_ids()),
            )
            self._housekeep(
                "stale replication slots",
                lambda: source.drop_slots(unused_slots(self._session)),
            )

            self._set_run(
                run_id,
                token,
                status=RunStatus.RUNNING,
                started_at=datetime.now(timezone.utc),
                records_extracted=0,
                schema_changes=schema_changes or None,
            )

            records_extracted = 0
            batch: list[Record] = []
            pk_cols = pipeline.primary_key_columns
            max_cursor = None

            kept = set(keep) if keep is not None else None
            for raw_record in source.extract(pipeline.stream, state):
                if kept is not None:
                    raw_record = dataclasses.replace(
                        raw_record, data={k: v for k, v in raw_record.data.items() if k in kept}
                    )
                # Per record, not per batch: both are flag reads, and a source that trickles
                # rows would otherwise keep a revoked or stopping run going until a batch fills.
                if heartbeat is not None and heartbeat.lost:
                    raise _ClaimLost(run_id)
                self._stop_if_shutting_down()
                if cursor_column is not None:
                    value = raw_record.data.get(cursor_column)
                    # ServerText (e.g. an infinite timestamp) would freeze the watermark past
                    # every later row; it compares past any finite one, so the row is simply
                    # re-read each run.
                    if (
                        value is not None
                        and not isinstance(value, ServerText)
                        and (max_cursor is None or value > max_cursor)
                    ):
                        max_cursor = value
                batch.append(raw_record)
                records_extracted += 1

                if len(batch) >= self._batch_size:
                    destination.write_staging(staging_table, iter(batch))
                    batch = []
                    self._set_run(run_id, token, records_extracted=records_extracted)

            if batch:
                destination.write_staging(staging_table, iter(batch))
            # A capped read that stopped at its cap, or a source that ended its read early by a
            # rule of its own, says where; the next run carries on there.
            resume = source.resume_position() if state and (state.get("row_limit") or state.get("parts")) else None

            stats = source.source_stats()
            self._set_run(
                run_id,
                token,
                status=RunStatus.STAGED,
                staged_at=datetime.now(timezone.utc),
                records_extracted=records_extracted,
                source_stats=stats if isinstance(stats, dict) and stats else None,
            )
            watermark = None
            if pipeline.read_strategy not in CHANGE_READS and cursor_column is not None:
                watermark = {
                    "cursor_column": cursor_column,
                    "cursor_value": (_serialize_cursor(max_cursor) if max_cursor is not None else prior_cursor_value),
                }
                if resume is not None:
                    watermark["resume"] = {
                        "cursor": _serialize_cursor(resume["cursor"]),
                        "key": [_serialize_cursor(v) for v in resume["key"]],
                    }
                    watermark["key_columns"] = state["key_columns"]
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

            # The last point a stop can hand the run back; a merge already under way is
            # left to finish within the container's stop grace period.
            self._stop_if_shutting_down()
            self._set_run(run_id, token, status=RunStatus.MERGING)

            if pipeline.read_strategy in CHANGE_READS:
                result = destination.apply_changes(
                    staging_table,
                    target_table,
                    pk_cols,
                    pipeline.delete_strategy,
                    full_snapshot=source.extracted_full_snapshot(),
                    refill=prepared.refill,
                )
            else:
                result = destination.merge_to_final(
                    staging_table=staging_table,
                    stream=target_table,
                    primary_key_columns=pk_cols,
                    write_mode=pipeline.write_mode,
                    delete_strategy=pipeline.delete_strategy,
                    refill=prepared.refill,
                )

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
                cp = source.checkpoint()
                if cp is not None:
                    succeeded["checkpoint_data"] = cp
            elif watermark is not None:
                succeeded["checkpoint_data"] = watermark
            if "checkpoint_data" in succeeded:
                succeeded["checkpoint_data"] = self._keep_one_discovery(
                    pipeline.id, run_id, run.queued_at, succeeded["checkpoint_data"]
                )
            backfill = _backfill(pipeline, run, state, resume, records_extracted)
            if backfill != pipeline.backfill:
                # Committed with SUCCEEDED, as the checkpoint holding the position is.
                self._session.execute(
                    sa.update(Pipeline)
                    .where(Pipeline.id == pipeline.id)
                    .values(backfill=backfill)
                    .execution_options(synchronize_session=False)
                )
            if pipeline.restart_id is not None:
                # Committed with SUCCEEDED by _set_run, and rolled back with it if the claim was
                # lost; guarded on the id, so a restart set again during this run stays.
                self._session.execute(
                    sa.update(Pipeline)
                    .where(Pipeline.id == pipeline.id, Pipeline.restart_id == pipeline.restart_id)
                    .values(restart_from=None, restart_id=None)
                    .execution_options(synchronize_session=False)
                )
            self._set_run(run_id, token, **succeeded)
            finished = True
            outcome = "succeeded"
            # The run is recorded: nothing from here on may fail it.
            try:
                ROWS.labels("extracted").inc(records_extracted)
                for kind, count in changed.items():
                    if count is not None:
                        ROWS.labels(kind).inc(count)
            except Exception:
                log.warning("Run %s: could not count its rows", run_id, exc_info=True)
            # Nothing reads staging once the apply has committed (a retry re-extracts into a
            # new one). Left until another pipeline's run in the schema dropped it, a pipeline
            # alone in its schema kept a second copy of its last load there for good.
            self._housekeep(
                "this run's staging table",
                lambda: destination.drop_staging_table(staging_table),
            )

        except _ClaimLost:
            outcome = "timed_out" if heartbeat is not None and heartbeat.timed_out else "claim_lost"
            self._session.rollback()

        except _ShuttingDown:
            outcome = "handed_back"
            self._hand_back(run_id, token)

        except _PipelineDisabled as exc:
            outcome = "canceled"
            finished = self._finish(run_id, token, RunStatus.CANCELED, str(exc), cancel_cause=exc.cause)

        except PipelineConfigError as exc:
            outcome = "config_error"
            log.warning("Run stopped on a configuration error: %s", exc)
            finished = self._finish(run_id, token, RunStatus.CONFIG_ERROR, traceback.format_exc())

        except (KeyboardInterrupt, SystemExit):
            raise

        # Not only Exception: a Rust panic inside a connector's library (delta-rs) arrives as a
        # BaseException, and one that went by left the run active and ended the worker.
        except BaseException:
            if heartbeat is not None and heartbeat.timed_out:
                # The canceled call raising: the run is already recorded FAILED, and this
                # finish only finds its claim revoked.
                outcome = "timed_out"
                self._session.rollback()
            elif heartbeat is not None and heartbeat.lost:
                # The same, for a run canceled or reclaimed while a call was blocked: whoever
                # took the claim recorded what became of the run.
                outcome = "claim_lost"
                self._session.rollback()
            else:
                outcome = "failed"
                log.exception("Run failed")
                finished = self._finish(run_id, token, RunStatus.FAILED, traceback.format_exc())

        finally:
            if outcome is not None:
                elapsed = time_module.monotonic() - started
                RUNS_FINISHED.labels(outcome).inc()
                RUN_SECONDS.labels(outcome).observe(elapsed)
                log.info("Run finished: %s after %.1fs", outcome, elapsed)
            if heartbeat is not None:
                heartbeat.stop()
            closed = True
            if source is not None:
                try:
                    source.close()
                except Exception:
                    closed = False
                    log.warning("Run %s: could not close the source connection", run_id, exc_info=True)
            if destination is not None:
                try:
                    destination.close()
                except Exception:
                    closed = False
                    log.warning("Run %s: could not close the destination connection", run_id, exc_info=True)
            try:
                self._session.rollback()
                # Only a recorded terminal status releases the claim. Without one the claim
                # is what lets the sweep find the run; with a lost claim it is someone else's.
                if finished:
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
            if not finished and closed:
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
        # role owns, a lock timeout) is not this run's failure. A savepoint, so the run's pending
        # writes (columns_not_in_source) survive it.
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
            raise _ClaimLost(run_id)
        if values.get("status") in TERMINAL_RUN_STATUSES:
            record_run_finished(self._session, run_id)
        self._session.commit()

    def _finish(self, run_id: uuid.UUID, token: uuid.UUID | None, status: RunStatus, message: str, **more) -> bool:
        for attempt in range(1, _FINISH_ATTEMPTS + 1):
            self._session.rollback()
            try:
                self._set_run(
                    run_id,
                    token,
                    status=status,
                    error_message=message,
                    completed_at=datetime.now(timezone.utc),
                    **more,
                )
                return True
            except _ClaimLost:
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

    def _build_extract_state(self, pipeline: Pipeline, run_id: uuid.UUID, source):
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
            state = {
                "slot": f"dr_slot_{pipeline.id.hex}",
                "lsn": prior.get("lsn") if prior else None,
                "table": pipeline.stream,
                "checkpoint": prior,
                "key_columns": list(pipeline.primary_key_columns),
            }
            return state, None, None

        if pipeline.read_strategy != ReadStrategy.INCREMENTAL:
            return None, None, None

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
        state = {
            "cursor_column": cursor_column,
            "cursor_value": prior_value,
            "inclusive": pipeline.write_mode != WriteMode.APPEND,
        }
        parts = bool(source.reads_in_parts)
        if pipeline.max_rows_per_run:
            state["row_limit"] = pipeline.max_rows_per_run
        if parts:
            # The source may end the read early by a rule of its own (BaseSource.reads_in_parts).
            state["parts"] = True
            # Whether a row read again replaces the one written: a source that ends a read inside
            # something it reads again whole (a folder's file) may only then.
            state["rewrites"] = pipeline.write_mode != WriteMode.APPEND
        if pipeline.max_rows_per_run or parts:
            state["key_columns"] = list(pipeline.primary_key_columns)
            # Carries on only where the last run stopped on this cursor and key: a position on
            # another is no position at all. A restart starts a new pass.
            if (
                checkpoint
                and checkpoint.get("resume") is not None
                and checkpoint.get("cursor_column") == cursor_column
                and checkpoint.get("key_columns") == state["key_columns"]
            ):
                state["resume"] = checkpoint["resume"]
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
        if partial and "resume" not in state:
            state["inclusive"] = True
            state["partial_watermark"] = True
        # Kept only with the watermark it was measured with; a restart starts without one, and the
        # source finds its files as on a first run (a folder is listed).
        if checkpoint and checkpoint.get("discovery") is not None and checkpoint.get("cursor_column") == cursor_column:
            state["discovery"] = checkpoint["discovery"]
        return state, cursor_column, prior_value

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
            sa.select(PipelineRun.id, PipelineRun.checkpoint_data)
            .where(*mine, PipelineRun.id != run_id)
            .order_by(PipelineRun.queued_at.desc(), PipelineRun.id.desc())
            .limit(1)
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
        return self._session.scalar(
            sa.select(PipelineRun.checkpoint_data)
            .where(
                PipelineRun.pipeline_id == pipeline.id,
                PipelineRun.id != run_id,
                PipelineRun.checkpoint_data.is_not(None),
                since_move(pipeline.moved_at),
            )
            .order_by(PipelineRun.queued_at.desc(), PipelineRun.id.desc())
            .limit(1)
        )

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
