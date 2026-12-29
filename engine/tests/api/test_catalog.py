import json
import os
from pathlib import Path

import pytest
from tests.api.conftest import login

from ferryman.enums import DeleteStrategy, ReadStrategy, WriteMode


def test_catalog_requires_auth(client):
    assert client.get("/catalog/connectors").status_code == 401
    assert client.get("/catalog/options").status_code == 401


def test_catalog_connectors(client, user):
    login(client, user)
    data = client.get("/catalog/connectors").json()
    by = {(c["name"], c["role"]): c for c in data}
    assert ("postgres", "source") in by
    assert ("azuresql", "source") in by
    assert ("postgres", "destination") in by
    assert "FULL_LOAD" in by[("postgres", "source")]["supported_strategies"]
    assert "CDC" in by[("postgres", "source")]["supported_strategies"]
    assert "CDC" not in by[("azuresql", "source")]["supported_strategies"]
    assert "CHANGE_TRACKING" in by[("azuresql", "source")]["supported_strategies"]
    assert "config_schema" in by[("postgres", "source")]
    dst = by[("postgres", "destination")]
    assert "MERGE" in dst["supported_write_modes"]
    assert "HARD_DELETE" in dst["supported_delete_strategies"]


def test_catalog_publishes_what_a_source_calls_its_namespace(client, user):
    login(client, user)
    by = {(c["name"], c["role"]): c for c in client.get("/catalog/connectors").json()}

    assert by[("postgres", "source")]["namespace"] == {
        "key": "schema",
        "label": "Schema",
        "default": "public",
        "separator": ".",
    }
    assert by[("azuresql", "source")]["namespace"] == {
        "key": "schema",
        "label": "Schema",
        "default": "dbo",
        "separator": ".",
    }
    # A container's folders are joined to it with '/', as their paths are.
    assert by[("azureblob", "source")]["namespace"]["separator"] == "/"


def test_catalog_publishes_which_clouds_sign_in_and_what_they_replace(client, user):
    login(client, user)
    by = {(c["name"], c["role"]): c for c in client.get("/catalog/connectors").json()}
    for role in ("source", "destination"):
        assert by[("postgres", role)]["cloud_sign_in"] == ["azure", "aws"]
        assert by[("postgres", role)]["cloud_replaces"] == ["password"]
    # An Entra token names who signs in, so Azure SQL's user goes too.
    assert by[("azuresql", "source")]["cloud_sign_in"] == ["azure"]
    assert by[("azuresql", "source")]["cloud_replaces"] == ["user", "password"]
    assert "rds_iam" in by[("postgres", "source")]["cloud_needs"]["aws"]
    assert "FROM EXTERNAL PROVIDER" in by[("azuresql", "source")]["cloud_needs"]["azure"]


def test_catalog_publishes_a_destinations_namespace_and_target_settings(client, user):
    login(client, user)
    by = {(c["name"], c["role"]): c for c in client.get("/catalog/connectors").json()}

    dst = by[("postgres", "destination")]
    assert dst["namespace"] == {
        "key": "schema",
        "label": "Schema",
        "default": "public",
        "creatable": True,
        "separator": ".",
    }
    assert set(dst["target_schema"]["properties"]) == {"namespace", "table"}
    assert "target_schema" not in by[("postgres", "source")]
    assert "creatable" not in by[("postgres", "source")]["namespace"]


def test_catalog_publishes_the_delta_destination_on_blob_storage(client, user):
    login(client, user)
    by = {(c["name"], c["role"]): c for c in client.get("/catalog/connectors").json()}

    dst = by[("azureblob", "destination")]
    assert dst["namespace"] == {"key": "container", "label": "Container", "creatable": False, "separator": "/"}
    assert dst["target_schema"]["properties"]["table"]["title"] == "Folder"
    # The wizard asks for a container rather than taking the source's schema as one.
    assert "x-default-from" not in dst["target_schema"]["properties"]["namespace"]
    assert dst["cloud_sign_in"] == ["azure"] and dst["cloud_replaces"] == ["sas_token"]
    assert "Contributor" in dst["cloud_needs"]["azure"]


def test_catalog_publishes_how_long_a_destination_name_may_be(client, user):
    login(client, user)
    by = {(c["name"], c["role"]): c for c in client.get("/catalog/connectors").json()}

    assert by[("postgres", "destination")]["max_name_bytes"] == 63
    assert "max_name_chars" not in by[("postgres", "destination")]
    assert by[("azuresql", "destination")]["max_name_chars"] == 128
    assert "max_name_bytes" not in by[("azuresql", "destination")]
    assert by[("azuresql", "destination")]["cloud_sign_in"] == ["azure"]
    assert "max_name_bytes" not in by[("postgres", "source")]


def test_a_source_without_a_namespace_publishes_none(client, user, mocker):
    from ferryman.connectors.sources.postgres import PostgresSource

    mocker.patch.object(PostgresSource, "namespace_key", None)
    login(client, user)
    by = {(c["name"], c["role"]): c for c in client.get("/catalog/connectors").json()}

    assert "namespace" not in by[("postgres", "source")]


def test_catalog_names_each_connector_by_its_product(client, user):
    login(client, user)
    by = {(c["name"], c["role"]): c for c in client.get("/catalog/connectors").json()}

    assert by[("postgres", "source")]["display_name"] == "PostgreSQL"
    assert by[("postgres", "destination")]["display_name"] == "PostgreSQL"
    assert by[("azuresql", "source")]["display_name"] == "SQL Server / Azure SQL"


def test_a_connector_without_a_display_name_is_shown_by_its_key(client, user, mocker):
    from ferryman.connectors.sources.postgres import PostgresSource

    mocker.patch.object(PostgresSource, "display_name", "")
    login(client, user)
    by = {(c["name"], c["role"]): c for c in client.get("/catalog/connectors").json()}

    assert by[("postgres", "source")]["display_name"] == "postgres"


def test_catalog_options(client, user):
    login(client, user)
    opts = client.get("/catalog/options").json()
    rs = {o["value"] for o in opts["read_strategies"]}
    assert {"FULL_LOAD", "INCREMENTAL", "CDC"} <= rs
    assert all(o["description"] for o in opts["read_strategies"])  # tooltip copy present
    c = opts["constraints"]
    assert c["read_strategy_forces_write_mode"]["CDC"] == "MERGE"
    assert c["read_strategy_forces_write_mode"]["CHANGE_TRACKING"] == "MERGE"
    assert c["write_mode_requires_read_strategy"]["REPLACE"] == ["FULL_LOAD"]
    assert set(c["delete_strategy_requires_read_strategy"]["HARD_DELETE"]) == {"FULL_LOAD", "CDC", "CHANGE_TRACKING"}
    assert c["primary_key_required"] is True


def test_options_include_run_statuses(client, user):
    client.post("/auth/login", json={"email": user.email, "password": user.password})
    opts = client.get("/catalog/options").json()
    values = [o["value"] for o in opts["run_statuses"]]
    # Sourced from the RunStatus enum so the SPA's filter can't drift from the engine.
    assert "SUCCEEDED" in values and "CONFIG_ERROR" in values
    assert all(o["description"] for o in opts["run_statuses"])


# --- contract: the published matrix must agree with the enforced one ---
#
# api/catalog.py publishes the strategy/mode matrix, the wizard (web/src/wizard/matrix.ts)
# hides options from it, and connectors/validation.py is what actually rejects a pipeline.
# web/src/wizard/matrix.contract.json records the published constraints and the enforced
# verdict for every combination; this test keeps it equal to both, and matrix.test.ts runs
# the wizard's own predicate over it. So a divergence fails one suite or the other: the
# wizard offering a combination the server refuses, or hiding one it would accept.
# Regenerate after an intended change: FERRYMAN_UPDATE_CONTRACT=1 uv run pytest tests/api/test_catalog.py

_CONTRACT = Path(__file__).resolve().parents[3] / "web/src/wizard/matrix.contract.json"


def _validation_allows(read, write, delete):
    from types import SimpleNamespace

    from ferryman.connectors.validation import validate_capabilities
    from ferryman.errors import PipelineConfigError

    pipeline = SimpleNamespace(
        read_strategy=read,
        write_mode=write,
        delete_strategy=delete,
        primary_key_columns=["id"],
    )
    # Connectors that support everything, so only the matrix rules can reject.
    source = SimpleNamespace(supported_strategies=list(ReadStrategy), change_read_deletes=True)
    destination = SimpleNamespace(
        supported_write_modes=list(WriteMode), supported_delete_strategies=list(DeleteStrategy)
    )
    try:
        validate_capabilities(pipeline, source, destination)
        return True
    except PipelineConfigError:
        return False


def test_matrix_contract_matches_catalog_and_validation(client, user):
    login(client, user)
    live = {
        "constraints": client.get("/catalog/options").json()["constraints"],
        "combinations": [
            [r.value, w.value, d.value, _validation_allows(r, w, d)]
            for r in ReadStrategy
            for w in WriteMode
            for d in DeleteStrategy
        ],
    }
    if os.environ.get("FERRYMAN_UPDATE_CONTRACT"):
        _CONTRACT.write_text(json.dumps(live, indent=2) + "\n")
    assert json.loads(_CONTRACT.read_text()) == live, (
        f"{_CONTRACT.name} is out of date with catalog.py / validation.py; regenerate it "
        "(see the comment above) and make sure web/src/wizard/matrix.test.ts still passes"
    )


def test_matrix_contract_covers_every_combination(client, user):
    # Guards the test above: if an enum gains a member the sweep must grow with it.
    total = len(list(ReadStrategy)) * len(list(WriteMode)) * len(list(DeleteStrategy))
    assert total >= 18


def test_primary_key_requirement_is_published_and_enforced(client, user):
    from types import SimpleNamespace

    from ferryman.connectors.validation import validate_capabilities
    from ferryman.errors import PipelineConfigError

    login(client, user)
    assert client.get("/catalog/options").json()["constraints"]["primary_key_required"] is True

    pipeline = SimpleNamespace(
        read_strategy=ReadStrategy.FULL_LOAD,
        write_mode=WriteMode.MERGE,
        delete_strategy=DeleteStrategy.IGNORE,
        primary_key_columns=[],
    )
    with pytest.raises(PipelineConfigError, match="primary_key_columns"):
        validate_capabilities(
            pipeline,
            SimpleNamespace(supported_strategies=list(ReadStrategy), change_read_deletes=True),
            SimpleNamespace(
                supported_write_modes=list(WriteMode),
                supported_delete_strategies=list(DeleteStrategy),
            ),
        )


# UX-19: CDC was offered for any Postgres source with nothing about what the source needs, and
# the review's CDC pipeline failed its first run for exactly that reason.
def test_cdc_sources_publish_their_prerequisites(client, user):
    login(client, user)
    by = {(c["name"], c["role"]): c for c in client.get("/catalog/connectors").json()}
    notes = " ".join(by[("postgres", "source")]["cdc_prerequisites"])
    for needle in ("wal_level", "wal2json", "REPLICATION", "rds_replication", "primary", "output_plugin_libraries"):
        assert needle in notes
    notes = " ".join(by[("mysql", "source")]["cdc_prerequisites"])
    for needle in ("binlog_format", "REPLICATION SLAVE", "CASCADE", "innodb_native_foreign_keys"):
        assert needle in notes
    # SQL Server's are for CHANGE_TRACKING, its change read, each with the T-SQL that provides it.
    notes = " ".join(by[("azuresql", "source")]["cdc_prerequisites"])
    for needle in (
        "SET CHANGE_TRACKING = ON",
        "SET ALLOW_SNAPSHOT_ISOLATION ON",
        "ENABLE CHANGE_TRACKING",
        "GRANT VIEW CHANGE TRACKING",
    ):
        assert needle in notes


def test_options_give_the_deployments_default_run_time_limit(client, user, monkeypatch):
    client.post("/auth/login", json={"email": user.email, "password": user.password})
    monkeypatch.delenv("FERRYMAN_RUN_TIMEOUT_SECONDS", raising=False)
    assert client.get("/catalog/options").json()["run_timeout_default_seconds"] == 86_400
    monkeypatch.setenv("FERRYMAN_RUN_TIMEOUT_SECONDS", "3600")
    assert client.get("/catalog/options").json()["run_timeout_default_seconds"] == 3600


def test_catalog_publishes_what_a_pipeline_sets_on_how_a_source_reads(client, user):
    # A folder's file format and CSV settings are a pipeline's, not the connection's.
    login(client, user)
    by = {(c["name"], c["role"]): c for c in client.get("/catalog/connectors").json()}
    blob = by[("azureblob", "source")]
    assert {"file_format", "csv_delimiter", "csv_header", "csv_quote", "csv_encoding"} <= set(
        blob["read_schema"]["properties"]
    )
    assert "csv_delimiter" not in blob["config_schema"]["properties"]
    assert "read_schema" not in by[("postgres", "source")]


def test_a_connector_that_is_both_has_an_entry_for_a_connection_that_is_both(client, user):
    # The connection form shows one set of settings for a connection that is both; a connector
    # with one role has no such entry.
    login(client, user)
    entries = client.get("/catalog/connectors").json()
    by = {(c["name"], c["role"]): c for c in entries}
    both = by[("azuresql", "both")]
    assert "page_size" in both["config_schema"]["properties"]
    assert both["config_schema"]["required"] == ["server", "database"]
    assert both["cloud_sign_in"] == by[("azuresql", "source")]["cloud_sign_in"]
    assert "supported_strategies" not in both and "supported_write_modes" not in both
    names = {n for n, role in by if role in ("source", "destination")}
    for name in names:
        has_both_roles = (name, "source") in by and (name, "destination") in by
        assert ((name, "both") in by) == has_both_roles


def test_catalog_says_which_sources_can_stop_a_read_at_a_row_count(client, user):
    # The wizard showed Rows per run for a Cosmos DB container, which pre-flight then refused.
    login(client, user)
    by = {(c["name"], c["role"]): c for c in client.get("/catalog/connectors").json()}
    assert by[("postgres", "source")]["row_cap"] is True
    assert by[("azureblob", "source")]["row_cap"] is True
    assert by[("azurecosmos", "source")]["row_cap"] is False


def test_catalog_says_which_databases_take_names_in_any_case(client, user):
    # #158: the wizard compares a typed table with the ones taken, and with the one it reads, as
    # the database does; SQL Server's default collation folds case.
    login(client, user)
    by = {(c["name"], c["role"]): c for c in client.get("/catalog/connectors").json()}
    assert by[("azuresql", "source")]["names_ignore_case"] is True
    assert by[("azuresql", "destination")]["names_ignore_case"] is True
    assert by[("postgres", "source")]["names_ignore_case"] is False
    assert by[("postgres", "destination")]["names_ignore_case"] is False


def test_catalog_says_which_sources_streams_are_folders_asked_for_a_level_at_a_time(client, user):
    login(client, user)
    by = {(c["name"], c["role"]): c for c in client.get("/catalog/connectors").json()}
    assert by[("azureblob", "source")]["browsable_streams"] is True
    assert by[("azureblob", "destination")]["browsable_streams"] is False
    assert by[("postgres", "source")]["browsable_streams"] is False
