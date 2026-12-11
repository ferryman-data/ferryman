import pytest

from ferryman.cli.bodies import BodyError, Lookups, MissingVariable, connection_body, pipeline_body, secrets_of
from ferryman.cli.files import Document

LOOKUPS = Lookups(
    teams={"Operations": "team-2", "Analysts": "team-1"},
    credentials={"entra": "cred-1"},
    stores={"Prod vault": "0a0b0c0d-1111-2222-3333-444455556666"},
    connections={"crm": "conn-1", "warehouse": "conn-2"},
)
WAREHOUSE = Document(
    "Connection",
    "warehouse",
    {
        "roles": ["destination"],
        "connector": "postgres",
        "config": {"host": "db", "dbname": "dw", "user": "loader", "password": {"env": "WH_PASSWORD"}},
        "access_teams": ["Analysts", "Operations"],
        "max_concurrent_runs": 4,
    },
)
ORDERS = Document(
    "Pipeline",
    "orders",
    {
        "source": "crm",
        "destination": "warehouse",
        "stream": "orders",
        "read_strategy": "FULL_LOAD",
        "write_mode": "MERGE",
        "delete_strategy": "IGNORE",
        "primary_key_columns": ["id"],
        "schedule_type": "MANUAL",
    },
)


def test_a_connection_s_secrets_are_its_settings_that_name_a_variable():
    assert secrets_of(WAREHOUSE) == {"password": "WH_PASSWORD"}
    assert secrets_of(ORDERS) == {}


def test_a_new_connection_s_body_is_the_create_body_with_ids_and_the_secret_read():
    assert connection_body(WAREHOUSE, LOOKUPS, {"WH_PASSWORD": "hunter2"}) == {
        "name": "warehouse",
        "roles": ["destination"],
        "connector": "postgres",
        "config": {"host": "db", "dbname": "dw", "user": "loader", "password": "hunter2"},
        "access_teams": ["team-1", "team-2"],
        "cloud_credential_id": None,
        "max_concurrent_runs": 4,
    }


def test_what_a_document_leaves_out_is_sent_as_none_so_an_edit_clears_it():
    spec = {k: v for k, v in WAREHOUSE.spec.items() if k not in ("access_teams", "max_concurrent_runs")}
    body = connection_body(Document("Connection", "warehouse", spec), LOOKUPS, {"WH_PASSWORD": "x"})
    assert (body["access_teams"], body["max_concurrent_runs"], body["cloud_credential_id"]) == (None, None, None)


def test_a_cloud_credential_is_sent_by_its_id():
    spec = {**WAREHOUSE.spec, "config": {"host": "db", "dbname": "dw", "user": "u"}, "cloud_credential": "entra"}
    assert connection_body(Document("Connection", "w", spec), LOOKUPS, {})["cloud_credential_id"] == "cred-1"


def test_a_secret_that_is_kept_is_the_stored_reference_and_its_variable_is_not_read():
    stored = {"host": "db", "password": "kv:abc"}
    body = connection_body(WAREHOUSE, LOOKUPS, {}, stored=stored, send=set())
    assert body["config"]["password"] == "kv:abc"


def test_a_secret_that_is_sent_again_is_read_from_its_variable():
    body = connection_body(WAREHOUSE, LOOKUPS, {"WH_PASSWORD": "new"}, stored={"password": "kv:abc"}, send={"password"})
    assert body["config"]["password"] == "new"


@pytest.mark.parametrize("environ", [{}, {"WH_PASSWORD": ""}])
def test_a_variable_that_is_not_set_is_named(environ):
    with pytest.raises(MissingVariable) as refused:
        connection_body(WAREHOUSE, LOOKUPS, environ)
    assert str(refused.value) == "WH_PASSWORD is not set"


@pytest.mark.parametrize(
    "over, said",
    [
        ({"access_teams": ["Nobody"]}, "there is no team named Nobody"),
        ({"cloud_credential": "aws"}, "there is no cloud credential named aws that this key may give a connection"),
    ],
)
def test_a_name_nothing_has_is_said(over, said):
    with pytest.raises(BodyError) as refused:
        connection_body(Document("Connection", "w", {**WAREHOUSE.spec, **over}), LOOKUPS, {"WH_PASSWORD": "x"})
    assert str(refused.value) == said
    assert not isinstance(refused.value, MissingVariable)


def test_a_pipeline_s_body_is_the_create_body_with_its_connections_ids():
    assert pipeline_body(ORDERS, LOOKUPS) == {
        "name": "orders",
        "source_connection_id": "conn-1",
        "destination_connection_id": "conn-2",
        "stream": "orders",
        "read_strategy": "FULL_LOAD",
        "write_mode": "MERGE",
        "delete_strategy": "IGNORE",
        "primary_key_columns": ["id"],
        "schedule_type": "MANUAL",
    }


def test_a_pipeline_on_a_connection_with_no_id_is_said():
    with pytest.raises(BodyError) as refused:
        pipeline_body(Document("Pipeline", "p", {**ORDERS.spec, "source": "lake"}), LOOKUPS)
    assert str(refused.value) == "its source, lake, is not a connection in the deployment"


def test_a_secret_the_document_no_longer_has_is_sent_empty_so_the_edit_drops_it():
    # Left out of an edit, a stored secret is kept (connections._edited): empty is how it goes.
    spec = {**WAREHOUSE.spec, "config": {"host": "db", "dbname": "dw", "user": "loader"}}
    body = connection_body(
        Document("Connection", "warehouse", spec),
        LOOKUPS,
        {},
        stored={"password": "kv:abc"},
        send=set(),
        drop={"password"},
    )
    assert body["config"] == {"host": "db", "dbname": "dw", "user": "loader", "password": ""}


def test_a_target_setting_written_as_null_is_not_sent():
    spec = {**ORDERS.spec, "target_config": {"namespace": None, "table": "orders_copy"}}
    assert pipeline_body(Document("Pipeline", "orders", spec), LOOKUPS)["target_config"] == {"table": "orders_copy"}
    spec = {**ORDERS.spec, "target_config": {"namespace": None, "table": None}}
    assert pipeline_body(Document("Pipeline", "orders", spec), LOOKUPS)["target_config"] is None


def test_a_read_setting_written_as_null_is_not_sent():
    spec = {**ORDERS.spec, "read_config": {"namespace": None, "columns": ["id"]}}
    assert pipeline_body(Document("Pipeline", "orders", spec), LOOKUPS)["read_config"] == {"columns": ["id"]}


def _in_store(store: str = "Prod vault") -> Document:
    config = {**WAREHOUSE.spec["config"], "password": {"store": store, "secret": "warehouse-password"}}
    return Document("Connection", "warehouse", {**WAREHOUSE.spec, "config": config})


def test_a_secret_named_in_a_store_is_sent_as_its_reference_and_reads_no_variable():
    assert secrets_of(_in_store()) == {}
    for stored in (None, {"password": "kv:abc"}):
        body = connection_body(_in_store(), LOOKUPS, {}, stored=stored)
        assert body["config"]["password"] == "store:0a0b0c0d111122223333444455556666/warehouse-password"


def test_a_store_the_key_may_not_name_is_an_error():
    with pytest.raises(BodyError) as refused:
        connection_body(_in_store("Other vault"), LOOKUPS, {})
    assert str(refused.value) == "there is no secret store named Other vault that this key may name a secret in"
