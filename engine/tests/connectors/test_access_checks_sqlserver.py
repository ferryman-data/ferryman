import uuid

import pytest

from ferryman.connectors.destinations.azure_sql import AzureSqlDestination
from ferryman.connectors.sources.azure_sql import AzureSqlSource

pyodbc = pytest.importorskip("pyodbc")

# What a SQL Server connection's credentials may do (#288), asked with HAS_PERMS_BY_NAME and the
# catalog, never tried: nothing is created.


def _admin(mssql_config, *statements):
    from ferryman.connectors.sqlserver import open_connection

    conn = open_connection(mssql_config, None)
    conn.autocommit = True
    cur = conn.cursor()
    for statement in statements:
        cur.execute(statement)
    cur.close()
    conn.close()


def _objects(mssql_config):
    from ferryman.connectors.sqlserver import open_connection

    conn = open_connection(mssql_config, None)
    cur = conn.cursor()
    cur.execute("SELECT SCHEMA_NAME(schema_id), name, type FROM sys.objects WHERE is_ms_shipped = 0 ORDER BY 1, 2")
    objects = [tuple(row) for row in cur.fetchall()]
    cur.execute("SELECT name FROM sys.schemas ORDER BY 1")
    schemas = [tuple(row) for row in cur.fetchall()]
    conn.close()
    return objects, schemas


@pytest.fixture
def login(mssql_config):
    # A login with a user in the database and nothing else, and two schemas of its own names.
    name = f"l_{uuid.uuid4().hex[:10]}"
    src, dst = f"src_{name}", f"dst_{name}"
    _admin(
        mssql_config,
        f"CREATE LOGIN {name} WITH PASSWORD = 'Str0ng!Passw0rd', CHECK_POLICY = OFF",
        f"CREATE USER {name} FOR LOGIN {name}",
        f"EXEC('CREATE SCHEMA {src}')",
        f"EXEC('CREATE SCHEMA {dst}')",
        f"CREATE TABLE {src}.orders (id int PRIMARY KEY)",
        f"CREATE TABLE {src}.users (id int PRIMARY KEY)",
    )
    return name, src, dst


def _as(mssql_config, name, **settings):
    return {**mssql_config, "user": name, "password": "Str0ng!Passw0rd", **settings}


def _checks(connector, config):
    connector.connect(config)
    try:
        return connector.access_checks()
    finally:
        connector.close()


def test_a_source_that_may_read_its_schemas_tables_passes(mssql_config, login):
    name, src, _ = login
    _admin(mssql_config, f"GRANT SELECT ON SCHEMA::{src} TO {name}")

    checks = _checks(AzureSqlSource(), _as(mssql_config, name, schema=src))

    assert [(c.outcome, c.check) for c in checks] == [("passed", f"May read the tables in schema {src}")]


def test_a_source_that_may_read_some_tables_says_how_many(mssql_config, login):
    name, src, _ = login
    _admin(mssql_config, f"GRANT SELECT ON {src}.orders TO {name}")

    (check,) = _checks(AzureSqlSource(), _as(mssql_config, name, schema=src))

    assert (check.outcome, check.detail) == ("passed", f"{name} may read 1 table in schema {src}.")


def test_a_source_that_sees_a_table_it_may_not_read_fails(mssql_config, login):
    # Any right on a table shows it: seeing one is not being allowed to read it.
    name, src, _ = login
    _admin(mssql_config, f"GRANT INSERT ON {src}.orders TO {name}")

    (check,) = _checks(AzureSqlSource(), _as(mssql_config, name, schema=src))

    assert check.outcome == "failed"
    assert check.detail == f"{name} may not read the 1 table it sees in schema {src}."
    assert check.fix == f"GRANT SELECT ON SCHEMA::[{src}] TO [{name}];"


def test_a_source_that_sees_no_table_fails_with_the_grant(mssql_config, login):
    # SQL Server shows a user only what it holds some right on: with none, the schema looks empty.
    name, src, _ = login

    (check,) = _checks(AzureSqlSource(), _as(mssql_config, name, schema=src))

    assert check.outcome == "failed"
    assert check.detail == f"{name} sees no table in schema {src}: it holds no right to read there."
    assert check.fix == f"GRANT SELECT ON SCHEMA::[{src}] TO [{name}];"


def test_a_schema_that_does_not_exist_fails(mssql_config, login):
    name, _, _ = login
    for connector in (AzureSqlSource(), AzureSqlDestination()):
        (check,) = _checks(connector, _as(mssql_config, name, schema="nowhere"))

        assert (check.outcome, check.detail) == ("failed", "Schema nowhere does not exist in this database.")


@pytest.mark.parametrize("connector", [AzureSqlSource, AzureSqlDestination])
def test_a_connection_with_no_schema_set_says_what_it_could_not_ask(connector, mssql_config, login):
    name, _, _ = login

    (check,) = _checks(connector(), _as(mssql_config, name))

    assert check.outcome == "not_checked"
    assert check.detail == "No schema is set: what it may do in one is checked when a pipeline names it."


_DATA = "SELECT, INSERT, UPDATE, DELETE"


def test_a_destination_that_may_create_tables_and_write_them_passes(mssql_config, login):
    name, _, dst = login
    _admin(
        mssql_config,
        f"GRANT CREATE TABLE TO {name}",
        f"GRANT ALTER ON SCHEMA::{dst} TO {name}",
        f"GRANT {_DATA} ON SCHEMA::{dst} TO {name}",
    )

    checks = _checks(AzureSqlDestination(), _as(mssql_config, name, schema=dst))

    assert [(c.outcome, c.check) for c in checks] == [
        ("passed", f"May create tables in schema {dst}"),
        ("passed", f"May read and write tables in schema {dst}"),
    ]


def test_a_destination_that_may_create_tables_it_may_not_write_fails(mssql_config, login):
    # A table made in a schema belongs to the schema's owner: the right to create one is not the
    # right to fill it (Copilot's second review of #485). Shown first on the server itself.
    import pyodbc

    from ferryman.connectors.sqlserver import open_connection

    name, _, dst = login
    _admin(mssql_config, f"GRANT CREATE TABLE TO {name}", f"GRANT ALTER ON SCHEMA::{dst} TO {name}")
    conn = open_connection(_as(mssql_config, name), None)
    conn.autocommit = True
    cur = conn.cursor()
    cur.execute(f"CREATE TABLE {dst}.made (id int)")
    with pytest.raises(pyodbc.Error):
        cur.execute(f"INSERT INTO {dst}.made VALUES (1)")
    conn.close()

    # Every write reads and inserts: without those it fails. What only some pipelines need
    # (UPDATE, DELETE) is not asked about until those are held.
    create, data = _checks(AzureSqlDestination(), _as(mssql_config, name, schema=dst))

    assert create.outcome == "passed"
    assert data.outcome == "failed"
    assert data.detail == f"{name} has no SELECT, INSERT on schema {dst}."
    assert data.fix == f"GRANT SELECT, INSERT ON SCHEMA::[{dst}] TO [{name}];"

    _admin(mssql_config, f"GRANT SELECT ON SCHEMA::{dst} TO {name}")
    _, some = _checks(AzureSqlDestination(), _as(mssql_config, name, schema=dst))
    assert (some.outcome, some.detail) == ("failed", f"{name} has no INSERT on schema {dst}.")
    assert some.fix == f"GRANT INSERT ON SCHEMA::[{dst}] TO [{name}];"


def test_a_destination_that_may_only_append_is_warned_not_refused(mssql_config, login):
    # 0.35.0 failed this user, whose APPEND pipelines that ignore deletes ran before it: they
    # issue no UPDATE and no DELETE (Copilot's review of #489). The connection can't know what
    # its pipelines will do, so what only some need is a warning, and the save is the person's.
    name, _, dst = login
    _admin(
        mssql_config,
        f"GRANT CREATE TABLE TO {name}",
        f"GRANT ALTER ON SCHEMA::{dst} TO {name}",
        f"GRANT SELECT, INSERT ON SCHEMA::{dst} TO {name}",
    )

    create, data, more = _checks(AzureSqlDestination(), _as(mssql_config, name, schema=dst))

    assert (create.outcome, data.outcome) == ("passed", "passed")
    assert (more.check, more.outcome) == (f"May update and delete rows in schema {dst}", "warning")
    assert more.detail == (
        f"{name} has no UPDATE, DELETE on schema {dst}. A pipeline that merges or soft-deletes needs UPDATE, "
        "as does any pipeline when a column is rebuilt for a changed type; one that hard-deletes needs DELETE. "
        "One that only appends and ignores deletes needs neither until a column is rebuilt."
    )
    assert more.fix == f"GRANT UPDATE, DELETE ON SCHEMA::[{dst}] TO [{name}];"

    _admin(mssql_config, f"GRANT UPDATE ON SCHEMA::{dst} TO {name}")
    _, _, one = _checks(AzureSqlDestination(), _as(mssql_config, name, schema=dst))
    assert one.outcome == "warning"
    assert one.detail == (
        f"{name} has no DELETE on schema {dst}. A pipeline that hard-deletes needs DELETE; "
        "one that only appends and ignores deletes does not."
    )
    assert one.fix == f"GRANT DELETE ON SCHEMA::[{dst}] TO [{name}];"


def test_a_destination_missing_either_right_to_create_fails_naming_it(mssql_config, login):
    name, _, dst = login

    neither = _checks(AzureSqlDestination(), _as(mssql_config, name, schema=dst))[0]
    assert neither.outcome == "failed"
    assert neither.detail == f"{name} has neither CREATE TABLE in the database nor ALTER on schema {dst}."
    assert neither.fix == f"GRANT CREATE TABLE TO [{name}]; GRANT ALTER ON SCHEMA::[{dst}] TO [{name}];"

    _admin(mssql_config, f"GRANT CREATE TABLE TO {name}")
    one = _checks(AzureSqlDestination(), _as(mssql_config, name, schema=dst))[0]
    assert (one.outcome, one.detail) == ("failed", f"{name} has no ALTER on schema {dst}.")
    assert one.fix == f"GRANT ALTER ON SCHEMA::[{dst}] TO [{name}];"


def test_a_source_granted_only_some_columns_of_a_table_may_read_it(mssql_config, login):
    name, src, _ = login
    _admin(mssql_config, f"GRANT SELECT (id) ON {src}.orders TO {name}")

    (check,) = _checks(AzureSqlSource(), _as(mssql_config, name, schema=src))

    assert (check.outcome, check.detail) == ("passed", f"{name} may read 1 table in schema {src}.")


def test_a_check_creates_nothing(mssql_config, login):
    name, src, dst = login
    before = _objects(mssql_config)

    _checks(AzureSqlSource(), _as(mssql_config, name, schema=src))
    _checks(AzureSqlDestination(), _as(mssql_config, name, schema=dst))
    _checks(AzureSqlDestination(), _as(mssql_config, name, schema="nowhere"))

    assert _objects(mssql_config) == before


def test_a_source_denied_every_table_fails_though_it_may_read_the_schema(mssql_config, login):
    # A DENY on a table outweighs a GRANT on its schema: what counts is each table. Another right
    # keeps them in its sight: a table it is denied and holds nothing else on is hidden from it,
    # and a schema of those looks empty (the test below).
    name, src, _ = login
    _admin(
        mssql_config,
        f"GRANT SELECT ON SCHEMA::{src} TO {name}",
        f"DENY SELECT ON {src}.orders TO {name}",
        f"DENY SELECT ON {src}.users TO {name}",
        f"GRANT INSERT ON {src}.orders TO {name}",
        f"GRANT INSERT ON {src}.users TO {name}",
    )

    (check,) = _checks(AzureSqlSource(), _as(mssql_config, name, schema=src))

    assert check.outcome == "failed"
    assert check.detail == f"{name} may not read any of the 2 tables it sees in schema {src}."


def test_a_source_with_a_schema_it_may_read_and_no_tables_yet_passes(mssql_config, login):
    name, _, dst = login
    _admin(mssql_config, f"GRANT SELECT ON SCHEMA::{dst} TO {name}")

    (check,) = _checks(AzureSqlSource(), _as(mssql_config, name, schema=dst))

    assert (check.outcome, check.detail) == ("passed", None)


def test_tables_denied_and_so_hidden_cannot_be_told_from_an_empty_schema(mssql_config, login):
    # The check's limit, kept on record: SQL Server hides a table the user is denied, so the
    # connection cannot ask about it. The pipeline's own check names the table when one is made.
    name, src, _ = login
    _admin(
        mssql_config,
        f"GRANT SELECT ON SCHEMA::{src} TO {name}",
        f"DENY SELECT ON {src}.orders TO {name}",
        f"DENY SELECT ON {src}.users TO {name}",
    )

    (check,) = _checks(AzureSqlSource(), _as(mssql_config, name, schema=src))

    assert check.outcome == "passed"
