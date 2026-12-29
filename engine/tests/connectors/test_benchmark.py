import hashlib
import json
import sys
from pathlib import Path

import psycopg2
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts"))
import benchmark  # noqa: E402


def _quiet(_message: str) -> None:
    pass


def _target(pg_config, table):
    return benchmark.read("postgres", pg_config, benchmark.DESTINATION_NAMESPACE, table)


def _source(pg_config):
    return benchmark.read("postgres", pg_config, benchmark.SOURCE_NAMESPACE, benchmark.TABLE)


def _change_target(pg_config, statement):
    conn = psycopg2.connect(**pg_config)
    with conn, conn.cursor() as cur:
        cur.execute(statement)
        assert cur.rowcount == 1
    conn.close()


def test_the_rows_are_the_same_on_every_machine():
    # The guide publishes results by this dataset: a change to row() is a change to that page.
    digest = hashlib.sha256()
    for i in range(1, 1001):
        digest.update(repr(benchmark.row(i)).encode())
    assert digest.hexdigest() == "7dbf8d1235b6dad9a380eeb5bcbfeeb8222f25e4c8609555d493ea3a65bc6247"


def test_a_benchmark_times_five_runs_and_finds_every_row(pg_config):
    result = benchmark.benchmark(("postgres", pg_config), ("postgres", pg_config), 300, say=_quiet)

    assert [r["rows_read"] for r in result["runs"]][:3] == [300, 300, 300]
    assert result["runs"][0]["rows_inserted"] == 300
    assert result["runs"][4]["rows_read"] == 303
    assert result["rows_changed"] == 6
    assert [(c["table"], c["source_rows"], c["target_rows"], c["matches"]) for c in result["checks"]] == [
        (benchmark.FULL, 303, 303, True),
        (benchmark.INCREMENTAL, 303, 303, True),
    ]
    assert "every row and value matches the source" in benchmark.as_markdown(result)


def test_the_comparison_finds_what_a_copy_got_wrong(pg_config):
    benchmark.benchmark(("postgres", pg_config), ("postgres", pg_config), 300, say=_quiet)
    full = f'"{benchmark.DESTINATION_NAMESPACE}"."{benchmark.FULL}"'
    assert benchmark.row(4)[-1] is None
    assert benchmark.row(11)[7] is not None
    # A NULL that became an empty text, a float one step away and a row gone.
    _change_target(pg_config, f"UPDATE {full} SET note = '' WHERE id = 4")
    _change_target(pg_config, f"UPDATE {full} SET discount = discount + 1e-16 WHERE id = 11 AND discount < 0.5")
    _change_target(pg_config, f"DELETE FROM {full} WHERE id = 20")

    check = benchmark.compare(_source(pg_config), _target(pg_config, benchmark.FULL), benchmark.FULL)

    assert not check.matches
    assert (check.different, check.missing, check.unexpected) == (2, 1, 0)
    assert check.examples == [
        "id 4 differs in note",
        "id 11 differs in discount",
        "id 20 is missing from the target",
    ]
    untouched = benchmark.compare(_source(pg_config), _target(pg_config, benchmark.INCREMENTAL), "")
    assert untouched.matches


def test_the_comparison_counts_rows_only_the_target_has():
    source = [(1, "a"), (3, "c")]
    target = [(0, "z"), (1, "a"), (2, "b"), (3, "c"), (3, "c"), (4, "d")]

    check = benchmark.compare(iter(source), iter(target), "t")

    assert (check.source_rows, check.target_rows) == (2, 6)
    assert (check.different, check.missing, check.unexpected) == (0, 0, 4)
    assert not check.matches


def test_a_mismatch_fails_the_command(pg_config, tmp_path, monkeypatch, capsys):
    settings = tmp_path / "settings.json"
    settings.write_text(json.dumps(pg_config))
    arguments = ["--rows", "50", "--source-settings", str(settings), "--destination-settings", str(settings)]
    assert benchmark.main(arguments) == 0

    read = benchmark.read

    def one_short(db, config, namespace, table):
        rows = read(db, config, namespace, table)
        if namespace == benchmark.DESTINATION_NAMESPACE:
            next(rows)
        return rows

    monkeypatch.setattr(benchmark, "read", one_short)
    assert benchmark.main(arguments) == 1
    assert "DOES NOT MATCH THE SOURCE" in capsys.readouterr().out


def test_a_namespace_holding_anything_else_stops_it_before_a_run(pg_config):
    conn = psycopg2.connect(**pg_config)
    with conn, conn.cursor() as cur:
        cur.execute(f'CREATE SCHEMA "{benchmark.DESTINATION_NAMESPACE}"')
        cur.execute(f'CREATE TABLE "{benchmark.DESTINATION_NAMESPACE}"."_dr_staging_someone_elses" (id int)')
        cur.execute(f'CREATE SCHEMA "{benchmark.SOURCE_NAMESPACE}"')
        cur.execute(f'CREATE TABLE "{benchmark.SOURCE_NAMESPACE}"."{benchmark.TABLE}" (id int)')

    with pytest.raises(SystemExit, match="_dr_staging_someone_elses"):
        benchmark.benchmark(("postgres", pg_config), ("postgres", pg_config), 10, say=_quiet)

    with conn, conn.cursor() as cur:
        cur.execute(f'SELECT count(*) FROM "{benchmark.DESTINATION_NAMESPACE}"."_dr_staging_someone_elses"')
        cur.execute("SELECT to_regclass(%s)", (f"{benchmark.SOURCE_NAMESPACE}.{benchmark.TABLE}",))
        assert cur.fetchone()[0] is not None  # an earlier benchmark's table is still there
    conn.close()


def test_files_into_a_delta_table_are_timed_and_found(tmp_path):
    # A folder of Parquet files and a Delta table, on the emulator the script starts itself.
    with benchmark.server("parquet") as stored:
        result = benchmark.benchmark(("parquet", stored), ("delta", stored), 300, say=_quiet)

        assert [r["name"] for r in result["runs"]][3:] == [
            "Incremental, 1% of the rows new",
            "Full load, 1% of the rows new",
        ]
        assert [r["rows_read"] for r in result["runs"]] == [300, 300, 300, 3, 303]
        assert [(c["table"], c["source_rows"], c["target_rows"], c["matches"]) for c in result["checks"]] == [
            (benchmark.FULL, 303, 303, True),
            (benchmark.INCREMENTAL, 303, 303, True),
        ]

        # Anything else in the container stops the next one before it deletes a file.
        with benchmark._container(stored) as container:
            container.upload_blob("someone/elses.parquet", b"x")
        with pytest.raises(SystemExit, match="someone/elses.parquet"):
            benchmark.benchmark(("parquet", stored), ("delta", stored), 10, say=_quiet)
        with benchmark._container(stored) as container:
            assert any(name.startswith(f"{benchmark.FULL}/") for name in container.list_blob_names())


def test_a_file_whose_rows_all_lack_a_value_keeps_its_columns_type():
    # Two rows, so the file of new rows is row 3 alone, which has no discount: the column is
    # still a float there, and the incremental run that reads it finds the folder's columns.
    with benchmark.server("parquet") as stored:
        result = benchmark.benchmark(("parquet", stored), ("delta", stored), 2, say=_quiet)

    assert benchmark.row(3)[benchmark.NAMES.index("discount")] is None
    assert [r["rows_read"] for r in result["runs"]] == [2, 2, 2, 1, 3]
    assert all(c["matches"] for c in result["checks"])


def test_only_the_emulators_account_is_sent_to_the_emulator(mocker):
    # A real account on the other side of a benchmark keeps its endpoint check, its pool and
    # its sign-in: only the emulator's own account is redirected.
    from ferryman.connectors import object_store
    from ferryman.connectors.destinations import azure_blob as blob_destination
    from ferryman.connectors.destinations.azure_blob import AzureBlobDestination

    checked = mocker.patch.object(blob_destination, "check_endpoint", return_value="checked for real")
    mocker.patch.object(object_store, "proxied", return_value=True)
    mocker.patch.object(object_store, "pinned_pool", return_value="a real pool")
    theirs = "someoneelses.blob.core.windows.net"
    with benchmark.server("delta") as stored:
        ours = f"{stored['account']}.blob.core.windows.net"
        assert blob_destination.check_endpoint(theirs, 443, destination=True, https=True) == "checked for real"
        checked.assert_called_once_with(theirs, 443, destination=True, https=True)
        assert blob_destination.check_endpoint(ours, 443, destination=True, https=True).address == "192.0.2.10"
        assert (object_store.proxied(theirs), object_store.proxied(ours)) == (True, False)
        assert object_store.pinned_pool(theirs, "203.0.113.5") == "a real pool"
        assert object_store.pinned_pool(ours, "192.0.2.10").scheme == "http"

        real = AzureBlobDestination()
        real._account, real._sas, real._container = "someoneelses", "sv=1&sig=x", "held"
        emulated = AzureBlobDestination()
        emulated._account, emulated._sas, emulated._container = stored["account"], "sv=1&sig=x", "held"
        assert real._location("orders")[1]["azure_storage_endpoint"] == "https://someoneelses.blob.core.windows.net"
        assert emulated._location("orders")[1]["azure_storage_endpoint"].startswith("http://")


def test_a_source_with_a_change_read_gets_one(mysql_config, pg_config):
    result = benchmark.benchmark(("mysql", mysql_config), ("postgres", pg_config), 300, say=_quiet)

    names = [r["name"] for r in result["runs"]]
    assert names[3] == "Change read, first run"
    assert names[6] == "Change read, 2% of the rows new or changed"
    assert [result["runs"][i]["rows_read"] for i in (3, 6)] == [300, 6]
    assert [(c["table"], c["target_rows"], c["matches"]) for c in result["checks"]] == [
        (benchmark.FULL, 303, True),
        (benchmark.INCREMENTAL, 303, True),
        (benchmark.CHANGES, 303, True),
    ]

    without = benchmark.benchmark(("mysql", mysql_config), ("postgres", pg_config), 50, say=_quiet, changes=False)
    assert len(without["runs"]) == 5
    assert [c["table"] for c in without["checks"]] == [benchmark.FULL, benchmark.INCREMENTAL]
