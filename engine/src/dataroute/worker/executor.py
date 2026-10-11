import traceback
import uuid
from datetime import datetime, timezone

import sqlalchemy as sa
from sqlalchemy.orm import Session

from dataroute.connectors.registry import ConnectorRegistry
from dataroute.connectors.validation import (
    validate_capabilities,
    validate_connector_config,
    validate_source_primary_key,
)
from dataroute.errors import PipelineConfigError
from dataroute.db.models.pipeline import Pipeline
from dataroute.db.models.pipeline_run import PipelineRun
from dataroute.db.models.run_claim import RunClaim
from dataroute.db.models.source_config import SourceConfig
from dataroute.db.models.destination_config import DestinationConfig
from dataroute.enums import ACTIVE_RUN_STATUSES, ReadStrategy, RunStatus, WriteMode
from dataroute.records import Record
from dataroute.secrets import EnvSecretResolver, SecretResolver, resolve_config


def staging_table_name(pipeline_id: uuid.UUID | str) -> str:
    return f"_dr_staging_{str(pipeline_id).replace('-', '')}"


def _serialize_cursor(value: object) -> object:
    if isinstance(value, datetime):
        return value.isoformat()
    return value


class RunExecutor:
    def __init__(
        self,
        session: Session,
        registry: ConnectorRegistry,
        worker_id: str,
        batch_size: int = 1000,
        secret_resolver: SecretResolver | None = None,
    ) -> None:
        self._session = session
        self._registry = registry
        self._worker_id = worker_id
        self._batch_size = batch_size
        self._secret_resolver = secret_resolver or EnvSecretResolver()

    def execute(self, run_id: uuid.UUID) -> None:
        run = self._session.get(PipelineRun, run_id)
        if run is None:
            self._delete_claim(run_id)
            return

        pipeline = self._session.get(Pipeline, run.pipeline_id)
        source = None
        destination = None

        try:
            if pipeline is None:
                raise PipelineConfigError(f"Pipeline {run.pipeline_id} not found for run {run_id}")
            source_cfg = self._session.get(SourceConfig, pipeline.source_config_id)
            dest_cfg = self._session.get(DestinationConfig, pipeline.destination_config_id)
            if source_cfg is None or dest_cfg is None:
                raise PipelineConfigError(
                    f"Source or destination config missing for pipeline {pipeline.id}"
                )

            source = self._registry.get_source(source_cfg.connector)
            destination = self._registry.get_destination(dest_cfg.connector)
            validate_capabilities(pipeline, source, destination)
            # Resolve all config-level state before touching external systems, so a
            # misconfiguration fails fast without opening connections or creating tables.
            state, cursor_column, prior_cursor_value = self._build_extract_state(pipeline, run_id)
            staging_table = staging_table_name(pipeline.id)

            resolved_source = resolve_config(
                source_cfg.config, self._secret_resolver,
                config_schema=source.config_schema, tenant_id=source_cfg.tenant_id,
            )
            resolved_dest = resolve_config(
                dest_cfg.config, self._secret_resolver,
                config_schema=destination.config_schema, tenant_id=dest_cfg.tenant_id,
            )
            validate_connector_config(source, resolved_source)
            validate_connector_config(destination, resolved_dest)
            source.connect(resolved_source)
            destination.connect(resolved_dest)

            schema = source.discover(pipeline.stream)
            if not schema.columns:
                raise PipelineConfigError(
                    f"source stream {pipeline.stream!r} not found or has no columns"
                )
            validate_source_primary_key(pipeline, source, schema)
            destination.prepare_staging_table(
                staging_table, pipeline.stream, schema, pipeline.primary_key_columns
            )
            destination.cleanup_stale_staging_tables(self._get_active_pipeline_ids())
            source.cleanup_stale_slots(self._get_cdc_pipeline_id_hexes())

            run.status = RunStatus.RUNNING
            run.started_at = datetime.now(timezone.utc)
            self._session.commit()

            records_extracted = 0
            batch: list[Record] = []
            pk_cols = pipeline.primary_key_columns
            max_cursor = None

            for raw_record in source.extract(pipeline.stream, state):
                if cursor_column is not None:
                    value = raw_record.data.get(cursor_column)
                    if value is not None and (max_cursor is None or value > max_cursor):
                        max_cursor = value
                batch.append(raw_record)
                records_extracted += 1

                if len(batch) >= self._batch_size:
                    self._heartbeat(run_id)
                    destination.write_staging(staging_table, iter(batch))
                    batch = []

            if batch:
                destination.write_staging(staging_table, iter(batch))

            run.status = RunStatus.STAGED
            run.staged_at = datetime.now(timezone.utc)
            run.records_extracted = records_extracted
            self._session.commit()

            run.status = RunStatus.MERGING
            self._session.commit()

            if pipeline.read_strategy == ReadStrategy.CDC:
                result = destination.apply_changes(
                    staging_table,
                    pipeline.stream,
                    pk_cols,
                    pipeline.delete_strategy,
                )
            else:
                result = destination.merge_to_final(
                    staging_table=staging_table,
                    stream=pipeline.stream,
                    primary_key_columns=pk_cols,
                    write_mode=pipeline.write_mode,
                    delete_strategy=pipeline.delete_strategy,
                )

            run.status = RunStatus.SUCCEEDED
            run.completed_at = datetime.now(timezone.utc)
            run.records_written = result.records_written
            run.records_skipped = result.records_skipped
            if pipeline.read_strategy == ReadStrategy.CDC:
                cp = source.checkpoint()
                if cp is not None:
                    run.checkpoint_data = cp
            elif cursor_column is not None:
                new_value = (
                    _serialize_cursor(max_cursor)
                    if max_cursor is not None
                    else prior_cursor_value
                )
                run.checkpoint_data = {
                    "cursor_column": cursor_column,
                    "cursor_value": new_value,
                }
            self._session.commit()

        except PipelineConfigError:
            message = traceback.format_exc()
            self._session.rollback()
            run.status = RunStatus.CONFIG_ERROR
            run.error_message = message
            run.completed_at = datetime.now(timezone.utc)
            self._session.commit()

        except Exception:
            message = traceback.format_exc()
            self._session.rollback()
            run.status = RunStatus.FAILED
            run.error_message = message
            run.completed_at = datetime.now(timezone.utc)
            self._session.commit()

        finally:
            if source is not None:
                try:
                    source.close()
                except Exception:
                    pass
            if destination is not None:
                try:
                    destination.close()
                except Exception:
                    pass
            try:
                self._session.rollback()
                if pipeline is not None:
                    self._clear_active_run(pipeline, run)
                self._delete_claim(run_id)
            except Exception:
                pass

    def _build_extract_state(self, pipeline: Pipeline, run_id: uuid.UUID):
        if pipeline.read_strategy == ReadStrategy.CDC:
            prior = self._load_checkpoint(pipeline.id, run_id)
            state = {
                "slot": f"dr_slot_{pipeline.id.hex}",
                "lsn": prior.get("lsn") if prior else None,
                "table": pipeline.stream,
            }
            return state, None, None

        if pipeline.read_strategy != ReadStrategy.INCREMENTAL:
            return None, None, None

        cursor_column = (pipeline.read_config or {}).get("cursor_column")
        if not cursor_column:
            raise PipelineConfigError(
                "read_config.cursor_column is required for INCREMENTAL pipelines"
            )

        prior_value = self._load_cursor_value(pipeline.id, run_id, cursor_column)
        state = {
            "cursor_column": cursor_column,
            "cursor_value": prior_value,
            "inclusive": pipeline.write_mode != WriteMode.APPEND,
        }
        return state, cursor_column, prior_value

    def _load_checkpoint(self, pipeline_id: uuid.UUID, run_id: uuid.UUID) -> dict | None:
        return self._session.scalar(
            sa.select(PipelineRun.checkpoint_data)
            .where(
                PipelineRun.pipeline_id == pipeline_id,
                PipelineRun.id != run_id,
                PipelineRun.checkpoint_data.is_not(None),
            )
            .order_by(PipelineRun.queued_at.desc(), PipelineRun.id.desc())
            .limit(1)
        )

    def _load_cursor_value(self, pipeline_id: uuid.UUID, run_id: uuid.UUID, cursor_column: str):
        checkpoint = self._load_checkpoint(pipeline_id, run_id)
        if checkpoint is None:
            return None
        # A watermark only means something for the column it was measured on. If the
        # cursor column changed, start fresh: re-reading dedups on the PK, but carrying
        # the old column's high-water mark would skip rows permanently.
        if checkpoint.get("cursor_column") != cursor_column:
            return None
        return checkpoint.get("cursor_value")

    def _clear_active_run(self, pipeline: Pipeline, run: PipelineRun) -> None:
        self._session.execute(
            sa.update(Pipeline)
            .where(Pipeline.id == pipeline.id, Pipeline.active_run_id == run.id)
            .values(active_run_id=None)
        )
        self._session.commit()

    def _heartbeat(self, run_id: uuid.UUID) -> None:
        self._session.execute(
            sa.update(RunClaim)
            .where(RunClaim.run_id == run_id)
            .values(claimed_at=datetime.now(timezone.utc))
        )
        self._session.commit()

    def _delete_claim(self, run_id: uuid.UUID) -> None:
        self._session.execute(
            sa.delete(RunClaim).where(RunClaim.run_id == run_id)
        )
        self._session.commit()

    def _get_active_pipeline_ids(self) -> list[str]:
        rows = self._session.scalars(
            sa.select(PipelineRun.pipeline_id).where(
                PipelineRun.status.in_(list(ACTIVE_RUN_STATUSES))
            ).distinct()
        ).all()
        return [str(pid) for pid in rows]

    def _get_cdc_pipeline_id_hexes(self) -> list[str]:
        # Slots are named dr_slot_<pipeline.id.hex>; a slot is kept only while its
        # pipeline still exists and is CDC (a paused CDC pipeline keeps its slot).
        rows = self._session.scalars(
            sa.select(Pipeline.id).where(Pipeline.read_strategy == ReadStrategy.CDC)
        ).all()
        return [pid.hex for pid in rows]
