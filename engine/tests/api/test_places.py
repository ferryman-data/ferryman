import uuid

from sqlalchemy.orm import Session

from ferryman.api.places import moved, target_label
from ferryman.connectors.destinations.postgres import PostgresDestination
from ferryman.connectors.sources.postgres import PostgresSource
from ferryman.db.models.connection import Connection
from ferryman.db.models.pipeline import Pipeline
from ferryman.enums import DeleteStrategy, PipelineStatus, ReadStrategy, ScheduleType, WriteMode

_CFG = {"host": "h", "port": 5432, "dbname": "d"}


def _both_ends(api_engine, tenant_id):
    s = Session(api_engine)
    conn = Connection(
        id=uuid.uuid4(),
        tenant_id=tenant_id,
        name="both",
        connector="postgres",
        is_source=True,
        is_destination=True,
        config=_CFG,
    )
    s.add(conn)
    s.flush()
    s.add(
        Pipeline(
            id=uuid.uuid4(),
            tenant_id=tenant_id,
            name="p",
            source_config_id=conn.id,
            destination_config_id=conn.id,
            stream="orders",
            read_strategy=ReadStrategy.FULL_LOAD,
            write_mode=WriteMode.MERGE,
            delete_strategy=DeleteStrategy.IGNORE,
            primary_key_columns=["id"],
            read_config=None,
            target_config={"namespace": "warehouse"},
            schedule_type=ScheduleType.MANUAL,
            schedule_config={},
            status=PipelineStatus.ACTIVE,
        )
    )
    s.commit()
    return s, conn


_CONNECTORS = {"source": PostgresSource, "destination": PostgresDestination}


def test_moved_names_each_end_a_change_moves(api_engine, tenant):
    s, conn = _both_ends(api_engine, tenant.id)
    # The target names its schema, so only the source follows the connection's default.
    [(p, ends)] = moved(s, conn, _CFG, {**_CFG, "schema": "sales"}, _CONNECTORS)
    assert (p.name, ends) == ("p", ["source"])
    [(_, ends)] = moved(s, conn, _CFG, {**_CFG, "dbname": "other"}, _CONNECTORS)
    assert ends == ["source", "destination"]


def test_moved_is_empty_for_a_change_that_names_the_same_place(api_engine, tenant):
    s, conn = _both_ends(api_engine, tenant.id)
    assert moved(s, conn, _CFG, {**_CFG, "host": " H ", "password": "kv:new"}, _CONNECTORS) == []


def test_target_label_joins_a_namespace_when_there_is_one():
    assert (target_label("public", "orders"), target_label(None, "orders")) == ("public.orders", "orders")


def test_same_place_folds_case_only_where_the_database_does():
    from ferryman.api.places import same_place
    from ferryman.connectors.destinations.azure_sql import AzureSqlDestination

    # SQL Server under its default collation: dbo.Orders and DBO.orders are one table.
    assert same_place(AzureSqlDestination(), ("dbo", "Orders"), ("DBO", "orders"))
    assert not same_place(PostgresDestination(), ("public", "Orders"), ("public", "orders"))
    assert same_place(PostgresDestination(), (None, "orders"), (None, "orders"))


def _sqlserver_pipeline(s, tenant_id, conn, table):
    s.add(
        Pipeline(
            id=uuid.uuid4(),
            tenant_id=tenant_id,
            name=f"writes-{table}",
            source_config_id=conn.id,
            destination_config_id=conn.id,
            stream="src",
            read_strategy=ReadStrategy.FULL_LOAD,
            write_mode=WriteMode.MERGE,
            delete_strategy=DeleteStrategy.IGNORE,
            primary_key_columns=["id"],
            read_config=None,
            target_config={"namespace": "dbo", "table": table},
            schedule_type=ScheduleType.MANUAL,
            schedule_config={},
            status=PipelineStatus.ACTIVE,
        )
    )
    s.commit()


def test_a_sqlserver_table_another_pipeline_writes_is_found_whatever_its_case(api_engine, tenant):
    # #158: the duplicate-target check, the drop-table guard and a move's checks all ask this.
    from ferryman.api.places import others_writing
    from ferryman.connectors.destinations.azure_sql import AzureSqlDestination

    s = Session(api_engine)
    conn = Connection(
        id=uuid.uuid4(),
        tenant_id=tenant.id,
        name="sql",
        connector="azuresql",
        is_source=True,
        is_destination=True,
        config={"server": "s", "database": "d"},
    )
    s.add(conn)
    s.flush()
    _sqlserver_pipeline(s, tenant.id, conn, "Orders")

    assert others_writing(s, AzureSqlDestination(), conn, "DBO", "orders") == ["writes-Orders"]


def test_a_pipeline_may_not_write_the_table_it_reads_in_another_case_on_sqlserver():
    import pytest
    from fastapi import HTTPException

    from ferryman.api.places import assert_not_its_source
    from ferryman.connectors.destinations.azure_sql import AzureSqlDestination
    from ferryman.connectors.sources.azure_sql import AzureSqlSource

    conn = Connection(id=uuid.uuid4(), name="sql", connector="azuresql", config={"server": "s", "database": "d"})
    with pytest.raises(HTTPException) as refused:
        assert_not_its_source(
            AzureSqlSource(),
            conn,
            AzureSqlDestination(),
            conn,
            None,
            {"namespace": "DBO", "table": "orders"},
            "Orders",
        )
    assert refused.value.status_code == 400
    # Postgres keeps them apart: "Orders" and orders are two tables there.
    pg = Connection(id=uuid.uuid4(), name="pg", connector="postgres", config=_CFG)
    assert_not_its_source(
        PostgresSource(),
        pg,
        PostgresDestination(),
        pg,
        None,
        {"namespace": "public", "table": "orders"},
        "Orders",
    )


def test_a_blob_folder_sent_with_slashes_is_the_folder_it_names():
    # #158: the source reads "/orders/" as orders (AzureBlobSource._folder), so writing the folder
    # orders of the same container is writing the folder it reads.
    import pytest
    from fastapi import HTTPException

    from ferryman.api.places import assert_not_its_source
    from ferryman.connectors.destinations.azure_blob import AzureBlobDestination
    from ferryman.connectors.sources.azure_blob import AzureBlobSource
    from ferryman.connectors.validation import effective_source

    conn = Connection(id=uuid.uuid4(), name="lake", connector="azureblob", config={"account": "a", "container": "raw"})
    assert effective_source(AzureBlobSource(), conn.config, None, "/orders/") == ("raw", "orders")
    assert effective_source(AzureBlobSource(), conn.config, None, "*") == ("raw", "*")
    with pytest.raises(HTTPException):
        assert_not_its_source(
            AzureBlobSource(),
            conn,
            AzureBlobDestination(),
            conn,
            None,
            {"namespace": "raw", "table": "orders"},
            "/orders/",
        )


def test_preflight_checks_a_schema_exists_by_its_exact_name_even_on_sqlserver(mocker):
    # Folding case is safe only where it refuses (the collision checks). Here it would pass sales
    # beside a listed SALES on a database whose collation is case-sensitive, and the run, which
    # checks the exact name (executor._require_namespace), would then end CONFIG_ERROR (Copilot's
    # reviews of #168).
    from ferryman.api.pipelines import _destination_problem
    from ferryman.connectors.destinations.azure_sql import AzureSqlDestination

    listed = mocker.Mock()
    listed.list_namespaces.return_value = ["SALES"]
    mocker.patch("ferryman.api.pipelines._connected_destination", return_value=listed)
    sql = Connection(id=uuid.uuid4(), name="sql", connector="azuresql", config={"server": "s", "database": "d"})

    assert "does not exist" in _destination_problem(
        None, None, AzureSqlDestination(), sql, {"namespace": "sales", "table": "orders"}, "orders"
    )
    assert (
        _destination_problem(
            None, None, AzureSqlDestination(), sql, {"namespace": "SALES", "table": "orders"}, "orders"
        )
        is None
    )
