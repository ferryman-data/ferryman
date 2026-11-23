import uuid

import psycopg2
import pytest

from ferryman.connectors.base import AccessCheck, BaseDestination, BaseSource
from ferryman.connectors.destinations.postgres import PostgresDestination
from ferryman.connectors.sources.postgres import PostgresSource

# What a connection's credentials may do, asked of the database and never tried (#288): a check
# reads the catalog and the database's own privilege functions, and creates nothing.


def _admin(pg_config, *statements):
    conn = psycopg2.connect(**pg_config)
    conn.autocommit = True
    with conn.cursor() as cur:
        for statement in statements:
            cur.execute(statement)
    conn.close()


def _catalog(pg_config):
    # Every schema and relation there is: the same before and after a check.
    conn = psycopg2.connect(**pg_config)
    with conn.cursor() as cur:
        cur.execute(
            "SELECT n.nspname, c.relname, c.relkind FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace "
            "WHERE n.nspname NOT LIKE 'pg\\_%' AND n.nspname <> 'information_schema' ORDER BY 1, 2"
        )
        relations = cur.fetchall()
        cur.execute("SELECT nspname FROM pg_namespace ORDER BY 1")
        schemas = cur.fetchall()
    conn.close()
    return relations, schemas


@pytest.fixture
def role(pg_config):
    # A user with nothing but the right to connect.
    name = f"r_{uuid.uuid4().hex[:10]}"
    _admin(pg_config, f"CREATE ROLE {name} LOGIN PASSWORD 'pw'")
    return name


def _as(pg_config, role, **settings):
    return {**pg_config, "user": role, "password": "pw", **settings}


def _checks(connector, config):
    connector.connect(config)
    try:
        return connector.access_checks()
    finally:
        connector.close()


def _by_outcome(checks):
    return [(c.outcome, c.check) for c in checks]


def test_a_connector_that_asks_nothing_answers_nothing():
    assert BaseSource.access_checks(object()) == []
    assert BaseDestination.access_checks(object()) == []


def test_a_source_that_may_read_its_schemas_tables_passes(pg_config, role):
    _admin(
        pg_config,
        "CREATE SCHEMA src",
        "CREATE TABLE src.orders (id int PRIMARY KEY)",
        "CREATE TABLE src.users (id int PRIMARY KEY)",
        f"GRANT USAGE ON SCHEMA src TO {role}",
        f"GRANT SELECT ON ALL TABLES IN SCHEMA src TO {role}",
    )

    checks = _checks(PostgresSource(), _as(pg_config, role, schema="src"))

    assert _by_outcome(checks) == [("passed", "May use schema src"), ("passed", "May read the tables in schema src")]


def test_a_source_without_usage_of_its_schema_fails_with_the_grant(pg_config, role):
    _admin(pg_config, "CREATE SCHEMA src", "CREATE TABLE src.orders (id int PRIMARY KEY)")

    checks = _checks(PostgresSource(), _as(pg_config, role, schema="src"))

    usage = checks[0]
    assert (usage.outcome, usage.check) == ("failed", "May use schema src")
    assert usage.detail == f"{role} has no USAGE on schema src."
    assert usage.fix == f'GRANT USAGE ON SCHEMA "src" TO "{role}";'
    # What it may read there can't be asked without it.
    assert _by_outcome(checks[1:]) == [("not_checked", "May read the tables in schema src")]


def test_a_source_that_may_read_no_table_fails_and_one_that_may_read_some_says_how_many(pg_config, role):
    _admin(
        pg_config,
        "CREATE SCHEMA src",
        "CREATE TABLE src.orders (id int PRIMARY KEY)",
        "CREATE TABLE src.users (id int PRIMARY KEY)",
        f"GRANT USAGE ON SCHEMA src TO {role}",
    )

    none = _checks(PostgresSource(), _as(pg_config, role, schema="src"))[1]
    assert (none.outcome, none.detail) == ("failed", f"{role} may read none of the 2 tables in schema src.")
    assert none.fix == f'GRANT SELECT ON ALL TABLES IN SCHEMA "src" TO "{role}";'

    _admin(pg_config, f"GRANT SELECT ON src.orders TO {role}")
    some = _checks(PostgresSource(), _as(pg_config, role, schema="src"))[1]
    assert (some.outcome, some.detail) == ("passed", "1 of the 2 tables in schema src.")


def test_a_source_granted_only_some_columns_of_a_table_may_read_it(pg_config, role):
    # A pipeline can copy the columns it is granted: which ones it picks is the pipeline's check
    # (Copilot's second review of #485).
    _admin(
        pg_config,
        "CREATE SCHEMA src",
        "CREATE TABLE src.orders (id int PRIMARY KEY, name text, secret text)",
        f"GRANT USAGE ON SCHEMA src TO {role}",
        f"GRANT SELECT (id, name) ON src.orders TO {role}",
    )

    checks = _checks(PostgresSource(), _as(pg_config, role, schema="src"))

    assert [c.outcome for c in checks] == ["passed", "passed"]


def test_a_source_whose_schema_has_no_tables_yet_is_not_checked_for_reading(pg_config, role):
    _admin(pg_config, "CREATE SCHEMA src", f"GRANT USAGE ON SCHEMA src TO {role}")

    checks = _checks(PostgresSource(), _as(pg_config, role, schema="src"))

    assert _by_outcome(checks) == [
        ("passed", "May use schema src"),
        ("not_checked", "May read the tables in schema src"),
    ]
    assert checks[1].detail == "Schema src has no tables yet."


def test_a_schema_that_does_not_exist_fails(pg_config, role):
    for connector in (PostgresSource(), PostgresDestination()):
        checks = _checks(connector, _as(pg_config, role, schema="nowhere"))

        assert (checks[0].outcome, checks[0].detail) == ("failed", "Schema nowhere does not exist in this database.")


@pytest.mark.parametrize("connector", [PostgresSource, PostgresDestination])
def test_a_connection_with_no_schema_set_says_what_it_could_not_ask(connector, pg_config, role):
    config = _as(pg_config, role)
    config.pop("schema", None)

    checks = _checks(connector(), config)

    assert [c.outcome for c in checks] == ["not_checked"]
    assert checks[0].detail == "No schema is set: what it may do in one is checked when a pipeline names it."


def test_a_destination_that_may_create_tables_in_its_schema_passes(pg_config, role):
    _admin(pg_config, "CREATE SCHEMA dst", f"GRANT USAGE, CREATE ON SCHEMA dst TO {role}")

    checks = _checks(PostgresDestination(), _as(pg_config, role, schema="dst"))

    assert _by_outcome(checks) == [("passed", "May use schema dst"), ("passed", "May create tables in schema dst")]


def test_a_destination_that_may_not_create_tables_fails_with_the_grant(pg_config, role):
    _admin(pg_config, "CREATE SCHEMA dst", f"GRANT USAGE ON SCHEMA dst TO {role}")

    checks = _checks(PostgresDestination(), _as(pg_config, role, schema="dst"))

    create = checks[1]
    assert (create.outcome, create.check) == ("failed", "May create tables in schema dst")
    assert create.detail == f"{role} has no CREATE on schema dst."
    assert create.fix == f'GRANT CREATE ON SCHEMA "dst" TO "{role}";'


def test_a_name_that_needs_quoting_is_quoted_in_the_fix(pg_config, role):
    _admin(pg_config, 'CREATE SCHEMA "Sales ""EU"""')

    checks = _checks(PostgresDestination(), _as(pg_config, role, schema='Sales "EU"'))

    assert checks[0].fix == f'GRANT USAGE ON SCHEMA "Sales ""EU""" TO "{role}";'


def test_a_check_creates_nothing_and_leaves_no_transaction_open(pg_config, role):
    _admin(pg_config, "CREATE SCHEMA src", "CREATE SCHEMA dst", "CREATE TABLE src.orders (id int PRIMARY KEY)")
    before = _catalog(pg_config)

    for connector, schema in (
        (PostgresSource(), "src"),
        (PostgresDestination(), "dst"),
        (PostgresDestination(), "nowhere"),
    ):
        connector.connect(_as(pg_config, role, schema=schema))
        connector.access_checks()
        assert connector._conn.get_transaction_status() == psycopg2.extensions.TRANSACTION_STATUS_IDLE
        connector.close()

    assert _catalog(pg_config) == before


def test_an_access_check_is_what_it_says():
    check = AccessCheck(check="May use schema src", outcome="passed")
    assert (check.detail, check.fix) == (None, None)


# --- connectors whose database can't be asked without changing it ---


def test_snowflake_says_it_did_not_check_the_right_to_create_tables():
    # Its connect already refuses a database or warehouse the role may not use. What the role may
    # create is not asked: not verified against a real account yet, and never tried by writing.
    from ferryman.connectors.destinations.snowflake import SnowflakeDestination

    (check,) = SnowflakeDestination().access_checks()

    assert (check.outcome, check.check) == ("not_checked", "May create tables in its schema")
    assert check.detail == (
        "Ferryman does not ask Snowflake what a role may create. Its first run says so if it may not."
    )


def test_a_delta_destination_says_the_right_to_write_cannot_be_asked():
    from ferryman.connectors.destinations.azure_blob import AzureBlobDestination

    (check,) = AzureBlobDestination().access_checks()

    assert (check.outcome, check.check) == ("not_checked", "May write to the container")
    assert check.detail == "Storage can't be asked whether a credential may write without writing."


def test_blob_storage_and_cosmos_sources_are_checked_by_connecting():
    # Their connect reads the container, or the database: there is nothing more to ask.
    from ferryman.connectors.sources.azure_blob import AzureBlobSource
    from ferryman.connectors.sources.azure_cosmos import AzureCosmosSource

    assert AzureBlobSource().access_checks() == []
    assert AzureCosmosSource().access_checks() == []
