import psycopg2

from dataroute.connectors.sources.postgres import PostgresSource
from dataroute.enums import Operation, ReadStrategy

SLOT = "dr_slot_cdctest"


def _exec(config, *statements):
    conn = psycopg2.connect(**config)
    conn.autocommit = True
    with conn.cursor() as cur:
        for stmt in statements:
            cur.execute(stmt)
    conn.close()


def _drain(config, state, stream="public.users"):
    src = PostgresSource()
    src.connect(config)
    try:
        records = list(src.extract(stream, state))
        cp = src.checkpoint()
    finally:
        src.close()
    return records, cp


def test_source_supports_cdc():
    assert ReadStrategy.CDC in PostgresSource.supported_strategies


def test_cdc_captures_insert_update_delete(cdc_pg_config):
    _exec(cdc_pg_config, "CREATE TABLE public.users (id int PRIMARY KEY, name text)")

    # Run 1 creates the slot; nothing pre-existing is captured.
    recs1, cp1 = _drain(cdc_pg_config, {"slot": SLOT})
    assert recs1 == []
    assert cp1["lsn"] is not None

    _exec(
        cdc_pg_config,
        "INSERT INTO public.users VALUES (1, 'Alice'), (2, 'Bob')",
        "UPDATE public.users SET name = 'Alicia' WHERE id = 1",
        "DELETE FROM public.users WHERE id = 2",
    )

    # Run 2 resumes from the prior LSN and captures the changes in order.
    recs2, cp2 = _drain(cdc_pg_config, {"slot": SLOT, "lsn": cp1["lsn"]})
    ops = [(r.operation, r.data["id"]) for r in recs2]
    assert ops == [
        (Operation.INSERT, 1),
        (Operation.INSERT, 2),
        (Operation.UPDATE, 1),
        (Operation.DELETE, 2),
    ]
    assert recs2[2].data["name"] == "Alicia"
    assert cp2["lsn"] >= cp1["lsn"]


def test_cdc_resume_consumes_only_new_changes(cdc_pg_config):
    _exec(cdc_pg_config, "CREATE TABLE public.users (id int PRIMARY KEY, name text)")
    _drain(cdc_pg_config, {"slot": SLOT})  # create slot

    _exec(cdc_pg_config, "INSERT INTO public.users VALUES (1, 'Alice')")
    recs2, cp2 = _drain(cdc_pg_config, {"slot": SLOT, "lsn": None})

    _exec(cdc_pg_config, "INSERT INTO public.users VALUES (2, 'Bob')")
    recs3, cp3 = _drain(cdc_pg_config, {"slot": SLOT, "lsn": cp2["lsn"]})

    ids3 = [r.data["id"] for r in recs3]
    assert ids3 == [2]  # only the change after cp2
