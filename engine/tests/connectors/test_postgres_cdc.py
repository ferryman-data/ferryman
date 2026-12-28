import threading

import psycopg2
import pytest
from psycopg2.extras import REPLICATION_LOGICAL, LogicalReplicationConnection

from ferryman.connectors.sources.postgres import PostgresSource
from ferryman.enums import Operation, ReadStrategy
from tests.reads import read_of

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
        records = list(src.extract(stream, read_of(state)))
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
    from unittest.mock import MagicMock

    import ferryman.connectors.sources.postgres as pgmod

    src = PostgresSource()
    src._config = {"host": "h", "dbname": "d", "user": "u"}
    src._schema = "public"

    normal = MagicMock()
    ncur = normal.cursor.return_value.__enter__.return_value
    ncur.fetchone.side_effect = [(False,), (99999, True, 1, False)]  # the slot is free, and exists
    normal.server_version = 160000
    src._conn = normal

    nonce = MagicMock(hex="n")
    monkeypatch.setattr(pgmod.uuid, "uuid4", lambda: nonce)
    repl = MagicMock()
    rcur = repl.cursor.return_value
    rcur.read_message.return_value = MagicMock(
        data_start=1,
        payload='{"action":"M","transactional":false,"prefix":"ferryman","content":"dr_slot_x:n"}',
    )
    monkeypatch.setattr(pgmod.psycopg2, "connect", lambda **kw: repl)

    # prior lsn set => streaming path only (no bootstrap snapshot, which needs a real cursor)
    list(src.extract("orders", read_of({"slot": "dr_slot_x", "lsn": 12345})))

    _, kwargs = rcur.start_replication.call_args
    assert kwargs["options"]["add-tables"] == "public.orders"


def _mocked_drain(monkeypatch, active, start_error=None):
    from unittest.mock import MagicMock

    import ferryman.connectors.sources.postgres as pgmod

    src = PostgresSource()
    src._config = {"host": "h", "dbname": "d", "user": "u"}
    src._schema = "public"

    normal = MagicMock()
    ncur = normal.cursor.return_value.__enter__.return_value
    asked = []

    def fetchone():
        query = ncur.execute.call_args.args[0]
        if query.startswith("SELECT active"):
            asked.append("active")
            return (active[min(asked.count("active"), len(active)) - 1],)
        asked.append("position")
        return (99999, True, 1, False)

    ncur.fetchone.side_effect = fetchone
    src._conn = normal

    monkeypatch.setattr(pgmod.uuid, "uuid4", lambda: MagicMock(hex="n"))
    monkeypatch.setattr(pgmod, "_CDC_SLOT_POLL", 0)
    repl = MagicMock()
    rcur = repl.cursor.return_value
    normal.server_version = 160000
    rcur.start_replication.side_effect = start_error
    rcur.wal_end = 0
    rcur.read_message.return_value = MagicMock(
        data_start=1,
        payload='{"action":"M","transactional":false,"prefix":"ferryman","content":"dr_slot_x:n"}',
    )
    monkeypatch.setattr(pgmod.psycopg2, "connect", lambda **kw: repl)
    return src, rcur, asked


def test_cdc_waits_for_a_slot_the_last_drain_has_not_released(monkeypatch):
    src, rcur, asked = _mocked_drain(monkeypatch, [True, True, False])

    list(src.extract("orders", read_of({"slot": "dr_slot_x", "lsn": 12345})))

    # The slot's position is read only once it is free: its holder can still move it.
    assert asked == ["active", "active", "active", "position"]
    rcur.start_replication.assert_called_once()


def test_cdc_stops_waiting_for_a_slot_another_reader_holds(monkeypatch):
    import ferryman.connectors.sources.postgres as pgmod
    from ferryman.errors import PipelineConfigError

    in_use = psycopg2.errors.ObjectInUse('replication slot "dr_slot_x" is active for PID 1')
    src, rcur, _ = _mocked_drain(monkeypatch, [True], start_error=in_use)
    monkeypatch.setattr(pgmod, "_CDC_SLOT_WAIT", 0.05)

    with pytest.raises(psycopg2.errors.ObjectInUse) as raised:
        list(src.extract("orders", read_of({"slot": "dr_slot_x", "lsn": 12345})))

    assert not isinstance(raised.value, PipelineConfigError)
    rcur.start_replication.assert_called_once()


def _hold_new_slot(config, slot):
    # Made and held on one connection: a holder that started on a slot a drain had just
    # closed could itself be refused while that drain's walsender let go.
    holder = psycopg2.connect(connection_factory=LogicalReplicationConnection, **config)
    cur = holder.cursor()
    cur.create_replication_slot(slot, slot_type=REPLICATION_LOGICAL, output_plugin="wal2json")
    created_at = _lsn_to_int(cur.fetchone()[1])
    cur.start_replication(slot_name=slot, decode=True, options={"format-version": "2"})
    return holder, cur, created_at


def test_cdc_drain_waits_for_the_slot_to_be_released(cdc_pg_config):
    # A drain's walsender frees the slot a moment after the client closes; the next drain
    # failed at START_REPLICATION with "replication slot ... is active for PID ...".
    _exec(cdc_pg_config, "CREATE TABLE public.users (id int PRIMARY KEY, name text)")
    holder, _, created_at = _hold_new_slot(cdc_pg_config, SLOT)
    _exec(cdc_pg_config, "INSERT INTO public.users VALUES (1, 'Alice')")

    release = threading.Timer(1.0, holder.close)
    release.start()
    try:
        recs, _, full = _drain_full(cdc_pg_config, {"slot": SLOT, "lsn": created_at})
    finally:
        release.join()
    assert full is False
    assert [r.data["id"] for r in recs] == [1]


def test_cdc_drain_resnapshots_when_the_slot_s_holder_confirms_past_the_checkpoint(cdc_pg_config):
    # Review of #405: the slot's position was read before the wait, so a holder that
    # confirmed past the checkpoint as it let go left the run streaming from there with no
    # snapshot, and row 1 was skipped.
    _exec(cdc_pg_config, "CREATE TABLE public.users (id int PRIMARY KEY, name text)")
    holder, cur, created_at = _hold_new_slot(cdc_pg_config, SLOT)
    _exec(cdc_pg_config, "INSERT INTO public.users VALUES (1, 'Alice')")
    past_the_insert = _current_lsn(cdc_pg_config)

    def confirm_and_release():
        cur.send_feedback(flush_lsn=past_the_insert, force=True)
        holder.close()

    release = threading.Timer(1.0, confirm_and_release)
    release.start()
    try:
        recs, _, full = _drain_full(cdc_pg_config, {"slot": SLOT, "lsn": created_at})
    finally:
        release.join()
    assert full is True
    assert [r.data["id"] for r in recs] == [1]


def test_cdc_drain_fails_on_a_slot_another_reader_holds(cdc_pg_config, monkeypatch):
    import ferryman.connectors.sources.postgres as pgmod
    from ferryman.errors import PipelineConfigError

    _exec(cdc_pg_config, "CREATE TABLE public.users (id int PRIMARY KEY, name text)")
    holder, _, created_at = _hold_new_slot(cdc_pg_config, SLOT)
    monkeypatch.setattr(pgmod, "_CDC_SLOT_WAIT", 0.5)

    try:
        with pytest.raises(psycopg2.errors.ObjectInUse) as raised:
            _drain(cdc_pg_config, {"slot": SLOT, "lsn": created_at})
    finally:
        holder.close()
    assert not isinstance(raised.value, PipelineConfigError)


def _current_lsn(config):
    conn = psycopg2.connect(**config)
    with conn.cursor() as cur:
        cur.execute("SELECT (pg_current_wal_lsn() - '0/0'::pg_lsn)::bigint")
        lsn = cur.fetchone()[0]
    conn.close()
    return lsn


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


def test_cdc_bootstrap_snapshots_preexisting_rows(cdc_pg_config):
    _exec(
        cdc_pg_config,
        "CREATE TABLE public.users (id int PRIMARY KEY, name text)",
        "INSERT INTO public.users VALUES (1, 'Alice'), (2, 'Bob')",
    )
    # First run (no prior lsn) bootstraps: snapshots pre-existing rows as INSERTs.
    recs1, cp1 = _drain(cdc_pg_config, {"slot": SLOT})
    assert sorted((r.data["id"], r.operation) for r in recs1) == [(1, Operation.INSERT), (2, Operation.INSERT)]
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

    import ferryman.connectors.sources.postgres as pgmod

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
        records = list(src.extract(stream, read_of(state)))
        return records, src.checkpoint(), src.extracted_full_snapshot()
    finally:
        src.close()


def test_cdc_resnapshots_when_the_slot_was_dropped(cdc_pg_config):
    # C-04: a missing slot was recreated at "now" and, because a checkpoint existed, the
    # bootstrap snapshot was skipped; everything between the loss and the re-creation
    # was silently gone. (Failover, slot invalidation, a manual drop, or Ferryman's own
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


def test_a_change_carries_bytes_as_the_snapshot_reads_them(cdc_pg_config):
    # wal2json writes a bytea without its \x, and the text went on as the value: 'deadbeef', eight
    # characters where the row holds four bytes.
    _exec(
        cdc_pg_config,
        "CREATE TABLE public.t (id bytea PRIMARY KEY, b bytea)",
        r"INSERT INTO public.t VALUES ('\x01', '\xdeadbeef')",
    )
    first, cp = _drain(cdc_pg_config, {"slot": SLOT}, stream="t")
    _exec(
        cdc_pg_config,
        r"INSERT INTO public.t VALUES ('\x02', '\xdeadbeef'), ('\x03', ''), ('\x04', NULL)",
        r"DELETE FROM public.t WHERE id = '\x02'",
    )
    changes, _ = _drain(cdc_pg_config, {"slot": SLOT, "lsn": cp["lsn"]}, stream="t")

    assert bytes(first[0].data["b"]) == b"\xde\xad\xbe\xef"
    assert [(r.operation, r.data) for r in changes] == [
        (Operation.INSERT, {"id": b"\x02", "b": b"\xde\xad\xbe\xef"}),
        (Operation.INSERT, {"id": b"\x03", "b": b""}),
        (Operation.INSERT, {"id": b"\x04", "b": None}),
        (Operation.DELETE, {"id": b"\x02"}),
    ]


def test_a_change_s_text_ignores_the_database_s_own_styles(cdc_pg_config):
    # The replication connection took the database's styles: 5 December left as 05/12/2026, which
    # the destination reads as 12 May, and a bytea in escape form lost its first two characters.
    database = cdc_pg_config["dbname"]
    _exec(
        cdc_pg_config,
        "CREATE TABLE public.t (id int PRIMARY KEY, d date, ts timestamp, span interval, b bytea)",
        f"ALTER DATABASE \"{database}\" SET DateStyle = 'SQL, DMY'",
        f"ALTER DATABASE \"{database}\" SET IntervalStyle = 'sql_standard'",
        f"ALTER DATABASE \"{database}\" SET bytea_output = 'escape'",
    )
    try:
        _, cp = _drain(cdc_pg_config, {"slot": SLOT}, stream="t")
        _exec(
            cdc_pg_config,
            "INSERT INTO public.t VALUES (1, make_date(2026, 12, 5), make_timestamp(2026, 12, 5, 1, 2, 3), "
            "make_interval(days => -1, hours => -2), convert_to('abcd', 'UTF8'))",
        )
        changes, _ = _drain(cdc_pg_config, {"slot": SLOT, "lsn": cp["lsn"]}, stream="t")
    finally:
        _exec(cdc_pg_config, *(f'ALTER DATABASE "{database}" RESET {n}' for n in _STYLES))
    assert [r.data for r in changes] == [
        {"id": 1, "d": "2026-12-05", "ts": "2026-12-05 01:02:03", "span": "-1 days -02:00:00", "b": b"abcd"}
    ]


_STYLES = ("DateStyle", "IntervalStyle", "bytea_output")


def test_a_composite_key_that_holds_bytes_is_one_text_to_the_snapshot_and_the_stream(cdc_pg_config):
    # Review of #668: the stream wrote its bytes as hex and the snapshot in the database's escape
    # form, so an update or a delete matched no row the snapshot had loaded.
    database = cdc_pg_config["dbname"]
    _exec(
        cdc_pg_config,
        "CREATE TYPE public.part AS (n int, b bytea)",
        "CREATE TABLE public.t (id public.part PRIMARY KEY, v text)",
        "INSERT INTO public.t VALUES (ROW(1, convert_to('ab', 'UTF8')), 'a'), (ROW(2, convert_to('cd', 'UTF8')), 'b')",
        f"ALTER DATABASE \"{database}\" SET bytea_output = 'escape'",
    )
    try:
        first, cp = _drain(cdc_pg_config, {"slot": SLOT}, stream="t")
        _exec(
            cdc_pg_config,
            "UPDATE public.t SET v = 'changed' WHERE (id).n = 1",
            "DELETE FROM public.t WHERE (id).n = 2",
        )
        changes, _ = _drain(cdc_pg_config, {"slot": SLOT, "lsn": cp["lsn"]}, stream="t")
    finally:
        _exec(cdc_pg_config, f'ALTER DATABASE "{database}" RESET bytea_output')
    assert [(r.operation, r.data["id"]) for r in changes] == [
        (Operation.UPDATE, first[0].data["id"]),
        (Operation.DELETE, first[1].data["id"]),
    ]


def _drained_after(config, cp):
    _exec(config, "INSERT INTO public.users VALUES (2, 'later')")
    records, _, full = _drain_full(config, {"slot": SLOT, "lsn": cp["lsn"]})
    return [r.data["id"] for r in records], full


def test_a_checkpoint_from_another_server_never_moves_this_one_s_slot(cdc_pg_config):
    # A pipeline whose database moved to a new server kept the old one's higher position: the
    # stream began there, the slot was told it, and no change was ever delivered again.
    _exec(
        cdc_pg_config,
        "CREATE TABLE public.users (id int PRIMARY KEY, name text)",
        "INSERT INTO public.users VALUES (1, 'a')",
    )
    elsewhere = _current_lsn(cdc_pg_config) + (1 << 40)
    records, cp, full = _drain_full(cdc_pg_config, {"slot": SLOT, "lsn": elsewhere})

    assert full is True
    assert [r.data["id"] for r in records] == [1]
    assert cp["lsn"] <= _current_lsn(cdc_pg_config)
    assert _drained_after(cdc_pg_config, cp) == ([2], False)


def test_a_checkpoint_past_the_log_s_end_is_a_snapshot_though_the_slot_exists(cdc_pg_config):
    _exec(cdc_pg_config, "CREATE TABLE public.users (id int PRIMARY KEY, name text)")
    _drain(cdc_pg_config, {"slot": SLOT})
    _exec(cdc_pg_config, "INSERT INTO public.users VALUES (1, 'a')")
    elsewhere = _current_lsn(cdc_pg_config) + (1 << 40)
    records, cp, full = _drain_full(cdc_pg_config, {"slot": SLOT, "lsn": elsewhere})

    assert full is True
    assert {r.data["id"] for r in records} == {1}
    assert cp["lsn"] <= _current_lsn(cdc_pg_config)
    assert _drained_after(cdc_pg_config, cp) == ([2], False)


def test_a_slot_told_another_server_s_position_is_made_again(cdc_pg_config):
    # What such a run left behind: a slot confirmed past the end of the log.
    _exec(
        cdc_pg_config,
        "CREATE TABLE public.users (id int PRIMARY KEY, name text)",
        "INSERT INTO public.users VALUES (1, 'a')",
    )
    elsewhere = _current_lsn(cdc_pg_config) + (1 << 40)
    holder, cur, _ = _hold_new_slot(cdc_pg_config, SLOT)
    cur.send_feedback(flush_lsn=elsewhere, force=True)
    holder.close()
    records, cp, full = _drain_full(cdc_pg_config, {"slot": SLOT, "lsn": elsewhere})

    assert full is True
    assert [r.data["id"] for r in records] == [1]
    assert _lsn_to_int(_confirmed_flush(cdc_pg_config, SLOT)) <= _current_lsn(cdc_pg_config)
    assert _drained_after(cdc_pg_config, cp) == ([2], False)


def _problems(config, stream, copied=None):
    src = PostgresSource()
    src.connect(config)
    src.copied_columns = copied
    try:
        return src.cdc_prerequisite_problems(stream)
    finally:
        src.close()


def test_cdc_refuses_a_table_whose_rows_are_in_other_tables(cdc_pg_config):
    # The log names a partition, or a child table, never its parent: the snapshot read every row
    # and no change ever followed, under runs that succeeded.
    _exec(
        cdc_pg_config,
        "CREATE TABLE public.parted (id int PRIMARY KEY) PARTITION BY RANGE (id)",
        "CREATE TABLE public.parted_1 PARTITION OF public.parted FOR VALUES FROM (0) TO (10)",
        "CREATE TABLE public.parent (id int PRIMARY KEY)",
        "CREATE TABLE public.child (PRIMARY KEY (id)) INHERITS (public.parent)",
    )
    [parted] = _problems(cdc_pg_config, "parted")
    assert "partitions" in parted and "FULL_LOAD or INCREMENTAL" in parted
    [parent] = _problems(cdc_pg_config, "parent")
    assert "inherit from it" in parent
    # The tables that hold the rows are read as any other.
    assert _problems(cdc_pg_config, "parted_1") == _problems(cdc_pg_config, "child") == []


def test_the_identity_is_what_a_delete_carries(cdc_pg_config):
    _exec(
        cdc_pg_config,
        "CREATE TABLE public.late (id int PRIMARY KEY DEFERRABLE, v text)",
        "CREATE TABLE public.wide (a int NOT NULL, b int NOT NULL, PRIMARY KEY (a) INCLUDE (b))",
        "INSERT INTO public.wide VALUES (1, 2)",
    )
    src = PostgresSource()
    src.connect(cdc_pg_config)
    try:
        assert src.replica_identity_columns("late") == set()
        identity = src.replica_identity_columns("wide")
    finally:
        src.close()
    _, cp = _drain(cdc_pg_config, {"slot": SLOT}, stream="wide")
    _exec(cdc_pg_config, "DELETE FROM public.wide")
    changes, _ = _drain(cdc_pg_config, {"slot": SLOT, "lsn": cp["lsn"]}, stream="wide")
    assert [set(r.data) for r in changes] == [identity] == [{"a"}]


def test_a_role_that_may_replicate_on_rds_passes(cdc_pg_config):
    _exec(
        cdc_pg_config,
        "DROP ROLE IF EXISTS reader",
        "DROP ROLE IF EXISTS rds_replication",
        "CREATE ROLE reader LOGIN PASSWORD 'pw'",
        "CREATE TABLE public.t (id int PRIMARY KEY)",
    )
    reader = {**cdc_pg_config, "user": "reader", "password": "pw"}
    assert any("REPLICATION attribute" in p for p in _problems(reader, "t"))
    _exec(cdc_pg_config, "CREATE ROLE rds_replication")
    assert any("REPLICATION attribute" in p for p in _problems(reader, "t"))
    _exec(cdc_pg_config, "GRANT rds_replication TO reader")
    assert _problems(reader, "t") == []
    _exec(cdc_pg_config, "DROP ROLE reader", "DROP ROLE rds_replication")


def test_a_slot_the_server_gave_up_on_is_made_again_with_a_snapshot(cdc_pg_config):
    _exec(cdc_pg_config, "CREATE TABLE public.t (id int PRIMARY KEY)", "INSERT INTO public.t VALUES (1)")
    _, cp = _drain(cdc_pg_config, {"slot": SLOT}, stream="t")
    _exec(
        cdc_pg_config,
        "INSERT INTO public.t VALUES (2)",
        "ALTER SYSTEM SET max_slot_wal_keep_size = '1MB'",
        "SELECT pg_reload_conf()",
    )
    try:
        for _ in range(4):
            _exec(
                cdc_pg_config,
                "CREATE TABLE IF NOT EXISTS public.filler (x int)",
                "INSERT INTO public.filler VALUES (1)",
                "SELECT pg_switch_wal()",
            )
        _exec(cdc_pg_config, "CHECKPOINT")
        conn = psycopg2.connect(**cdc_pg_config)
        with conn.cursor() as cur:
            cur.execute("SELECT wal_status FROM pg_replication_slots WHERE slot_name = %s", (SLOT,))
            assert cur.fetchone() == ("lost",)
        conn.close()
        records, cp, full = _drain_full(cdc_pg_config, {"slot": SLOT, "lsn": cp["lsn"]}, stream="t")
        assert full and sorted(r.data["id"] for r in records) == [1, 2]
        _exec(cdc_pg_config, "INSERT INTO public.t VALUES (3)")
        records, _ = _drain(cdc_pg_config, {"slot": SLOT, "lsn": cp["lsn"]}, stream="t")
        assert [r.data["id"] for r in records] == [3]
    finally:
        _exec(cdc_pg_config, "ALTER SYSTEM RESET max_slot_wal_keep_size", "SELECT pg_reload_conf()")


def test_a_stream_that_keeps_arriving_outlasts_the_deadline(cdc_pg_config, monkeypatch):
    import time

    import ferryman.connectors.sources.postgres as pgmod

    _exec(cdc_pg_config, "CREATE TABLE public.t (id int PRIMARY KEY)")
    _, cp = _drain(cdc_pg_config, {"slot": SLOT}, stream="t")
    _exec(cdc_pg_config, "INSERT INTO public.t SELECT generate_series(1, 40)")
    monkeypatch.setattr(pgmod, "_CDC_DRAIN_TIMEOUT", 2.0)
    src = PostgresSource()
    src.connect(cdc_pg_config)
    try:
        read = []
        for record in src.extract("t", read_of({"slot": SLOT, "lsn": cp["lsn"]})):
            read.append(record.data["id"])
            time.sleep(0.1)
    finally:
        src.close()
    assert read == list(range(1, 41))


def test_a_run_the_server_sends_nothing_fails(monkeypatch):
    import ferryman.connectors.sources.postgres as pgmod

    src, rcur, _ = _mocked_drain(monkeypatch, [False])
    rcur.read_message.return_value = None
    monkeypatch.setattr(pgmod, "_CDC_DRAIN_TIMEOUT", 0.05)
    monkeypatch.setattr(pgmod.select, "select", lambda *a: None)
    with pytest.raises(RuntimeError, match="got no further than the last one"):
        list(src.extract("t", read_of({"slot": "dr_slot_x", "lsn": 5})))
