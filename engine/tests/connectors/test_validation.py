import traceback
import uuid
from types import SimpleNamespace

import pytest

from ferryman.connectors.destinations.postgres import PostgresDestination
from ferryman.connectors.validation import (
    apply_namespace,
    check_column_names,
    check_name_lengths,
    check_target_table,
    checked_target_options,
    curated_columns,
    database_of,
    declared_keys,
    effective_namespace,
    effective_source,
    effective_target,
    validate_capabilities,
    validate_key_acceptance,
    validate_target_config,
)
from ferryman.enums import DeleteStrategy, ReadStrategy, UnverifiedKey, WriteMode
from ferryman.errors import PipelineConfigError


def _pipeline(read_strategy, write_mode, delete_strategy, primary_key_columns=("id",)):
    return SimpleNamespace(
        read_strategy=read_strategy,
        write_mode=write_mode,
        delete_strategy=delete_strategy,
        primary_key_columns=list(primary_key_columns),
    )


def _source(strategies, deletes=True):
    return SimpleNamespace(
        supported_strategies=strategies, change_read_deletes=deletes, display_name="Azure Cosmos DB", name="x"
    )


def _dest(write_modes, delete_strategies):
    return SimpleNamespace(supported_write_modes=write_modes, supported_delete_strategies=delete_strategies)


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
            _pipeline(ReadStrategy.FULL_LOAD, WriteMode.APPEND, DeleteStrategy.IGNORE, primary_key_columns=[]),
            _source([ReadStrategy.FULL_LOAD]),
            _dest([WriteMode.APPEND], [DeleteStrategy.IGNORE]),
        )


def test_primary_key_columns_must_not_repeat():
    # L-15: ["id", "id"] passed validation and reached the destination's DDL and ON CONFLICT.
    with pytest.raises(PipelineConfigError, match="more than once.*id"):
        validate_capabilities(
            _pipeline(
                ReadStrategy.FULL_LOAD,
                WriteMode.MERGE,
                DeleteStrategy.IGNORE,
                primary_key_columns=["id", "tenant", "id"],
            ),
            _source([ReadStrategy.FULL_LOAD]),
            _dest([WriteMode.MERGE], [DeleteStrategy.IGNORE]),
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


# #182: change tracking reads changes, deletes included, as CDC does, so the same rule holds.
@pytest.mark.parametrize("mode", [WriteMode.APPEND, WriteMode.REPLACE])
def test_change_tracking_requires_merge_write_mode(mode):
    with pytest.raises(PipelineConfigError, match="CHANGE_TRACKING pipelines require write_mode MERGE"):
        validate_capabilities(
            _pipeline(ReadStrategy.CHANGE_TRACKING, mode, DeleteStrategy.IGNORE),
            _source([ReadStrategy.CHANGE_TRACKING]),
            _dest([mode], [DeleteStrategy.IGNORE]),
        )


@pytest.mark.parametrize("delete", [DeleteStrategy.HARD_DELETE, DeleteStrategy.IGNORE])
def test_change_tracking_with_merge_passes(delete):
    validate_capabilities(
        _pipeline(ReadStrategy.CHANGE_TRACKING, WriteMode.MERGE, delete),
        _source([ReadStrategy.CHANGE_TRACKING]),
        _dest([WriteMode.MERGE], [delete]),
    )


# #192: a change read's deletes mark rows under SOFT_DELETE, as a snapshot's absent keys do.
@pytest.mark.parametrize("read", [ReadStrategy.CDC, ReadStrategy.CHANGE_TRACKING])
def test_a_change_read_takes_soft_delete_with_merge(read):
    validate_capabilities(
        _pipeline(read, WriteMode.MERGE, DeleteStrategy.SOFT_DELETE),
        _source([read]),
        _dest([WriteMode.MERGE], [DeleteStrategy.SOFT_DELETE]),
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


@pytest.mark.parametrize("delete", [DeleteStrategy.HARD_DELETE, DeleteStrategy.SOFT_DELETE])
def test_a_change_read_that_carries_no_deletes_takes_only_ignore(delete):
    source = _source([ReadStrategy.CDC, ReadStrategy.FULL_LOAD], deletes=False)
    destination = _dest([WriteMode.MERGE], list(DeleteStrategy))
    with pytest.raises(PipelineConfigError, match="its changes never include a delete"):
        validate_capabilities(_pipeline(ReadStrategy.CDC, WriteMode.MERGE, delete), source, destination)
    validate_capabilities(_pipeline(ReadStrategy.CDC, WriteMode.MERGE, DeleteStrategy.IGNORE), source, destination)
    # Its full load still does: a whole snapshot shows what is gone.
    validate_capabilities(_pipeline(ReadStrategy.FULL_LOAD, WriteMode.MERGE, delete), source, destination)


def test_postgres_destination_declares_delete_strategies():
    assert PostgresDestination.supported_delete_strategies == [
        DeleteStrategy.IGNORE,
        DeleteStrategy.HARD_DELETE,
        DeleteStrategy.SOFT_DELETE,
    ]


# --- source-side primary-key validation ---

from ferryman.connectors.base import SourceSchema  # noqa: E402
from ferryman.connectors.validation import validate_source_primary_key  # noqa: E402

_SRC_SCHEMA = SourceSchema(
    stream="public.users", columns={"id": "integer", "region": "text"}, not_null={"id", "region"}
)


def _src_pk(unique):
    return SimpleNamespace(has_unique_key=lambda stream, cols: unique, declares_keys=False)


def _pk_pipeline(pk, read_strategy=ReadStrategy.FULL_LOAD):
    return SimpleNamespace(primary_key_columns=list(pk), stream="public.users", read_strategy=read_strategy)


def test_source_pk_missing_column_raises():
    with pytest.raises(PipelineConfigError, match="do not exist"):
        validate_source_primary_key(_pk_pipeline(["nope"]), _src_pk(True), _SRC_SCHEMA)


def test_source_pk_not_unique_raises():
    with pytest.raises(PipelineConfigError, match="unique"):
        validate_source_primary_key(_pk_pipeline(["id"]), _src_pk(False), _SRC_SCHEMA)


def test_source_pk_unique_passes():
    validate_source_primary_key(_pk_pipeline(["id"]), _src_pk(True), _SRC_SCHEMA)


def test_source_pk_on_nullable_columns_raises():
    # H-09: a unique index over a nullable column allows any number of NULLs, so it proves
    # nothing, and the final table's primary key can't hold NULL: every run FAILED and was
    # retried instead of stopping as a config error.
    schema = SourceSchema(stream="public.users", columns={"id": "integer"}, not_null=set())
    with pytest.raises(PipelineConfigError, match="NOT NULL"):
        validate_source_primary_key(_pk_pipeline(["id"]), _src_pk(True), schema)


def test_source_pk_nullability_unchecked_when_uniqueness_is_unknown():
    # Views report every column nullable; they're trusted like their uniqueness.
    schema = SourceSchema(stream="public.users", columns={"id": "integer"}, not_null=set())
    validate_source_primary_key(_pk_pipeline(["id"]), _src_pk(None), schema)


def test_source_pk_unknown_uniqueness_passes():
    # None = view/foreign table: can't structurally verify, trust the config
    validate_source_primary_key(_pk_pipeline(["id"]), _src_pk(None), _SRC_SCHEMA)


def _cdc_src(identity):
    return SimpleNamespace(
        has_unique_key=lambda stream, cols: True,
        replica_identity_columns=lambda stream: identity,
        declares_keys=False,
    )


def test_cdc_pk_outside_replica_identity_raises():
    # H-03: a DELETE event carries only the replica-identity columns. With pipeline PK
    # [region] and identity {id}, deletes staged as {id: ...} and never matched a row.
    with pytest.raises(PipelineConfigError, match="replica identity"):
        validate_source_primary_key(_pk_pipeline(["region"], ReadStrategy.CDC), _cdc_src({"id"}), _SRC_SCHEMA)


def test_cdc_pk_without_any_replica_identity_raises():
    with pytest.raises(PipelineConfigError, match="replica identity"):
        validate_source_primary_key(_pk_pipeline(["id"], ReadStrategy.CDC), _cdc_src(set()), _SRC_SCHEMA)


def test_cdc_pk_covered_by_replica_identity_passes():
    validate_source_primary_key(_pk_pipeline(["id"], ReadStrategy.CDC), _cdc_src({"id", "region"}), _SRC_SCHEMA)


def test_cdc_unknown_replica_identity_passes():
    validate_source_primary_key(_pk_pipeline(["id"], ReadStrategy.CDC), _cdc_src(None), _SRC_SCHEMA)


def test_replica_identity_is_not_checked_for_snapshot_reads():
    validate_source_primary_key(_pk_pipeline(["region"]), _cdc_src({"id"}), _SRC_SCHEMA)


_TRACKED = SourceSchema(
    stream="orders",
    columns={"id": "integer", "line": "integer", "sku": "text"},
    not_null={"id", "line", "sku"},
    primary_key=["id", "line"],
)


# A deleted row comes from change tracking with its primary key alone, so a pipeline keyed on
# anything else couldn't apply it.
def test_change_tracking_key_outside_the_primary_key_raises():
    with pytest.raises(PipelineConfigError, match=r"must be columns of the primary key of public.users \(id, line\)"):
        validate_source_primary_key(_pk_pipeline(["sku"], ReadStrategy.CHANGE_TRACKING), _src_pk(True), _TRACKED)


@pytest.mark.parametrize("key", [["id", "line"], ["line", "id"]])
def test_change_tracking_key_within_the_primary_key_passes(key):
    validate_source_primary_key(_pk_pipeline(key, ReadStrategy.CHANGE_TRACKING), _src_pk(True), _TRACKED)


def test_change_tracking_leaves_a_table_without_a_primary_key_to_its_prerequisites():
    schema = SourceSchema(stream="orders", columns={"id": "integer"}, not_null={"id"})
    validate_source_primary_key(_pk_pipeline(["id"], ReadStrategy.CHANGE_TRACKING), _src_pk(True), schema)


# --- a key the source can't prove unique (#580, #581) ---


def _declaring(keys):
    # A source whose tables declare keys: `keys` as unique_keys gives them, None for a view.
    def has_unique_key(stream, cols):
        return None if keys is None else any(set(key) <= set(cols) for key in keys)

    return SimpleNamespace(
        name="fake",
        display_name="Fake",
        declares_keys=True,
        unique_keys=lambda stream: keys,
        has_unique_key=has_unique_key,
        replica_identity_columns=lambda stream: None,
    )


def _accepting(pk, kind=None, columns=None, read_strategy=ReadStrategy.FULL_LOAD):
    pipeline = _pk_pipeline(pk, read_strategy)
    pipeline.unverified_key = (
        {"kind": kind.value, "columns": list(columns or pk), "by": "a@b.c", "at": "2026-12-02T00:00:00+00:00"}
        if kind
        else None
    )
    return pipeline


def test_a_key_no_unique_key_covers_needs_someone_to_accept_it():
    with pytest.raises(PipelineConfigError, match="Accept the unverified key") as refused:
        validate_source_primary_key(_accepting(["region"]), _declaring([]), _SRC_SCHEMA)
    assert "merged into one" in str(refused.value)
    validate_source_primary_key(_accepting(["region"], UnverifiedKey.NO_SOURCE_KEY), _declaring([]), _SRC_SCHEMA)


def test_a_view_key_is_never_trusted_unaccepted():
    # #581: a key ticked on a view was trusted without a word, and one that wasn't unique lost rows.
    with pytest.raises(PipelineConfigError, match="it is a view"):
        validate_source_primary_key(_accepting(["id"]), _declaring(None), _SRC_SCHEMA)
    validate_source_primary_key(_accepting(["id"], UnverifiedKey.NO_SOURCE_KEY), _declaring(None), _SRC_SCHEMA)


def test_an_acceptance_covers_only_the_columns_it_was_given_for():
    pipeline = _accepting(["region"], UnverifiedKey.NO_SOURCE_KEY, columns=["id", "region"])
    with pytest.raises(PipelineConfigError, match="Accept the unverified key"):
        validate_source_primary_key(pipeline, _declaring([]), _SRC_SCHEMA)
    reordered = _accepting(["region", "id"], UnverifiedKey.NO_SOURCE_KEY, columns=["id", "region"])
    validate_source_primary_key(reordered, _declaring([]), _SRC_SCHEMA)


def test_columns_in_place_of_a_declared_key_need_the_override():
    source = _declaring([["id"]])
    with pytest.raises(PipelineConfigError, match=r"declares a key \(id\).*pipelines:override_key"):
        validate_source_primary_key(_accepting(["region"], UnverifiedKey.NO_SOURCE_KEY), source, _SRC_SCHEMA)
    validate_source_primary_key(_accepting(["region"], UnverifiedKey.REPLACES_SOURCE_KEY), source, _SRC_SCHEMA)


def test_a_declared_key_needs_nobodys_acceptance():
    source = _declaring([["id"], ["region"]])
    validate_source_primary_key(_accepting(["region"]), source, _SRC_SCHEMA)
    validate_source_primary_key(_accepting(["id", "region"]), source, _SRC_SCHEMA)


def test_a_unique_index_over_a_nullable_column_is_no_declared_key():
    schema = SourceSchema(stream="public.users", columns={"id": "integer", "code": "text"}, not_null={"id"})
    source = _declaring([["id"], ["code"]])
    assert declared_keys(source, schema, "users") == [["id"]]
    with pytest.raises(PipelineConfigError, match="allow NULL"):
        validate_source_primary_key(_accepting(["code"], UnverifiedKey.NO_SOURCE_KEY), source, schema)
    validate_source_primary_key(_accepting(["code"], UnverifiedKey.REPLACES_SOURCE_KEY), source, schema)


def test_a_view_declares_no_keys():
    assert declared_keys(_declaring(None), _SRC_SCHEMA, "users") is None


@pytest.mark.parametrize("read_strategy", [ReadStrategy.CDC, ReadStrategy.CHANGE_TRACKING])
def test_no_change_read_takes_an_unverified_key(read_strategy):
    # A delete event carries only the key the table declares: whatever was accepted.
    pipeline = _accepting(["region"], UnverifiedKey.REPLACES_SOURCE_KEY, read_strategy=read_strategy)
    with pytest.raises(PipelineConfigError, match=f"{read_strategy.value} needs a key"):
        validate_source_primary_key(pipeline, _declaring([["id"]]), _SRC_SCHEMA)
    with pytest.raises(PipelineConfigError, match=f"{read_strategy.value} needs a key"):
        validate_key_acceptance(pipeline, _declaring([["id"]]))


def test_an_acceptance_is_refused_where_no_key_is_declared_to_check():
    with pytest.raises(PipelineConfigError, match="declares no keys"):
        validate_key_acceptance(
            _accepting(["id"], UnverifiedKey.NO_SOURCE_KEY),
            SimpleNamespace(name="files", display_name="Files", declares_keys=False),
        )
    validate_key_acceptance(
        _accepting(["id"]), SimpleNamespace(name="files", display_name="Files", declares_keys=False)
    )
    validate_key_acceptance(_accepting(["id"], UnverifiedKey.NO_SOURCE_KEY), _declaring([]))


def test_a_source_that_declares_no_keys_is_judged_as_before():
    # A folder of files, Cosmos DB: nothing to accept, and a key it disproves is still refused.
    with pytest.raises(PipelineConfigError, match="no unique key covering"):
        validate_source_primary_key(_pk_pipeline(["id"]), _src_pk(False), _SRC_SCHEMA)
    validate_source_primary_key(_pk_pipeline(["id"]), _src_pk(None), _SRC_SCHEMA)


# --- connector config-schema validation ---

from ferryman.connectors.sources.postgres import PostgresSource  # noqa: E402
from ferryman.connectors.validation import validate_connector_config  # noqa: E402


def _connector(schema, name="fake"):
    return SimpleNamespace(name=name, config_schema=schema)


_PG_SCHEMA = {
    "type": "object",
    "properties": {
        "host": {"type": "string"},
        "port": {"type": "integer"},
        "dbname": {"type": "string"},
        "user": {"type": "string"},
    },
    "required": ["host", "dbname", "user"],
}


def test_connector_config_valid_passes():
    validate_connector_config(_connector(_PG_SCHEMA), {"host": "h", "dbname": "d", "user": "u", "port": 5432})


def test_connector_config_missing_required_raises():
    with pytest.raises(PipelineConfigError, match="fake config invalid"):
        validate_connector_config(_connector(_PG_SCHEMA), {"host": "h", "user": "u"})


def test_connector_config_wrong_type_raises():
    with pytest.raises(PipelineConfigError, match="invalid"):
        validate_connector_config(_connector(_PG_SCHEMA), {"host": "h", "dbname": "d", "user": "u", "port": "nope"})


def test_connector_config_no_schema_is_noop():
    validate_connector_config(_connector(None), {"anything": 1})
    validate_connector_config(_connector({}), {"anything": 1})


def test_connector_config_real_postgres_schema():
    validate_connector_config(PostgresSource(), {"host": "h", "dbname": "d", "user": "u"})
    with pytest.raises(PipelineConfigError):
        validate_connector_config(PostgresSource(), {"host": "h"})  # missing dbname/user


def test_soft_delete_with_full_load_merge_passes():
    validate_capabilities(
        _pipeline(ReadStrategy.FULL_LOAD, WriteMode.MERGE, DeleteStrategy.SOFT_DELETE),
        _source([ReadStrategy.FULL_LOAD]),
        _dest([WriteMode.MERGE], [DeleteStrategy.SOFT_DELETE]),
    )


def test_soft_delete_requires_a_snapshot_or_a_change_read():
    with pytest.raises(
        PipelineConfigError, match="SOFT_DELETE requires read_strategy FULL_LOAD, CDC or CHANGE_TRACKING"
    ):
        validate_capabilities(
            _pipeline(ReadStrategy.INCREMENTAL, WriteMode.MERGE, DeleteStrategy.SOFT_DELETE),
            _source(list(ReadStrategy)),
            _dest(list(WriteMode), list(DeleteStrategy)),
        )


@pytest.mark.parametrize("mode", [WriteMode.APPEND, WriteMode.REPLACE])
def test_soft_delete_requires_merge(mode):
    with pytest.raises(PipelineConfigError, match="SOFT_DELETE"):
        validate_capabilities(
            _pipeline(ReadStrategy.FULL_LOAD, mode, DeleteStrategy.SOFT_DELETE),
            _source(list(ReadStrategy)),
            _dest(list(WriteMode), list(DeleteStrategy)),
        )


def test_postgres_destination_declares_soft_delete():
    assert DeleteStrategy.SOFT_DELETE in PostgresDestination.supported_delete_strategies


# --- config_schema strictness (M-21) ---

from ferryman.connectors.destinations.azure_blob import AzureBlobDestination  # noqa: E402
from ferryman.connectors.destinations.azure_sql import AzureSqlDestination  # noqa: E402
from ferryman.connectors.destinations.snowflake import SnowflakeDestination  # noqa: E402
from ferryman.connectors.sources.azure_blob import AzureBlobSource  # noqa: E402
from ferryman.connectors.sources.azure_cosmos import AzureCosmosSource  # noqa: E402
from ferryman.connectors.sources.azure_sql import AzureSqlSource  # noqa: E402
from ferryman.connectors.sources.mysql import MySqlSource  # noqa: E402
from ferryman.connectors.sources.s3 import S3Source  # noqa: E402

CONNECTORS = [
    PostgresSource,
    PostgresDestination,
    AzureSqlSource,
    AzureSqlDestination,
    AzureBlobSource,
    AzureBlobDestination,
    S3Source,
    AzureCosmosSource,
    SnowflakeDestination,
    MySqlSource,
]
DESTINATIONS = [PostgresDestination, AzureSqlDestination, AzureBlobDestination, SnowflakeDestination]


# The schema checks below run over CONNECTORS: one missing from it is never checked, as the SQL
# Server destination wasn't when it was added.
def test_the_schema_checks_cover_every_registered_connector():
    from ferryman.connectors.registry import get_registry

    registry = get_registry()
    registered = {type(registry.get_source(n)) for n in registry.list_sources()} | {
        type(registry.get_destination(n)) for n in registry.list_destinations()
    }
    assert registered == set(CONNECTORS)


_PG_OK = {"host": "h", "dbname": "d", "user": "u"}
_AZ_OK = {"server": "h", "database": "d", "user": "u"}
_BLOB_OK = {"account": "contosodata"}
_COSMOS_OK = {"account": "contoso-orders"}
_MYSQL_OK = {"host": "h", "user": "u"}


@pytest.mark.parametrize(
    "connector, config",
    [
        (PostgresSource(), {**_PG_OK, "ssl_mode": "verify-full"}),  # typo: TLS silently dropped
        (PostgresSource(), {**_PG_OK, "pasword": "x"}),
        (PostgresSource(), {**_PG_OK, "sslmode": "verify-ful"}),
        (PostgresSource(), {**_PG_OK, "port": 0}),
        (PostgresSource(), {**_PG_OK, "port": 70000}),
        (PostgresDestination(), {**_PG_OK, "ssl_mode": "require"}),
        (PostgresDestination(), {**_PG_OK, "sslmode": "on"}),
        (AzureSqlSource(), {**_AZ_OK, "encryption": "yes"}),
        (AzureSqlSource(), {**_AZ_OK, "port": -1}),
        (AzureBlobSource(), {**_BLOB_OK, "acount": "x"}),
        (AzureBlobSource(), {"account": "contoso.blob.core.windows.net"}),
        (AzureBlobSource(), {**_BLOB_OK, "container": "Has_Caps"}),
        (AzureBlobSource(), {**_BLOB_OK, "csv_delimiter": ","}),
        (AzureCosmosSource(), {"account": "contoso.documents.azure.com"}),
        (AzureCosmosSource(), {"account": "-contoso"}),
        (AzureCosmosSource(), {"account": "ab"}),
        (AzureCosmosSource(), {**_COSMOS_OK, "acount_key": "x"}),
        (MySqlSource(), {**_MYSQL_OK, "ssl_mode": "required"}),
        (MySqlSource(), {**_MYSQL_OK, "sslmode": "require"}),
        (MySqlSource(), {**_MYSQL_OK, "port": 0}),
    ],
)
def test_config_schema_rejects_typos_and_bad_values(connector, config):
    with pytest.raises(PipelineConfigError):
        validate_connector_config(connector, config)


@pytest.mark.parametrize(
    "connector, config",
    [
        (PostgresSource(), {**_PG_OK, "port": 5432, "sslmode": "verify-full", "schema": "s", "password": "p"}),
        (PostgresDestination(), {**_PG_OK, "sslmode": "disable"}),
        (AzureSqlSource(), {**_AZ_OK, "port": 1433, "encrypt": "yes", "trust_server_certificate": "no"}),
        (AzureBlobSource(), {**_BLOB_OK, "container": "landing-zone", "sas_token": "sv=1&sig=x"}),
        (AzureCosmosSource(), {**_COSMOS_OK, "database": "sales", "key": "a2V5"}),
        (MySqlSource(), {**_MYSQL_OK, "port": 3306, "database": "app", "sslmode": "verify-identity", "password": "p"}),
    ],
)
def test_config_schema_accepts_valid_configs(connector, config):
    validate_connector_config(connector, config)


# The new-connection picker titles each connector by its product name, its key beneath.
@pytest.mark.parametrize("connector", CONNECTORS)
def test_every_connector_declares_its_product_name(connector):
    assert connector.display_name and connector.display_name != connector.name


# UX-10: the connection form showed raw keys ("Dbname", "Sslmode"), no placeholders, and filed
# User under Connection. The schema is what the form renders, so it carries the presentation.
@pytest.mark.parametrize("connector", CONNECTORS)
def test_config_schema_titles_every_field(connector):
    props = connector.config_schema["properties"]
    assert all(p.get("title") for p in props.values()), [k for k, p in props.items() if not p.get("title")]


@pytest.mark.parametrize("connector", [PostgresSource, PostgresDestination, AzureSqlSource, AzureSqlDestination])
def test_config_schema_groups_the_login_under_credentials(connector):
    props = connector.config_schema["properties"]
    assert props["user"].get("x-group") == "credentials"
    assert props["password"].get("x-secret") is True


@pytest.mark.parametrize("connector", CONNECTORS)
def test_config_schema_gives_free_text_fields_an_example(connector):
    props = connector.config_schema["properties"]
    free = [k for k, p in props.items() if "enum" not in p and not p.get("x-secret") and k != "user"]
    assert all(props[k].get("examples") for k in free), free


@pytest.mark.parametrize(
    "connector, pairs",
    [
        (PostgresSource, [("host", "port"), ("dbname", "schema")]),
        (PostgresDestination, [("host", "port"), ("dbname", "schema")]),
        (AzureSqlSource, [("server", "port"), ("database", "schema")]),
        (AzureSqlDestination, [("server", "port"), ("database", "schema")]),
    ],
)
def test_config_schema_pairs_each_field_with_the_one_before_it(connector, pairs):
    keys = list(connector.config_schema["properties"])
    props = connector.config_schema["properties"]
    for first, second in pairs:
        assert keys.index(second) == keys.index(first) + 1
        assert props[second].get("x-pair") is True


def test_blob_storage_keeps_its_sas_token_secret():
    assert AzureBlobSource.config_schema["properties"]["sas_token"].get("x-secret") is True


def test_cosmos_db_keeps_its_account_key_secret():
    assert AzureCosmosSource.config_schema["properties"]["key"].get("x-secret") is True


# --- validate_source_stream: the live-source checks shared by pre-flight and the worker ---

from ferryman.connectors.validation import validate_source_stream  # noqa: E402


def _stream_pipeline(read_strategy=ReadStrategy.FULL_LOAD, cursor=None, pk=("id",)):
    return SimpleNamespace(
        primary_key_columns=list(pk),
        stream="users",
        read_strategy=read_strategy,
        read_config={"cursor_column": cursor} if cursor else None,
    )


def _stream_source(unique=True, cdc_problems=()):
    return SimpleNamespace(
        has_unique_key=lambda stream, cols: unique,
        replica_identity_columns=lambda stream: {"id"},
        cdc_prerequisite_problems=lambda stream: list(cdc_problems),
        declares_keys=False,
    )


def test_stream_check_reports_a_missing_stream():
    with pytest.raises(PipelineConfigError, match="'users' not found"):
        validate_source_stream(_stream_pipeline(), _stream_source(), SourceSchema("users", {}))


def test_stream_check_reports_a_missing_cursor_column():
    with pytest.raises(PipelineConfigError, match="cursor_column 'updated_at' does not exist"):
        validate_source_stream(
            _stream_pipeline(ReadStrategy.INCREMENTAL, cursor="updated_at"), _stream_source(), _SRC_SCHEMA
        )


def test_stream_check_allows_only_the_cursor_columns_the_source_can_follow():
    schema = SourceSchema(
        "users",
        {"id": "integer", "_file_modified_at": "timestamptz"},
        not_null={"id"},
        cursor_columns=["_file_modified_at"],
    )
    with pytest.raises(PipelineConfigError, match="only by _file_modified_at, not 'id'"):
        validate_source_stream(_stream_pipeline(ReadStrategy.INCREMENTAL, cursor="id"), _stream_source(), schema)
    validate_source_stream(
        _stream_pipeline(ReadStrategy.INCREMENTAL, cursor="_file_modified_at"), _stream_source(), schema
    )


def test_stream_check_runs_the_primary_key_check():
    with pytest.raises(PipelineConfigError, match="no unique key"):
        validate_source_stream(_stream_pipeline(), _stream_source(unique=False), _SRC_SCHEMA)


def test_stream_check_reports_cdc_prerequisites_only_for_cdc():
    source = _stream_source(cdc_problems=["wal_level is 'replica'; CDC needs 'logical'"])
    validate_source_stream(_stream_pipeline(), source, _SRC_SCHEMA)
    with pytest.raises(PipelineConfigError, match="wal_level"):
        validate_source_stream(_stream_pipeline(ReadStrategy.CDC), source, _SRC_SCHEMA)


def test_stream_check_reports_change_tracking_prerequisites():
    source = _stream_source(cdc_problems=["change tracking is off for table dbo.users. Turn it on with: X"])
    schema = SourceSchema("users", {"id": "integer"}, not_null={"id"}, primary_key=["id"])
    with pytest.raises(PipelineConfigError, match="Turn it on with: X"):
        validate_source_stream(_stream_pipeline(ReadStrategy.CHANGE_TRACKING), source, schema)


def _namespaced(key="schema", name="postgres"):
    return SimpleNamespace(name=name, namespace_key=key, namespace_label="Schema")


def test_no_pipeline_namespace_leaves_the_config_alone():
    config = {"host": "h"}
    assert apply_namespace(_namespaced(), config, None) is config
    assert apply_namespace(_namespaced(), config, "") is config


def test_a_pipeline_namespace_fills_the_key_the_connection_left_unset():
    got = apply_namespace(_namespaced(), {"host": "h"}, "sales")
    assert got == {"host": "h", "schema": "sales"}


@pytest.mark.parametrize("unset", [None, ""])
def test_an_empty_connection_value_counts_as_unset(unset):
    assert apply_namespace(_namespaced(), {"schema": unset}, "sales") == {"schema": "sales"}


def test_the_connector_owns_the_key_name():
    assert apply_namespace(_namespaced("database"), {}, "orders") == {"database": "orders"}


def test_the_same_value_as_the_connection_is_fine():
    config = {"schema": "sales"}
    assert apply_namespace(_namespaced(), config, "sales") == config


def test_a_different_value_than_the_connection_is_a_config_error():
    with pytest.raises(PipelineConfigError, match="sales.*archive|archive.*sales"):
        apply_namespace(_namespaced(), {"schema": "sales"}, "archive")


def test_a_source_without_a_namespace_refuses_one():
    with pytest.raises(PipelineConfigError, match="no namespace"):
        apply_namespace(_namespaced(key=None, name="dynamo"), {}, "x")


def test_the_input_config_is_not_modified():
    config = {"host": "h"}
    apply_namespace(_namespaced(), config, "sales")
    assert config == {"host": "h"}


# The wizard renders a destination's target step from target_schema, as the connection form
# renders config_schema, so it carries the presentation the same way.
@pytest.mark.parametrize("destination", DESTINATIONS)
def test_target_schema_titles_and_exemplifies_every_field(destination):
    props = destination.target_schema["properties"]
    assert all(p.get("title") for p in props.values())
    # As in config_schema: free text has examples; a choice (Snowflake's names) has its titles.
    assert all(p.get("examples") for p in props.values() if "enum" not in p)
    assert all(p.get("x-enum-titles", {}).keys() == set(p["enum"]) for p in props.values() if "enum" in p)


@pytest.mark.parametrize("destination", DESTINATIONS)
def test_target_schema_defaults_only_from_what_the_wizard_knows(destination):
    props = destination.target_schema["properties"]
    known = {"source.namespace", "source.stream"}
    assert {p["x-default-from"] for p in props.values() if "x-default-from" in p} <= known


def test_a_target_table_the_destination_refuses_is_named_with_its_hint():
    check_target_table(PostgresDestination, "my table")
    check_target_table(AzureBlobDestination, "sales/orders")
    with pytest.raises(PipelineConfigError, match=r"The table name 'my table' can't be used: use letters, digits"):
        check_target_table(AzureBlobDestination, "my table")
    with pytest.raises(PipelineConfigError, match="can't be used"):
        check_target_table(AzureBlobDestination, "x" * 1025)


def _target_dest(**over):
    base = dict(
        name="pg",
        namespace_key="schema",
        default_namespace="public",
        target_schema=PostgresDestination.target_schema,
        # The base class's naming hooks: names as the source has them.
        default_table=lambda stream, options: stream,
        column_name=lambda name: name,
        name_problems=lambda columns: [],
    )
    return SimpleNamespace(**{**base, **over})


def test_no_target_config_is_valid():
    validate_target_config(_target_dest(), None)
    validate_target_config(_target_dest(), {})


def test_a_valid_target_config_passes():
    validate_target_config(_target_dest(), {"namespace": "sales", "table": "orders_copy"})


@pytest.mark.parametrize(
    "bad",
    [
        {"namespace": ""},
        {"table": ""},
        {"table": 5},
        {"namespace": ["a"]},
        {"unknown": "x"},
    ],
)
def test_a_target_config_the_schema_rejects_is_a_config_error(bad):
    with pytest.raises(PipelineConfigError, match="target"):
        validate_target_config(_target_dest(), bad)


def test_a_destination_without_target_settings_refuses_any():
    with pytest.raises(PipelineConfigError, match="no target settings"):
        validate_target_config(_target_dest(target_schema={}), {"table": "x"})


def test_the_effective_target_defaults_to_the_connections_namespace_and_the_stream():
    assert effective_target(_target_dest(), {"schema": "dst"}, None, "orders") == ("dst", "orders")


def test_the_effective_target_falls_back_to_the_connectors_default_namespace():
    assert effective_target(_target_dest(), {}, None, "orders") == ("public", "orders")


def test_the_pipelines_target_overrides_the_stream_and_fills_an_unset_namespace():
    got = effective_target(_target_dest(), {}, {"namespace": "archive", "table": "old_orders"}, "orders")
    assert got == ("archive", "old_orders")


def test_the_effective_target_names_a_default_table_as_the_destination_writes_names():
    assert effective_target(SnowflakeDestination, {}, None, "orderLines") == ("PUBLIC", "ORDER_LINES")
    assert effective_target(SnowflakeDestination, {}, {"names": "as_source"}, "orderLines") == ("PUBLIC", "orderLines")
    # A table the pipeline names is used as typed.
    assert effective_target(SnowflakeDestination, {}, {"table": "orderLines"}, "x") == ("PUBLIC", "orderLines")


def test_a_destinations_target_options_are_checked_and_set_with_their_defaults():
    dest = SnowflakeDestination
    assert checked_target_options(dest, {"table": "t"}) == {"names": "upper_snake"}
    assert checked_target_options(dest, {"table": "t", "names": "as_source"}) == {"names": "as_source"}
    with pytest.raises(PipelineConfigError, match="snowflake target invalid"):
        checked_target_options(dest, {"table": "t", "names": "shouting"})
    assert SnowflakeDestination(target_options={"names": "as_source"}).target_options == {"names": "as_source"}
    assert SnowflakeDestination().target_options == {}


def test_column_names_are_checked_as_the_destination_writes_them():
    dest = SnowflakeDestination(target_options=checked_target_options(SnowflakeDestination, {"table": "t"}))
    with pytest.raises(PipelineConfigError, match="orderId and order_id are both ORDER_ID"):
        check_column_names(dest, ["orderId", "order_id"])
    dest = SnowflakeDestination(
        target_options=checked_target_options(SnowflakeDestination, {"table": "t", "names": "as_source"})
    )
    check_column_names(dest, ["orderId", "order_id"])


def test_a_destination_without_a_namespace_has_only_a_table():
    dest = _target_dest(namespace_key=None, default_namespace=None)
    assert effective_target(dest, {}, {"table": "t"}, "orders") == (None, "t")


def test_the_effective_namespace_is_the_override_then_the_connections_then_the_default():
    dest = _target_dest()
    assert effective_namespace(dest, {"schema": "dst"}, "archive") == "archive"
    assert effective_namespace(dest, {"schema": "dst"}, None) == "dst"
    assert effective_namespace(dest, {}, None) == "public"
    assert effective_namespace(dest, {"schema": ""}, "") == "public"


def test_a_connector_without_a_namespace_has_no_effective_one():
    dest = _target_dest(namespace_key=None, default_namespace=None)
    assert effective_namespace(dest, {"schema": "x"}, "y") is None


def _ns_source(**over):
    base = dict(name="pg", namespace_key="schema", default_namespace="public", stream_place=lambda stream: stream)
    return SimpleNamespace(**{**base, **over})


def test_the_effective_source_is_the_pipelines_namespace_else_the_connections_else_the_default():
    assert effective_source(_ns_source(), {}, {"namespace": "sales"}, "orders") == ("sales", "orders")
    assert effective_source(_ns_source(), {"schema": "src"}, None, "orders") == ("src", "orders")
    assert effective_source(_ns_source(), {}, {"cursor_column": "id"}, "orders") == ("public", "orders")


def test_a_source_without_a_namespace_reads_only_a_table():
    src = _ns_source(namespace_key=None, default_namespace=None)
    assert effective_source(src, {}, None, "orders") == (None, "orders")


def test_a_destination_with_no_known_limit_accepts_any_name():
    check_name_lengths(_target_dest(max_name_bytes=None), "n" * 500, "t" * 500)


def test_a_name_at_the_limit_is_fine():
    check_name_lengths(_target_dest(max_name_bytes=63), "n" * 63, "t" * 63)


def test_a_table_over_the_limit_is_a_config_error_naming_the_limit():
    with pytest.raises(PipelineConfigError, match=r"table.*64 bytes.*63"):
        check_name_lengths(_target_dest(max_name_bytes=63), "public", "t" * 64)


def test_a_namespace_over_the_limit_is_a_config_error():
    with pytest.raises(PipelineConfigError, match=r"public|schema|namespace"):
        check_name_lengths(_target_dest(max_name_bytes=63, namespace_label="Schema"), "n" * 64, "t")


def test_the_limit_counts_bytes_not_characters():
    # 32 two-byte characters is 64 bytes: Postgres would cut it short.
    with pytest.raises(PipelineConfigError, match="64 bytes"):
        check_name_lengths(_target_dest(max_name_bytes=63), None, "é" * 32)
    check_name_lengths(_target_dest(max_name_bytes=63), None, "é" * 31)


def test_a_destination_without_a_namespace_only_checks_the_table():
    check_name_lengths(_target_dest(max_name_bytes=63, namespace_key=None), None, "t" * 63)


def test_the_postgres_destination_declares_what_postgres_allows():
    assert PostgresDestination.max_name_bytes == 63


def test_a_character_limit_counts_characters_not_bytes():
    check_name_lengths(_target_dest(max_name_chars=128), "n" * 128, "é" * 128)
    with pytest.raises(PipelineConfigError, match=r"table.*129 characters.*128"):
        check_name_lengths(_target_dest(max_name_chars=128), None, "é" * 129)


def test_a_character_limit_counts_an_emoji_as_two_as_sql_server_does():
    with pytest.raises(PipelineConfigError, match="130 characters"):
        check_name_lengths(_target_dest(max_name_chars=128), None, "t" * 126 + "\U0001f600\U0001f600")
    check_name_lengths(_target_dest(max_name_chars=128), None, "t" * 126 + "\U0001f600")


def test_the_sql_server_destination_declares_what_sql_server_allows():
    from ferryman.connectors.destinations.azure_sql import AzureSqlDestination

    assert AzureSqlDestination.max_name_chars == 128
    assert AzureSqlDestination.max_name_bytes is None


# --- checked_read_options: a pipeline's settings on how a source reads its stream ---

from ferryman.connectors.validation import checked_read_options, make_destination, make_source  # noqa: E402


def test_read_options_are_checked_against_the_sources_read_schema():
    options = {"file_format": "csv", "csv_delimiter": "tab"}
    assert checked_read_options(AzureBlobSource, {"options": options}) == options
    assert checked_read_options(AzureBlobSource, {"cursor_column": "x"}) == {}
    assert AzureBlobSource(read_options=options).read_options == options
    assert AzureBlobSource().read_options == {}


def test_a_connector_keeps_its_own_settings_and_shares_none_with_its_class():
    first, second = AzureBlobSource(), AzureBlobSource()
    first.read_options["file_format"] = "csv"
    assert second.read_options == {} and not hasattr(AzureBlobSource, "read_options")
    one, other = SnowflakeDestination(), SnowflakeDestination()
    one.target_options["names"] = "as_source"
    assert other.target_options == {} and not hasattr(SnowflakeDestination, "target_options")


def test_a_source_and_a_destination_are_made_with_their_checked_settings():
    registry = get_registry()
    source = make_source(registry, "azureblob", {"options": {"file_format": "csv"}}, discovery_position={"from": "x"})
    assert (source.read_options, source.discovery_position) == ({"file_format": "csv"}, {"from": "x"})
    with pytest.raises(PipelineConfigError, match="takes no read options"):
        make_source(registry, "postgres", {"options": {"file_format": "csv"}})
    writes = SimpleNamespace(delete_strategy=DeleteStrategy.SOFT_DELETE, lineage_columns=["run_id"])
    run_id = uuid.uuid4()
    destination = make_destination(registry, "snowflake", {"table": "t"}, writes, run_id)
    assert destination.target_options == {"names": "upper_snake"}
    assert (destination.curated_columns, destination.run_id) == (frozenset({"_deleted_at", "_run_id"}), str(run_id))
    assert make_destination(registry, "postgres").curated_columns == frozenset()
    with pytest.raises(PipelineConfigError, match="snowflake target invalid"):
        make_destination(registry, "snowflake", {"table": "t", "names": "shouting"})


@pytest.mark.parametrize(
    "options, match",
    [
        ({"file_format": "xml"}, "file_format"),
        ({"file_format": "csv", "csv_delimiter": "custom"}, "csv_custom_delimiter"),
        ({"file_format": "csv", "csv_delimiter": "custom", "csv_custom_delimiter": "||"}, "csv_custom_delimiter"),
        ({"file_format": "csv", "delimiter": ","}, "delimiter"),
    ],
)
def test_read_options_the_schema_refuses_are_a_config_error(options, match):
    with pytest.raises(PipelineConfigError, match=match):
        checked_read_options(AzureBlobSource, {"options": options})


def test_a_source_without_read_settings_takes_no_options():
    with pytest.raises(PipelineConfigError, match="takes no read options"):
        checked_read_options(PostgresSource, {"options": {"file_format": "csv"}})


# --- a connection that is both a source and a destination ---

from ferryman.connectors.registry import get_registry  # noqa: E402
from ferryman.connectors.validation import (  # noqa: E402
    connection_cloud_needs,
    connection_schema,
    role_connectors,
    settings_for,
)

_BOTH = [n for n in get_registry().list_sources() if n in get_registry().list_destinations()]


@pytest.mark.parametrize("name", _BOTH)
def test_a_connector_s_roles_agree_on_everything_but_wording(name):
    # One connection's settings must satisfy both roles, and it signs in once for both.
    both = role_connectors(get_registry(), name, ("source", "destination"))
    connection_schema(both)  # raises when a shared property differs beyond its wording
    src, dst = both["source"], both["destination"]
    for attr in ("display_name", "cloud_database", "cloud_replaces"):
        assert getattr(src, attr) == getattr(dst, attr), attr
    assert set(connection_cloud_needs(both)) == set(src.cloud_needs) | set(dst.cloud_needs)


def test_a_both_connection_needs_what_each_role_s_cloud_sign_in_needs():
    both = role_connectors(get_registry(), "azureblob", ("source", "destination"))
    assert connection_cloud_needs(both) == {
        "azure": "As a source: The app needs the Storage Blob Data Reader role on the storage "
        "account or the container; to find new files from the change feed, on the account, "
        "or on its $blobchangefeed container too. As a destination: The app needs the Storage "
        "Blob Data Contributor role on the storage account or the container.",
    }
    one = role_connectors(get_registry(), "azureblob", ("destination",))
    assert connection_cloud_needs(one) == one["destination"].cloud_needs


def test_a_both_schema_takes_each_role_s_settings_and_says_both_wordings():
    both = role_connectors(get_registry(), "azuresql", ("source", "destination"))
    schema = connection_schema(both)
    props = schema["properties"]
    assert "page_size" in props  # the source's alone
    assert props["schema"]["description"] == (
        "As a source: Schema to read tables from. Defaults to dbo. "
        "As a destination: Schema to write tables into. Defaults to dbo."
    )
    assert list(props)[: len(both["source"].config_schema["properties"])] == list(
        both["source"].config_schema["properties"]
    )
    validate_connector_config(both["source"], {"server": "s", "database": "d", "page_size": 500}, schema)
    with pytest.raises(PipelineConfigError):
        validate_connector_config(both["source"], {"server": "s", "database": "d", "typo": 1}, schema)


def test_one_role_s_schema_is_its_connector_s():
    both = role_connectors(get_registry(), "postgres", ("destination",))
    assert connection_schema(both) is both["destination"].config_schema


def test_a_property_the_roles_disagree_on_is_refused():
    src = SimpleNamespace(name="x", config_schema={"properties": {"port": {"type": "integer"}}})
    dst = SimpleNamespace(name="x", config_schema={"properties": {"port": {"type": "string"}}})
    with pytest.raises(ValueError, match="'port' differs as a source and as a destination"):
        connection_schema({"source": src, "destination": dst})


def test_each_connector_gets_only_its_own_role_s_settings():
    registry = get_registry()
    config = {"server": "s", "database": "d", "page_size": 500}
    assert settings_for(registry.get_destination("azuresql"), config, registry) == {
        "server": "s",
        "database": "d",
    }
    assert settings_for(registry.get_source("azuresql"), config, registry) == config
    # Anything neither role declares still reaches the connector's own schema check.
    assert settings_for(registry.get_destination("azuresql"), {"typo": 1}, registry) == {"typo": 1}
    double = SimpleNamespace(name="azuresql", config_schema={})
    assert settings_for(double, config, registry) == config


def test_database_of_names_the_database_a_connection_reaches():
    from ferryman.connectors.destinations.azure_blob import AzureBlobDestination
    from ferryman.connectors.sources.postgres import PostgresSource

    pg = {"host": "db.internal", "dbname": "app", "user": "u"}
    assert database_of(PostgresSource, pg) == ("postgres", "db.internal", 5432, "app")
    # Case, spaces and a port left at its default don't make another database.
    assert database_of(PostgresDestination, {**pg, "host": " DB.Internal ", "port": 5432}) == database_of(
        PostgresSource, pg
    )
    assert database_of(PostgresDestination, {**pg, "port": 6432}) != database_of(PostgresSource, pg)
    assert database_of(AzureSqlSource, {"server": "s.database.windows.net", "database": "dw"}) == (
        "azuresql",
        "s.database.windows.net",
        1433,
        "dw",
    )
    assert database_of(AzureBlobDestination, {"account": "lake", "container": "a"}) == ("azureblob", "lake")


def test_an_exact_database_of_keeps_the_database_name_as_given():
    # Telling whether an edit moves a pipeline: Postgres's database names are case- and
    # space-sensitive, and only the host is folded.
    pg = {"host": " DB.Internal ", "dbname": "Sales"}
    assert database_of(PostgresDestination, pg, exact=True) == ("postgres", "db.internal", 5432, "Sales")
    assert database_of(PostgresDestination, {**pg, "dbname": "Sales "}, exact=True) != database_of(
        PostgresDestination, pg, exact=True
    )


def test_a_connector_without_database_settings_is_only_ever_itself():
    assert database_of(SimpleNamespace(name="x", database_settings={}), {"host": "h"}) is None


def test_a_column_over_the_destinations_limit_is_a_config_error_naming_it():
    # Postgres cut the name when it made the table and stored the column's values as NULL (#324).
    long = "customer_shipping_address_line_two_as_entered_by_the_customer_at_checkout"
    with pytest.raises(PipelineConfigError, match=r"column name 'customer_shipping_address_line…' is 73 bytes.*63"):
        check_column_names(_target_dest(max_name_bytes=63), ["id", long])
    check_column_names(_target_dest(max_name_bytes=63), ["id", "c" * 63])
    check_column_names(_target_dest(max_name_bytes=None), ["id", long])


def test_a_column_is_counted_as_its_destination_counts_names():
    with pytest.raises(PipelineConfigError, match="129 characters"):
        check_column_names(_target_dest(max_name_bytes=None, max_name_chars=128), ["c" * 129])
    check_column_names(_target_dest(max_name_bytes=None, max_name_chars=128), ["é" * 128])


@pytest.mark.parametrize(
    ("lineage", "column", "refused"),
    [
        ([], "_run_id", False),
        (["run_id"], "_run_id", True),
        (["first_seen_at"], "_first_seen_at", True),
        ([], "_extracted_at", True),
        ([], "_deleted_at", True),
    ],
)
def test_pre_flight_refuses_a_source_column_named_as_a_column_ferryman_writes(lineage, column, refused):
    # Review of #453: on Postgres, SQL Server and Delta this was found only when the first run
    # prepared the table. A lineage name only while the pipeline writes it (#451); _extracted_at
    # and _deleted_at always (#450).
    dest = PostgresDestination(
        curated_columns=curated_columns(SimpleNamespace(delete_strategy=DeleteStrategy.IGNORE, lineage_columns=lineage))
    )
    if refused:
        with pytest.raises(PipelineConfigError, match=column):
            check_column_names(dest, ["id", column])
    else:
        check_column_names(dest, ["id", column])


def test_pre_flight_compares_ferrymans_column_names_as_the_database_does():
    # Review of #453: on SQL Server's case-blind collation a source's _RUN_ID is the lineage column.
    from ferryman.connectors.destinations.azure_sql import AzureSqlDestination

    dest = AzureSqlDestination(
        curated_columns=curated_columns(
            SimpleNamespace(delete_strategy=DeleteStrategy.IGNORE, lineage_columns=["run_id"])
        )
    )
    with pytest.raises(PipelineConfigError, match="_RUN_ID"):
        check_column_names(dest, ["id", "_RUN_ID"])
    postgres = PostgresDestination(
        curated_columns=curated_columns(
            SimpleNamespace(delete_strategy=DeleteStrategy.IGNORE, lineage_columns=["run_id"])
        )
    )
    check_column_names(postgres, ["id", "_RUN_ID"])


@pytest.mark.parametrize("connector", CONNECTORS)
def test_config_schema_sizes_a_field_only_in_the_two_ways_the_form_knows(connector):
    props = connector.config_schema["properties"]
    assert {p["x-width"] for p in props.values() if "x-width" in p} <= {"short", "full"}
    # A port is five digits: beside a host name it takes only that much of the row.
    assert all(p.get("x-width") == "short" for k, p in props.items() if k == "port")
    # A secret pasted whole (a SAS, an account key, a PEM key) gets the row to itself; a password doesn't.
    long_secrets = {"sas_token", "key", "private_key"}
    assert all(props[k].get("x-width") == "full" for k in long_secrets & props.keys())
    assert all(p.get("x-width") != "full" for k, p in props.items() if k not in long_secrets)


@pytest.mark.parametrize("connector", CONNECTORS)
def test_config_schema_asks_for_lines_only_of_a_pem_key(connector):
    props = connector.config_schema["properties"]
    assert [k for k, p in props.items() if p.get("x-multiline")] == [k for k in props if k == "private_key"]
    assert all(p.get("x-secret") and p["type"] == "string" for p in props.values() if p.get("x-multiline"))


@pytest.mark.parametrize("connector", CONNECTORS)
def test_config_schema_help_says_more_than_its_title(connector):
    # Help under a field is for what its name doesn't say: "Name of the database to connect to"
    # under "Database" only pushed the next row down.
    props = connector.config_schema["properties"]
    said = {
        "Server port.",
        "Name of the database",
        "Username for authentication",
        "ODBC driver name",
        "Password for the",
    }
    assert not [k for k, p in props.items() if any(s in p.get("description", "") for s in said)]


@pytest.mark.parametrize(
    "rule", [{"type": "string", "maxLength": 3}, {"type": "integer"}, {"enum": ["a"]}, {"pattern": "^x$"}]
)
def test_a_config_problem_never_holds_the_value(rule):
    # The error is stored with the run as a traceback, which prints its cause and its context too.
    connector = _connector({"type": "object", "properties": {"password": rule}})
    # Named here: a traceback prints the line that called.
    config = {"password": "hunter2-secret"}
    try:
        validate_connector_config(connector, config)
    except PipelineConfigError:
        told = traceback.format_exc()
    assert "fake config invalid" in told and "at password" in told
    assert "hunter2" not in told
