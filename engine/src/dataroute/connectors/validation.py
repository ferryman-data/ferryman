from dataroute.connectors.base import BaseDestination, BaseSource
from dataroute.enums import ReadStrategy, WriteMode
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
