import json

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


def _exported(api, client, tmp_path):
    crm = _connection(client, "crm")
    warehouse = _connection(client, "warehouse", roles=("destination",), config={**PG, "dbname": "dw"})
    _pipeline(client, "orders", crm, warehouse)
    assert main(["export", str(tmp_path)], connect=lambda: api) == 0


def test_plan_of_what_was_exported_says_nothing_changes_and_exits_0(api, client, tmp_path, capsys):
    _exported(api, client, tmp_path)
    capsys.readouterr()
    assert main(["plan", str(tmp_path)], connect=lambda: api) == 0
    out, err = capsys.readouterr()
    assert (
        out
        == "Plan: 0 to create, 0 to update, 0 to replace, 0 to rename, 0 to change status; 3 unchanged, 0 unmanaged.\n"
    )
    assert err == ""


def test_plan_with_a_change_lists_it_and_exits_2(api, client, tmp_path, capsys, mocker):
    # Pre-flight connects to the source and the destination; these databases are not there.
    mocker.patch("ferryman.api.pipelines._source_stream_problem", return_value=(None, []))
    mocker.patch("ferryman.api.pipelines._destination_problem", return_value=None)
    _exported(api, client, tmp_path)
    path = tmp_path / "pipelines" / "orders.yaml"
    path.write_text(path.read_text().replace("schedule_type:", "max_retries: 5\n  schedule_type:"))
    capsys.readouterr()
    assert main(["plan", str(tmp_path)], connect=lambda: api) == 2
    assert capsys.readouterr().out.splitlines()[:2] == ["update     Pipeline orders", "    max_retries: 3 -> 5"]
    assert main(["plan", "--verbose", str(tmp_path)], connect=lambda: api) == 2
    assert "unchanged  Connection crm" in capsys.readouterr().out.splitlines()


def test_plan_as_json_is_one_document_on_stdout(api, client, tmp_path, capsys):
    _exported(api, client, tmp_path)
    (tmp_path / "connections" / "crm.yaml").unlink()
    capsys.readouterr()
    # A pipeline may name a connection the files do not hold, while the deployment has it.
    assert main(["plan", "--json", str(tmp_path)], connect=lambda: api) == 0
    out, err = capsys.readouterr()
    answer = json.loads(out)
    assert answer["summary"] == {
        "create": 0,
        "update": 0,
        "replace": 0,
        "rename": 0,
        "status": 0,
        "unchanged": 2,
        "unmanaged": 1,
        "errors": 0,
        "unchecked": 0,
    }
    assert {c["name"]: c["action"] for c in answer["changes"]}["crm"] == "unmanaged"
    assert err == ""


def test_plan_of_files_that_are_not_valid_asks_nothing_of_the_api(tmp_path, capsys):
    (tmp_path / "bad.yaml").write_text("apiVersion: ferryman/v1\nkind: Table\n")
    assert main(["plan", str(tmp_path)], connect=_fails) == 1
    out, err = capsys.readouterr()
    assert out == ""
    assert err == f"ferryman: {tmp_path / 'bad.yaml'}: document 1: kind must be Connection or Pipeline\n"


def test_plan_strict_exits_1_for_what_could_not_be_checked(api_as, client, tmp_path, capsys):
    api = api_as()
    _exported(api, client, tmp_path)
    path = tmp_path / "pipelines" / "orders.yaml"
    path.write_text(path.read_text().replace("schedule_type:", "max_retries: 5\n  schedule_type:"))
    path.write_text(path.read_text().replace("max_retries: 5", "type_change: REBUILD"))
    viewer = api_as(["connections:view", "pipelines:view", "runs:view"])
    assert main(["plan", str(tmp_path)], connect=lambda: viewer) == 2
    assert main(["plan", "--strict", str(tmp_path)], connect=lambda: viewer) == 1
    assert "not checked: pre-flight: the key may not ask" in capsys.readouterr().out
