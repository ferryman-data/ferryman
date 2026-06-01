from types import SimpleNamespace

import pytest

from dataroute.connectors.destinations.postgres import PostgresDestination
from dataroute.connectors.validation import validate_capabilities
from dataroute.errors import PipelineConfigError
from dataroute.enums import DeleteStrategy, ReadStrategy, WriteMode


def _pipeline(read_strategy, write_mode, delete_strategy, primary_key_columns=("id",)):
    return SimpleNamespace(
        read_strategy=read_strategy, write_mode=write_mode, delete_strategy=delete_strategy,
        primary_key_columns=list(primary_key_columns),
    )


def _source(strategies):
    return SimpleNamespace(supported_strategies=strategies)


def _dest(write_modes, delete_strategies):
    return SimpleNamespace(
        supported_write_modes=write_modes, supported_delete_strategies=delete_strategies
    )


def test_valid_combination_passes():
    validate_capabilities(
        _pipeline(ReadStrategy.INCREMENTAL, WriteMode.MERGE, DeleteStrategy.IGNORE),
        _source([ReadStrategy.FULL_LOAD, ReadStrategy.INCREMENTAL]),
        _dest([WriteMode.MERGE], [DeleteStrategy.IGNORE]),
    )


def test_unsupported_read_strategy_raises():
    with pytest.raises(PipelineConfigError, match="read_strategy"):
        validate_capabilities(
            _pipeline(ReadStrategy.CDC, WriteMode.MERGE, DeleteStrategy.IGNORE),
            _source([ReadStrategy.FULL_LOAD]),
            _dest([WriteMode.MERGE], [DeleteStrategy.IGNORE]),
        )


def test_unsupported_write_mode_raises():
    with pytest.raises(PipelineConfigError, match="write_mode"):
        validate_capabilities(
            _pipeline(ReadStrategy.FULL_LOAD, WriteMode.REPLACE, DeleteStrategy.IGNORE),
            _source([ReadStrategy.FULL_LOAD]),
            _dest([WriteMode.MERGE], [DeleteStrategy.IGNORE]),
        )


def test_unsupported_delete_strategy_raises():
    with pytest.raises(PipelineConfigError, match="delete_strategy"):
        validate_capabilities(
            _pipeline(ReadStrategy.FULL_LOAD, WriteMode.MERGE, DeleteStrategy.SOFT_DELETE),
            _source([ReadStrategy.FULL_LOAD]),
            _dest([WriteMode.MERGE], [DeleteStrategy.IGNORE, DeleteStrategy.HARD_DELETE]),
        )


def test_primary_key_required_for_all_modes():
    with pytest.raises(PipelineConfigError, match="primary_key"):
        validate_capabilities(
            _pipeline(ReadStrategy.FULL_LOAD, WriteMode.APPEND, DeleteStrategy.IGNORE,
                      primary_key_columns=[]),
            _source([ReadStrategy.FULL_LOAD]),
            _dest([WriteMode.APPEND], [DeleteStrategy.IGNORE]),
        )


def test_cdc_requires_merge_write_mode():
    with pytest.raises(PipelineConfigError, match="CDC"):
        validate_capabilities(
            _pipeline(ReadStrategy.CDC, WriteMode.APPEND, DeleteStrategy.IGNORE),
            _source([ReadStrategy.CDC]),
            _dest([WriteMode.APPEND], [DeleteStrategy.IGNORE]),
        )


def test_cdc_with_merge_passes():
    validate_capabilities(
        _pipeline(ReadStrategy.CDC, WriteMode.MERGE, DeleteStrategy.HARD_DELETE),
        _source([ReadStrategy.CDC]),
        _dest([WriteMode.MERGE], [DeleteStrategy.HARD_DELETE]),
    )


def test_replace_requires_full_load():
    with pytest.raises(PipelineConfigError, match="REPLACE"):
        validate_capabilities(
            _pipeline(ReadStrategy.INCREMENTAL, WriteMode.REPLACE, DeleteStrategy.IGNORE),
            _source([ReadStrategy.INCREMENTAL]),
            _dest([WriteMode.REPLACE], [DeleteStrategy.IGNORE]),
        )


def test_replace_with_full_load_passes():
    validate_capabilities(
        _pipeline(ReadStrategy.FULL_LOAD, WriteMode.REPLACE, DeleteStrategy.IGNORE),
        _source([ReadStrategy.FULL_LOAD]),
        _dest([WriteMode.REPLACE], [DeleteStrategy.IGNORE]),
    )


def test_hard_delete_rejected_for_incremental():
    with pytest.raises(PipelineConfigError, match="HARD_DELETE"):
        validate_capabilities(
            _pipeline(ReadStrategy.INCREMENTAL, WriteMode.MERGE, DeleteStrategy.HARD_DELETE),
            _source([ReadStrategy.INCREMENTAL]),
            _dest([WriteMode.MERGE], [DeleteStrategy.HARD_DELETE]),
        )


def test_hard_delete_allowed_for_full_load():
    validate_capabilities(
        _pipeline(ReadStrategy.FULL_LOAD, WriteMode.MERGE, DeleteStrategy.HARD_DELETE),
        _source([ReadStrategy.FULL_LOAD]),
        _dest([WriteMode.MERGE], [DeleteStrategy.HARD_DELETE]),
    )


def test_hard_delete_allowed_for_cdc():
    validate_capabilities(
        _pipeline(ReadStrategy.CDC, WriteMode.MERGE, DeleteStrategy.HARD_DELETE),
        _source([ReadStrategy.CDC]),
        _dest([WriteMode.MERGE], [DeleteStrategy.HARD_DELETE]),
    )


def test_postgres_destination_declares_delete_strategies():
    assert PostgresDestination.supported_delete_strategies == [
        DeleteStrategy.IGNORE,
        DeleteStrategy.HARD_DELETE,
    ]


# --- source-side primary-key validation ---

from dataroute.connectors.base import SourceSchema  # noqa: E402
from dataroute.connectors.validation import validate_source_primary_key  # noqa: E402

_SRC_SCHEMA = SourceSchema(stream="public.users", columns={"id": "integer", "region": "text"})


def _src_pk(unique):
    return SimpleNamespace(has_unique_key=lambda stream, cols: unique)


def _pk_pipeline(pk):
    return SimpleNamespace(primary_key_columns=list(pk), stream="public.users")


def test_source_pk_missing_column_raises():
    with pytest.raises(PipelineConfigError, match="do not exist"):
        validate_source_primary_key(_pk_pipeline(["nope"]), _src_pk(True), _SRC_SCHEMA)


def test_source_pk_not_unique_raises():
    with pytest.raises(PipelineConfigError, match="unique"):
        validate_source_primary_key(_pk_pipeline(["id"]), _src_pk(False), _SRC_SCHEMA)


def test_source_pk_unique_passes():
    validate_source_primary_key(_pk_pipeline(["id"]), _src_pk(True), _SRC_SCHEMA)


def test_source_pk_unknown_uniqueness_passes():
    # None = view/foreign table: can't structurally verify, trust the config
    validate_source_primary_key(_pk_pipeline(["id"]), _src_pk(None), _SRC_SCHEMA)
