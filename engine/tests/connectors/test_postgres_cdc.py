import pytest
import psycopg2

from dataroute.connectors.sources.postgres import PostgresSource
from dataroute.enums import Operation, ReadStrategy

SLOT = "dr_slot_cdctest"


def _lsn_to_int(lsn: str) -> int:
    hi, lo = lsn.split("/")
    return (int(hi, 16) << 32) + int(lo, 16)


def _exec(config, *statements):
    conn = psycopg2.connect(**config)
    conn.autocommit = True
    with conn.cursor() as cur:
        for stmt in statements:
            cur.execute(stmt)
    conn.close()


def _drain(config, state, stream="users"):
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


def _confirmed_flush(config, slot):
    conn = psycopg2.connect(**config)
    with conn.cursor() as cur:
        cur.execute(
            "SELECT confirmed_flush_lsn FROM pg_replication_slots WHERE slot_name = %s",
            (slot,),
        )
        row = cur.fetchone()
    conn.close()
    return row[0] if row else None


def test_cdc_feedback_advances_slot(cdc_pg_config):

    _exec(cdc_pg_config, "CREATE TABLE public.users (id int PRIMARY KEY, name text)")
    _, cp1 = _drain(cdc_pg_config, {"slot": SLOT})  # create slot
    _exec(cdc_pg_config, "INSERT INTO public.users VALUES (1, 'Alice')")
    _, cp2 = _drain(cdc_pg_config, {"slot": SLOT, "lsn": cp1["lsn"]})
    # Resume run sends feedback(cp2); the slot's confirmed_flush must advance to it.
    _drain(cdc_pg_config, {"slot": SLOT, "lsn": cp2["lsn"]})

    confirmed = _confirmed_flush(cdc_pg_config, SLOT)
    assert confirmed is not None
    assert _lsn_to_int(confirmed) >= cp2["lsn"]


def test_cdc_resume_consumes_only_new_changes(cdc_pg_config):
    _exec(cdc_pg_config, "CREATE TABLE public.users (id int PRIMARY KEY, name text)")
    _drain(cdc_pg_config, {"slot": SLOT})  # create slot

    _exec(cdc_pg_config, "INSERT INTO public.users VALUES (1, 'Alice')")
    recs2, cp2 = _drain(cdc_pg_config, {"slot": SLOT, "lsn": None})

    _exec(cdc_pg_config, "INSERT INTO public.users VALUES (2, 'Bob')")
    recs3, cp3 = _drain(cdc_pg_config, {"slot": SLOT, "lsn": cp2["lsn"]})

    ids3 = [r.data["id"] for r in recs3]
    assert ids3 == [2]  # only the change after cp2


def test_cdc_passes_add_tables_to_wal2json(monkeypatch):
    import dataroute.connectors.sources.postgres as pgmod
    from unittest.mock import MagicMock

    src = PostgresSource()
    src._config = {"host": "h", "dbname": "d", "user": "u"}
    src._schema = "public"

    normal = MagicMock()
    ncur = normal.cursor.return_value.__enter__.return_value
    ncur.fetchone.return_value = (1,)  # slot exists
    src._conn = normal

    nonce = MagicMock(hex="n")
    monkeypatch.setattr(pgmod.uuid, "uuid4", lambda: nonce)
    repl = MagicMock()
    rcur = repl.cursor.return_value
    rcur.read_message.return_value = MagicMock(
        data_start=1,
        payload='{"action":"M","transactional":false,"prefix":"dataroute","content":"dr_slot_x:n"}',
    )
    monkeypatch.setattr(pgmod.psycopg2, "connect", lambda **kw: repl)

    # prior lsn set => streaming path only (no bootstrap snapshot, which needs a real cursor)
    list(src.extract("orders", {"slot": "dr_slot_x", "lsn": 12345}))

    _, kwargs = rcur.start_replication.call_args
    assert kwargs["options"]["add-tables"] == "public.orders"


def test_cdc_only_streams_configured_table(cdc_pg_config):
    _exec(
        cdc_pg_config,
        "CREATE TABLE public.users (id int PRIMARY KEY, name text)",
        "CREATE TABLE public.other (id int PRIMARY KEY, v text)",
    )
    _, cp1 = _drain(cdc_pg_config, {"slot": SLOT})
    _exec(
        cdc_pg_config,
        "INSERT INTO public.users VALUES (1, 'Alice')",
        "INSERT INTO public.other VALUES (9, 'ignored')",
    )
    recs, _ = _drain(cdc_pg_config, {"slot": SLOT, "lsn": cp1["lsn"]})
    assert [(r.data["id"], r.operation) for r in recs] == [(1, Operation.INSERT)]


def _slot_names(config):
    conn = psycopg2.connect(**config)
    with conn.cursor() as cur:
        cur.execute("SELECT slot_name FROM pg_replication_slots WHERE slot_name LIKE 'dr_slot_%'")
        names = sorted(s for (s,) in cur.fetchall())
    conn.close()
    return names


def test_drop_slots_drops_only_the_slots_named(cdc_pg_config):
    # Another deployment's slots on the same database look the same: only the ones named go (#125).
    _exec(
        cdc_pg_config,
        "SELECT pg_create_logical_replication_slot('dr_slot_keepme', 'wal2json')",
        "SELECT pg_create_logical_replication_slot('dr_slot_dropme', 'wal2json')",
    )
    src = PostgresSource()
    src.connect(cdc_pg_config)
    try:
        dropped = src.drop_slots(["dropme", "nosuchslot"])
    finally:
        src.close()
    assert dropped == 1
    assert _slot_names(cdc_pg_config) == ["dr_slot_keepme"]


def test_cdc_bootstrap_snapshots_preexisting_rows(cdc_pg_config):
    _exec(
        cdc_pg_config,
        "CREATE TABLE public.users (id int PRIMARY KEY, name text)",
        "INSERT INTO public.users VALUES (1, 'Alice'), (2, 'Bob')",
    )
    # First run (no prior lsn) bootstraps: snapshots pre-existing rows as INSERTs.
    recs1, cp1 = _drain(cdc_pg_config, {"slot": SLOT})
    assert sorted((r.data["id"], r.operation) for r in recs1) == [
        (1, Operation.INSERT), (2, Operation.INSERT)
    ]
    assert cp1["lsn"] is not None

    # Subsequent run (prior lsn) streams only the new change, no re-snapshot.
    _exec(cdc_pg_config, "INSERT INTO public.users VALUES (3, 'Carol')")
    recs2, _ = _drain(cdc_pg_config, {"slot": SLOT, "lsn": cp1["lsn"]})
    assert [(r.data["id"], r.operation) for r in recs2] == [(3, Operation.INSERT)]


def _stalled_decode(config, slot):
    # One large transaction on an unrelated table between two tracked changes: decoding it
    # emits nothing for public.t for several seconds.
    _exec(config, "CREATE TABLE public.t (id int PRIMARY KEY)", "CREATE TABLE public.other (id int, pad text)")
    _, cp = _drain(config, {"slot": slot}, stream="t")
    _exec(
        config,
        "INSERT INTO public.t VALUES (1)",
        "INSERT INTO public.other SELECT g, md5(g::text) FROM generate_series(1, 3000000) g",
        "INSERT INTO public.t VALUES (2)",
    )
    return cp


def test_cdc_drain_does_not_stop_on_a_quiet_stream(cdc_pg_config):
    # C-03: the drain used to treat 1s without a message as "done" and checkpoint
    # pg_current_wal_lsn() anyway, permanently skipping id 2.
    cp = _stalled_decode(cdc_pg_config, SLOT)
    recs, cp2 = _drain(cdc_pg_config, {"slot": SLOT, "lsn": cp["lsn"]}, stream="t")
    assert [r.data["id"] for r in recs] == [1, 2]

    _exec(cdc_pg_config, "INSERT INTO public.t VALUES (3)")
    recs3, _ = _drain(cdc_pg_config, {"slot": SLOT, "lsn": cp2["lsn"]}, stream="t")
    assert [r.data["id"] for r in recs3] == [3]


def test_cdc_drain_deadline_checkpoints_only_what_was_received(cdc_pg_config, monkeypatch):
    import time

    import dataroute.connectors.sources.postgres as pgmod

    cp = _stalled_decode(cdc_pg_config, SLOT)
    monkeypatch.setattr(pgmod, "_CDC_DRAIN_TIMEOUT", 0.5)
    recs, cp_short = _drain(cdc_pg_config, {"slot": SLOT, "lsn": cp["lsn"]}, stream="t")
    monkeypatch.undo()
    seen = {r.data["id"] for r in recs}

    for _ in range(60):  # the timed-out walsender keeps the slot busy for a moment
        if not _slot_active(cdc_pg_config, SLOT):
            break
        time.sleep(1)
    recs2, _ = _drain(cdc_pg_config, {"slot": SLOT, "lsn": cp_short["lsn"]}, stream="t")
    seen |= {r.data["id"] for r in recs2}
    assert seen == {1, 2}, "a timed-out drain must resume where it stopped, not skip ahead"


def _slot_active(config, slot):
    conn = psycopg2.connect(**config)
    with conn.cursor() as cur:
        cur.execute("SELECT active FROM pg_replication_slots WHERE slot_name = %s", (slot,))
        row = cur.fetchone()
    conn.close()
    return bool(row and row[0])


def _drain_full(config, state, stream="users"):
    src = PostgresSource()
    src.connect(config)
    try:
        records = list(src.extract(stream, state))
        return records, src.checkpoint(), src.extracted_full_snapshot()
    finally:
        src.close()


def test_cdc_resnapshots_when_the_slot_was_dropped(cdc_pg_config):
    # C-04: a missing slot was recreated at "now" and, because a checkpoint existed, the
    # bootstrap snapshot was skipped; everything between the loss and the re-creation
    # was silently gone. (Failover, slot invalidation, a manual drop, or DataRoute's own
    # slot cleanup after a CDC -> FULL_LOAD -> CDC edit.)
    _exec(cdc_pg_config, "CREATE TABLE public.users (id int PRIMARY KEY, name text)")
    _, cp1 = _drain(cdc_pg_config, {"slot": SLOT})
    _exec(cdc_pg_config, "INSERT INTO public.users VALUES (1, 'a')")
    _, cp2 = _drain(cdc_pg_config, {"slot": SLOT, "lsn": cp1["lsn"]})

    _exec(cdc_pg_config, f"SELECT pg_drop_replication_slot('{SLOT}')")
    _exec(cdc_pg_config, "INSERT INTO public.users VALUES (2, 'b')")

    recs, cp3, full = _drain_full(cdc_pg_config, {"slot": SLOT, "lsn": cp2["lsn"]})
    assert full is True
    assert sorted(r.data["id"] for r in recs) == [1, 2]

    _exec(cdc_pg_config, "INSERT INTO public.users VALUES (3, 'c')")
    recs4, _, full4 = _drain_full(cdc_pg_config, {"slot": SLOT, "lsn": cp3["lsn"]})
    assert full4 is False
    assert [r.data["id"] for r in recs4] == [3]


def test_cdc_resnapshots_when_the_slot_is_confirmed_past_the_checkpoint(cdc_pg_config):
    _exec(cdc_pg_config, "CREATE TABLE public.users (id int PRIMARY KEY, name text)")
    _, cp1 = _drain(cdc_pg_config, {"slot": SLOT})
    _exec(cdc_pg_config, "INSERT INTO public.users VALUES (1, 'a')")
    _, cp2 = _drain(cdc_pg_config, {"slot": SLOT, "lsn": cp1["lsn"]})
    _drain(cdc_pg_config, {"slot": SLOT, "lsn": cp2["lsn"]})  # feedback confirms cp2

    # Resuming from the older cp1: the slot has already discarded [cp1, cp2).
    recs, _, full = _drain_full(cdc_pg_config, {"slot": SLOT, "lsn": cp1["lsn"]})
    assert full is True
    assert [r.data["id"] for r in recs] == [1]


def test_cdc_streams_without_a_snapshot_when_the_slot_can_replay(cdc_pg_config):
    _exec(cdc_pg_config, "CREATE TABLE public.users (id int PRIMARY KEY, name text)")
    _, cp1, full1 = _drain_full(cdc_pg_config, {"slot": SLOT, "lsn": None})
    assert full1 is True  # bootstrap
    _exec(cdc_pg_config, "INSERT INTO public.users VALUES (1, 'a')")
    recs, _, full = _drain_full(cdc_pg_config, {"slot": SLOT, "lsn": cp1["lsn"]})
    assert full is False
    assert [r.data["id"] for r in recs] == [1]


@pytest.mark.parametrize("table", ["a,b", "my table", "o'q", "x.y", "star*", "back\\slash"])
def test_cdc_streams_tables_whose_names_need_escaping(cdc_pg_config, table):
    # M-16: add-tables took the name raw, and wal2json rejected it ("could not parse value
    # ... for parameter add-tables") on every run.
    from psycopg2 import sql

    conn = psycopg2.connect(**cdc_pg_config)
    conn.autocommit = True
    with conn.cursor() as cur:
        cur.execute(sql.SQL("CREATE TABLE public.{} (id int PRIMARY KEY)").format(sql.Identifier(table)))
    _, cp = _drain(cdc_pg_config, {"slot": SLOT}, stream=table)
    with conn.cursor() as cur:
        cur.execute(sql.SQL("INSERT INTO public.{} VALUES (1)").format(sql.Identifier(table)))
    conn.close()
    recs, _ = _drain(cdc_pg_config, {"slot": SLOT, "lsn": cp["lsn"]}, stream=table)
    assert [r.data["id"] for r in recs] == [1]


def test_cdc_prerequisites_pass_on_a_ready_server(cdc_pg_config):
    src = PostgresSource()
    src.connect(cdc_pg_config)
    try:
        assert src.cdc_prerequisite_problems("t") == []
    finally:
        src.close()
