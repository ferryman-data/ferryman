import uuid

from sqlalchemy.orm import Session

from dataroute.api.places import moved, target_label
from dataroute.connectors.destinations.postgres import PostgresDestination
from dataroute.connectors.sources.postgres import PostgresSource
from dataroute.db.models.connection import Connection
from dataroute.db.models.pipeline import Pipeline
from dataroute.enums import DeleteStrategy, PipelineStatus, ReadStrategy, ScheduleType, WriteMode

_CFG = {"host": "h", "port": 5432, "dbname": "d"}


def _both_ends(api_engine, tenant_id):
    s = Session(api_engine)
    conn = Connection(
        id=uuid.uuid4(), tenant_id=tenant_id, name="both", connector="postgres",
        is_source=True, is_destination=True, config=_CFG,
    )
    s.add(conn)
    s.flush()
    s.add(Pipeline(
        id=uuid.uuid4(), tenant_id=tenant_id, name="p", source_config_id=conn.id, destination_config_id=conn.id,
        stream="orders", read_strategy=ReadStrategy.FULL_LOAD, write_mode=WriteMode.MERGE,
        delete_strategy=DeleteStrategy.IGNORE, primary_key_columns=["id"], read_config=None,
        target_config={"namespace": "warehouse"}, schedule_type=ScheduleType.MANUAL, schedule_config={},
        status=PipelineStatus.ACTIVE,
    ))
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
