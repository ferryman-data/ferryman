import traceback
import uuid
from datetime import datetime, timezone

import sqlalchemy as sa
from sqlalchemy.orm import Session

from dataroute.connectors.registry import ConnectorRegistry
from dataroute.db.models.pipeline import Pipeline
from dataroute.db.models.pipeline_run import PipelineRun
from dataroute.db.models.run_claim import RunClaim
from dataroute.db.models.source_config import SourceConfig
from dataroute.db.models.destination_config import DestinationConfig
from dataroute.enums import ACTIVE_RUN_STATUSES, RunStatus
from dataroute.records import Record, compute_content_hash, compute_record_key


def staging_table_name(pipeline_id: uuid.UUID | str) -> str:
    return f"_dr_staging_{str(pipeline_id).replace('-', '')}"


class RunExecutor:
    def __init__(
        self,
        session: Session,
        registry: ConnectorRegistry,
        worker_id: str,
        batch_size: int = 1000,
    ) -> None:
        self._session = session
        self._registry = registry
        self._worker_id = worker_id
        self._batch_size = batch_size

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
                raise RuntimeError(f"Pipeline {run.pipeline_id} not found for run {run_id}")
            source_cfg = self._session.get(SourceConfig, pipeline.source_config_id)
            dest_cfg = self._session.get(DestinationConfig, pipeline.destination_config_id)
            if source_cfg is None or dest_cfg is None:
                raise RuntimeError(f"Source or destination config missing for pipeline {pipeline.id}")

            source = self._registry.get_source(source_cfg.connector)
            destination = self._registry.get_destination(dest_cfg.connector)
            staging_table = staging_table_name(pipeline.id)

            source.connect(source_cfg.config)
            destination.connect(dest_cfg.config)

            schema = source.discover(pipeline.stream)
            destination.prepare_staging_table(staging_table, pipeline.stream, schema)
            destination.cleanup_stale_staging_tables(self._get_active_pipeline_ids())

            run.status = RunStatus.RUNNING
            run.started_at = datetime.now(timezone.utc)
            self._session.commit()

            records_extracted = 0
            batch: list[Record] = []
            pk_cols = pipeline.primary_key_columns

            for raw_record in source.extract(pipeline.stream, None):
                raw_record.record_key = compute_record_key(raw_record.data, pk_cols)
                raw_record.content_hash = compute_content_hash(raw_record.data, pk_cols)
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
