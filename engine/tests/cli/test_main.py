import pytest

import ferryman
from ferryman.cli.__main__ import main
from ferryman.cli.client import ApiError
from tests.cli.test_export import PG, _connection, _pipeline


def _fails():
    raise ApiError("Set FERRYMAN_URL to the API's address")


def test_export_writes_the_files_and_says_which(api, client, tmp_path, capsys):
    crm = _connection(client, "crm")
    warehouse = _connection(client, "warehouse", roles=("destination",), config={**PG, "dbname": "dw"})
    _pipeline(client, "orders", crm, warehouse)
    assert main(["export", str(tmp_path)], connect=lambda: api) == 0
    out, err = capsys.readouterr()
    assert out.splitlines() == [
        "connections/crm.yaml",
        "connections/warehouse.yaml",
        "pipelines/orders.yaml",
        f"Wrote 2 connections and 1 pipeline to {tmp_path}.",
        "The files name these secrets, to be set where they are applied:",
        "  CRM__PASSWORD",
        "  WAREHOUSE__PASSWORD",
    ]
    assert err == ""
    assert (tmp_path / "pipelines" / "orders.yaml").is_file()
    assert PG["password"] not in out and "kv:" not in out and "drk_" not in out


def test_export_of_an_empty_deployment_says_so(api, tmp_path, capsys):
    assert main(["export", str(tmp_path)], connect=lambda: api) == 0
    assert capsys.readouterr().out.splitlines() == [f"Wrote 0 connections and 0 pipelines to {tmp_path}."]


def test_export_leaves_a_directory_that_is_not_empty_unless_forced(api, client, tmp_path, capsys):
    _connection(client, "crm")
    (tmp_path / "notes.txt").write_text("mine")
    assert main(["export", str(tmp_path)], connect=lambda: api) == 1
    out, err = capsys.readouterr()
    assert out == ""
    assert err == f"ferryman: {tmp_path} is not empty; export into an empty directory, or pass --force\n"
    assert main(["export", "--force", str(tmp_path)], connect=lambda: api) == 0


def test_a_refusal_is_one_line_on_stderr_and_exit_1(tmp_path, capsys):
    assert main(["export", str(tmp_path)], connect=_fails) == 1
    out, err = capsys.readouterr()
    assert (out, err) == ("", "ferryman: Set FERRYMAN_URL to the API's address\n")
    assert list(tmp_path.iterdir()) == []


@pytest.mark.parametrize("argv", [[], ["export"], ["apply-everything", "x"], ["export", "a", "b"]])
def test_a_command_that_is_not_one_exits_1_never_2(argv, capsys):
    # 2 means a plan with changes: a CI step must not read a typo as one.
    assert main(argv, connect=_fails) == 1
    assert "usage: ferryman" in capsys.readouterr().err


def test_help_and_version_exit_0(capsys):
    assert main(["--help"], connect=_fails) == 0
    assert "export" in capsys.readouterr().out
    assert main(["--version"], connect=_fails) == 0
    assert capsys.readouterr().out == f"ferryman {ferryman.VERSION}\n"
