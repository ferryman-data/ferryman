from dataroute.connectors.base import BaseDestination, BaseSource
from dataroute.enums import DeleteStrategy, ReadStrategy, WriteMode
from dataroute.errors import PipelineConfigError


def validate_capabilities(pipeline, source: BaseSource, destination: BaseDestination) -> None:
    if pipeline.read_strategy not in source.supported_strategies:
        raise PipelineConfigError(
            f"Source does not support read_strategy {pipeline.read_strategy.value}; "
            f"supports {[s.value for s in source.supported_strategies]}"
        )
    if pipeline.write_mode not in destination.supported_write_modes:
        raise PipelineConfigError(
            f"Destination does not support write_mode {pipeline.write_mode.value}; "
            f"supports {[w.value for w in destination.supported_write_modes]}"
        )
    if pipeline.delete_strategy not in destination.supported_delete_strategies:
        raise PipelineConfigError(
            f"Destination does not support delete_strategy {pipeline.delete_strategy.value}; "
            f"supports {[d.value for d in destination.supported_delete_strategies]}"
        )
    if pipeline.read_strategy == ReadStrategy.CDC and pipeline.write_mode != WriteMode.MERGE:
        raise PipelineConfigError(
            f"CDC pipelines require write_mode MERGE, got {pipeline.write_mode.value}"
        )
    # MERGE and CDC upsert on the business primary key, so it must be defined.
    if (pipeline.write_mode == WriteMode.MERGE or pipeline.read_strategy == ReadStrategy.CDC) \
            and not pipeline.primary_key_columns:
        raise PipelineConfigError(
            "MERGE / CDC pipelines require non-empty primary_key_columns"
        )
    # REPLACE replaces the whole table with the staged set, so it needs a complete
    # snapshot — only FULL_LOAD provides one. With a partial set (INCREMENTAL) it
    # would discard every unchanged row.
    if pipeline.write_mode == WriteMode.REPLACE and pipeline.read_strategy != ReadStrategy.FULL_LOAD:
        raise PipelineConfigError(
            f"write_mode REPLACE requires read_strategy FULL_LOAD, "
            f"got {pipeline.read_strategy.value}"
        )
    # Snapshot HARD_DELETE deletes rows absent from staging, which is only correct
    # when staging is the complete current set (FULL_LOAD) or an explicit change
    # stream (CDC). With INCREMENTAL it would delete every unchanged row.
    if pipeline.delete_strategy == DeleteStrategy.HARD_DELETE and pipeline.read_strategy not in (
        ReadStrategy.FULL_LOAD,
        ReadStrategy.CDC,
    ):
        raise PipelineConfigError(
            f"delete_strategy HARD_DELETE requires read_strategy FULL_LOAD or CDC, "
            f"got {pipeline.read_strategy.value}"
        )
