import re
import unicodedata
import uuid

import pytest
import sqlalchemy as sa
from sqlalchemy.orm import Session

from ferryman.cli.client import ApiError
from ferryman.cli.export import ExportError, _file_mark, _stem, _variable, documents, write
from ferryman.cli.files import Document, load
from ferryman.db.models.connection import Connection
from tests.api.conftest import login

PG = {"host": "db.internal", "dbname": "app", "user": "reader", "password": "hunter2"}
AZURE = {"directory_id": "11111111-2222-3333-4444-555555555555", "client_id": "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee"}
LOSS = {
    "column": "at",
    "kind": "FRACTION_CUT",
    "from": "timestamp(7) without time zone",
    "to": "timestamp without time zone",
    "key": False,
}


def _made(answer) -> dict:
    assert answer.status_code in (200, 201), answer.text
    return answer.json()


def _connection(client, name, roles=("source",), config=PG, **over) -> dict:
    body = {"name": name, "roles": list(roles), "connector": "postgres", "config": config, **over}
    return _made(client.post("/connections", json=body))


def _pipeline(client, name, source, destination, **over) -> dict:
    body = {
        "name": name,
        "source_connection_id": source["id"],
        "destination_connection_id": destination["id"],
        "stream": name,
        "read_strategy": "INCREMENTAL",
        "write_mode": "MERGE",
        "delete_strategy": "IGNORE",
        "primary_key_columns": ["id"],
        "read_config": {"cursor_column": "updated_at"},
        "schedule_type": "FIXED_INTERVAL",
        "schedule_config": {"interval_seconds": 900},
        **over,
    }
    return _made(client.post("/pipelines", json=body))


def _by_name(found: list[Document], kind: str) -> dict[str, Document]:
    return {d.name: d for d in found if d.kind == kind}


@pytest.fixture
def deployment(client, user):
    # What the app would have made, as the admin.
    login(client, user)
    analysts = _made(client.post("/teams", json={"name": "Analysts"}))
    member = _made(client.post("/teams", json={"name": "Member"}))
    credential = _made(
        client.post(
            "/cloud-credentials",
            json={"name": "entra", "provider": "azure", "settings": AZURE, "secret": "cloud-secret"},
        )
    )
    crm = _connection(client, "crm", max_concurrent_runs=4, access_teams=[member["id"], analysts["id"]])
    warehouse = _connection(client, "warehouse", roles=("destination",), config={**PG, "dbname": "dw", "port": 5433})
    both = _connection(
        client, "both ways", roles=("source", "destination"), config={**PG, "dbname": "ops"}, access_teams=[]
    )
    _connection(
        client,
        "azure",
        config={"host": "prod.postgres.database.azure.com", "dbname": "app", "user": "app", "sslmode": "require"},
        cloud_credential_id=credential["id"],
    )
    _made(client.post(f"/connections/{warehouse['id']}/pause"))
    _pipeline(client, "orders", crm, warehouse)
    refunds = _pipeline(
        client,
        "refunds",
        crm,
        warehouse,
        description="Refunds, hourly",
        read_config={"cursor_column": "updated_at", "namespace": "billing"},
        target_config={"namespace": "archive", "table": "refunds_copy"},
        type_change="REBUILD",
        lineage_columns=["run_id"],
        max_retries=5,
        retry_delay_seconds=30,
        run_timeout_seconds=600,
        max_rows_per_run=1000,
        acknowledged_data_loss=[LOSS],
    )
    _made(client.post(f"/pipelines/{refunds['id']}/disable"))
    return {"crm": crm, "warehouse": warehouse, "both": both, "refunds": refunds, "member": member}


def test_what_is_exported_is_read_back_as_the_same_documents(api, deployment, tmp_path):
    found = documents(api)
    write(found, tmp_path / "files", force=False)
    assert load(tmp_path / "files") == found
    assert [(d.kind, d.name) for d in found] == [
        ("Connection", "azure"),
        ("Connection", "both ways"),
        ("Connection", "crm"),
        ("Connection", "warehouse"),
        ("Pipeline", "orders"),
        ("Pipeline", "refunds"),
    ]


def test_each_object_gets_a_file_of_its_own(api, deployment, tmp_path):
    paths = write(documents(api), tmp_path, force=False)
    assert [str(p.relative_to(tmp_path)) for p in paths] == [
        "connections/azure.yaml",
        f"connections/both-ways-{_file_mark('both ways')}.yaml",
        "connections/crm.yaml",
        "connections/warehouse.yaml",
        "pipelines/orders.yaml",
        "pipelines/refunds.yaml",
    ]


def test_a_connection_is_written_as_its_create_body_with_names(api, deployment):
    connections = _by_name(documents(api), "Connection")
    assert connections["crm"] == Document(
        kind="Connection",
        name="crm",
        spec={
            "roles": ["source"],
            "connector": "postgres",
            "config": {"host": "db.internal", "dbname": "app", "user": "reader", "password": {"env": "CRM__PASSWORD"}},
            "access_teams": ["Analysts", "Member"],
            "max_concurrent_runs": 4,
        },
    )
    assert connections["both ways"].spec["access_teams"] == []
    assert re.fullmatch(r"BOTH_WAYS_PASSWORD_[0-9A-F]{16}", connections["both ways"].spec["config"]["password"]["env"])
    assert "access_teams" not in connections["warehouse"].spec
    assert "max_concurrent_runs" not in connections["warehouse"].spec


def test_a_secret_is_named_and_never_written(api, deployment, tmp_path):
    written = "".join(p.read_text() for p in write(documents(api), tmp_path, force=False))
    assert "hunter2" not in written
    assert "cloud-secret" not in written
    assert "kv:" not in written


def test_nothing_of_the_deployment_s_own_is_written(api, deployment, tmp_path):
    written = "".join(p.read_text() for p in write(documents(api), tmp_path, force=False))
    for made in deployment.values():
        assert made["id"] not in written
    for answer_only in ("database_key", "usable", "last_run", "held_by", "writes_to", "data_loss_un", "a@b.com"):
        assert answer_only not in written


def test_a_cloud_credential_is_written_by_its_name(api, deployment):
    azure = _by_name(documents(api), "Connection")["azure"]
    assert azure.spec["cloud_credential"] == "entra"
    assert "password" not in azure.spec["config"]


def _store(client, **over) -> dict:
    body = {
        "name": "Prod vault",
        "type": "azure_key_vault",
        "settings": {"vault": "prod-vault"},
        "sign_in": "host",
        "allowed_names": ["crm-*"],
        "access_teams": None,
        **over,
    }
    return _made(client.post("/secret-stores", json=body))


def _named(store: dict, secret: str) -> str:
    return f"store:{uuid.UUID(store['id']).hex}/{secret}"


def test_a_secret_read_from_a_store_is_written_by_both_names(api, client, user):
    login(client, user)
    store = _store(client, access_teams=[])
    _connection(client, "crm", config={**PG, "password": _named(store, "crm-password")})
    (crm,) = documents(api)
    assert crm.spec["config"]["password"] == {"store": "Prod vault", "secret": "crm-password"}


def test_a_status_is_written_only_when_it_is_not_active(api, deployment):
    found = documents(api)
    assert {d.name: d.status for d in found} == {
        "azure": None,
        "both ways": None,
        "crm": None,
        "warehouse": "PAUSED",
        "orders": None,
        "refunds": "DISABLED",
    }


def test_a_pipeline_names_its_connections_and_leaves_out_what_is_the_default(api, deployment):
    pipelines = _by_name(documents(api), "Pipeline")
    assert pipelines["orders"].spec == {
        "source": "crm",
        "destination": "warehouse",
        "stream": "orders",
        "read_strategy": "INCREMENTAL",
        "write_mode": "MERGE",
        "delete_strategy": "IGNORE",
        "primary_key_columns": ["id"],
        "read_config": {"cursor_column": "updated_at"},
        "schedule_type": "FIXED_INTERVAL",
        "schedule_config": {"interval_seconds": 900},
    }


def test_a_pipeline_s_own_settings_are_written(api, deployment):
    refunds = _by_name(documents(api), "Pipeline")["refunds"].spec
    assert refunds["description"] == "Refunds, hourly"
    assert refunds["read_config"] == {"cursor_column": "updated_at", "namespace": "billing"}
    assert refunds["target_config"] == {"namespace": "archive", "table": "refunds_copy"}
    assert refunds["type_change"] == "REBUILD"
    assert refunds["lineage_columns"] == ["run_id"]
    assert (refunds["max_retries"], refunds["retry_delay_seconds"]) == (5, 30)
    assert (refunds["run_timeout_seconds"], refunds["max_rows_per_run"]) == (600, 1000)
    # What was accepted, without who and when.
    assert refunds["acknowledged_data_loss"] == [LOSS]


def test_an_accepted_key_is_written_as_its_kind(api, deployment, client):
    _pipeline(client, "late_orders", deployment["crm"], deployment["warehouse"], accept_unverified_key="NO_SOURCE_KEY")
    # Which acceptance it is, without who and when.
    assert _by_name(documents(api), "Pipeline")["late_orders"].spec["accept_unverified_key"] == "NO_SOURCE_KEY"


def test_a_team_that_no_longer_exists_is_left_out(api, deployment, api_engine):
    gone = str(uuid.uuid4())
    with Session(api_engine) as session:
        session.execute(
            sa.update(Connection)
            .where(Connection.id == uuid.UUID(deployment["crm"]["id"]))
            .values(access_teams=[deployment["member"]["id"], gone])
        )
        session.commit()
    assert _by_name(documents(api), "Connection")["crm"].spec["access_teams"] == ["Member"]


def test_a_variable_is_named_for_its_connection_and_setting(api, client):
    for name in ("crm", "eu_prod_2"):
        _connection(client, name)
    variables = {d.name: d.spec["config"]["password"]["env"] for d in documents(api)}
    assert variables == {"crm": "CRM__PASSWORD", "eu_prod_2": "EU_PROD_2__PASSWORD"}


def test_a_name_that_is_not_its_variable_s_letter_for_letter_gets_a_mark_of_its_own(api, client):
    # Two names can give one variable (eu-prod, eu prod, EU_PROD). Whichever exist, each has a
    # name no other could have, so a variable an environment sets is never read for another.
    for name in ("9 lives", "données", "eu prod", "eu-prod", "EU_PROD", "Warehouse"):
        _connection(client, name)
    variables = {d.name: d.spec["config"]["password"]["env"] for d in documents(api)}
    assert len(set(variables.values())) == 6
    for name, stem in [
        ("9 lives", "_9_LIVES"),
        ("données", "DONN_ES"),
        ("eu prod", "EU_PROD"),
        ("eu-prod", "EU_PROD"),
        ("EU_PROD", "EU_PROD"),
        ("Warehouse", "WAREHOUSE"),
    ]:
        assert re.fullmatch(rf"{stem}_PASSWORD_[0-9A-F]{{16}}", variables[name]), (name, variables[name])


def test_a_variable_does_not_change_when_another_connection_comes_or_goes(api, client):
    first = _connection(client, "eu-prod")
    (alone,) = (d.spec["config"]["password"]["env"] for d in documents(api))
    _connection(client, "eu prod")
    both = {d.name: d.spec["config"]["password"]["env"] for d in documents(api)}
    assert both["eu-prod"] == alone
    assert client.delete(f"/connections/{first['id']}").status_code == 204
    (left,) = (d.spec["config"]["password"]["env"] for d in documents(api))
    assert left == both["eu prod"] != alone


@pytest.mark.parametrize(
    "one, other",
    [
        (("crm", "password"), ("crm_", "password")),
        (("crm", "password"), ("crm__", "password")),
        (("ferryman_api", "key"), ("connection_ferryman_api", "key")),
        (("warehouse", "private_key"), ("warehouse_private", "key")),
        (("a", "b__c"), ("a__b", "c")),
        (("eu-prod", "password"), ("eu prod", "password")),
        (("Warehouse", "password"), ("warehouse", "password")),
        # Alike once cleaned, and alike in the first eight digits of their marks.
        (
            ("eu prod data_warehouse.north.region_team-etl_app db", "password"),
            ("eu prod_data warehouse north.region.team etl-app_db", "password"),
        ),
    ],
)
def test_no_two_secrets_share_a_variable_whichever_exist(one, other):
    # The name is worked out from the one connection and setting, with nothing else to see: so
    # it is the same alone, beside the other, and after the other is gone.
    assert _variable(*one) != _variable(*other)


@pytest.mark.parametrize("connection", ["ferryman", "ferryman_api", "Ferryman API"])
def test_a_variable_is_never_one_the_command_or_the_server_reads(connection):
    assert not _variable(connection, "key").startswith("FERRYMAN_")


def test_a_connection_the_key_may_not_use_is_still_exported(api_as, client, tmp_path):
    api = api_as(["connections:view", "pipelines:view", "runs:view"])
    _connection(client, "admins only", access_teams=[])
    (only,) = documents(api)
    assert (only.name, only.spec["access_teams"]) == ("admins only", [])


def test_a_key_that_may_not_see_connections_is_refused_in_the_api_s_words(api_as):
    with pytest.raises(ApiError, match="Missing permission: connections:view"):
        documents(api_as(["pipelines:view", "runs:view"]))


SPEC = {"roles": ["source"], "connector": "postgres", "config": {}}


def test_file_names_stay_inside_the_directory_and_apart(tmp_path):
    names = ["a/b", "../up", "..", "Orders", "orders", "ORDERS", "né", "", ".hidden", "a b", "a-b", "eu_prod.2"]
    paths = write([Document("Connection", name, SPEC) for name in names], tmp_path, force=False)
    assert all(p.parent == tmp_path / "connections" and p.is_file() for p in paths)
    assert len({unicodedata.normalize("NFC", p.name).casefold() for p in paths}) == len(paths)
    stems = dict(zip(names, (p.stem for p in paths)))
    # A name that is its own file name, letter for letter and on any disk, is that.
    assert (stems["orders"], stems["a-b"], stems["eu_prod.2"]) == ("orders", "a-b", "eu_prod.2")
    # Any other carries a mark of its own.
    for name, start in [("a/b", "a-b"), ("../up", "up"), ("..", "unnamed"), ("Orders", "Orders"), ("né", "né")]:
        assert re.fullmatch(rf"{start}-[0-9a-f]{{16}}", stems[name]), (name, stems[name])


def test_a_file_s_name_is_its_object_s_whichever_others_exist(tmp_path):
    # A forced export after another object came or went writes each object over its own file:
    # were names told apart by their order, one would be written twice and the files refused.
    spec = {**SPEC, "config": {"host": "h", "dbname": "d", "user": "u"}}
    one = [Document("Connection", "orders", spec)]
    both = [Document("Connection", "Orders", spec), *one]
    write(one, tmp_path, force=False)
    write(both, tmp_path, force=True)
    assert sorted(d.name for d in load(tmp_path)) == ["Orders", "orders"]
    write(both, tmp_path, force=True)
    assert len(list((tmp_path / "connections").iterdir())) == 2


def test_a_directory_with_something_in_it_is_left_alone(tmp_path):
    (tmp_path / "notes.txt").write_text("mine")
    with pytest.raises(ExportError) as refused:
        write([], tmp_path, force=False)
    assert str(refused.value) == f"{tmp_path} is not empty; export into an empty directory, or pass --force"
    assert sorted(p.name for p in tmp_path.iterdir()) == ["notes.txt"]


def test_force_writes_into_a_directory_with_something_in_it(tmp_path):
    (tmp_path / "notes.txt").write_text("mine")
    (path,) = write([Document("Connection", "crm", SPEC)], tmp_path, force=True)
    assert path.is_file()
    assert (tmp_path / "notes.txt").read_text() == "mine"


def test_a_file_where_the_directory_should_be_is_said(tmp_path):
    (tmp_path / "files").write_text("x")
    with pytest.raises(ExportError, match="is not a directory"):
        write([], tmp_path / "files", force=False)


def test_a_long_name_is_a_file_name_the_disk_takes(tmp_path):
    names = ["n" * 255, "n" * 254 + "m", "数" * 255]
    paths = write([Document("Connection", name, SPEC) for name in names], tmp_path, force=False)
    assert all(len(p.name.encode()) <= 255 and p.is_file() for p in paths)
    assert len({p.name for p in paths}) == 3


def test_a_directory_is_made_even_for_nothing(tmp_path):
    assert write([], tmp_path / "new" / "files", force=False) == []
    assert load(tmp_path / "new" / "files") == []


def test_a_plain_name_is_never_another_s_marked_one(tmp_path):
    spec = {**SPEC, "config": {"host": "h", "dbname": "d", "user": "u"}}
    marked = f"a-b-{_file_mark('a b')}"
    both = [Document("Connection", name, spec) for name in ("a b", marked)]
    paths = write(both, tmp_path, force=False)
    assert len(set(paths)) == 2
    write(both, tmp_path, force=True)
    assert sorted(d.name for d in load(tmp_path)) == ["a b", marked]


def test_two_objects_are_never_written_to_one_file(tmp_path, monkeypatch):
    # Whatever the naming comes to, one document is never written over another and both reported.
    monkeypatch.setattr("ferryman.cli.export._stem", lambda name: "same")
    with pytest.raises(ExportError, match="Connection b would be written over Connection a"):
        write([Document("Connection", name, SPEC) for name in ("a", "b")], tmp_path, force=False)
    assert not (tmp_path / "connections").exists()


@pytest.mark.parametrize(
    "name, start",
    [
        ("con", "con"),
        ("nul", "nul"),
        ("aux", "aux"),
        ("prn", "prn"),
        ("com1", "com1"),
        ("lpt9", "lpt9"),
        # What comes before the first dot is the device, whatever follows it.
        ("con.eu", "con-eu"),
        ("NUL.orders.v2", "NUL-orders.v2"),
        ("Con.a b", "Con-a-b"),
    ],
)
def test_a_name_windows_keeps_for_a_device_is_never_a_file_s_name(name, start):
    # con.yaml and con.eu-….yaml cannot be made, or checked out of a repository, on Windows.
    assert re.fullmatch(rf"{re.escape(start)}-[0-9a-f]{{16}}", _stem(name))


@pytest.mark.parametrize("name", ["console", "com10", "contacts", "null"])
def test_a_name_that_only_begins_like_a_device_is_plain(name):
    assert _stem(name) == name


def test_a_connection_renamed_while_the_deployment_is_read_is_said(api, client, monkeypatch):
    # Three requests are not one moment: the pipelines would name a connection no file has.
    crm = _connection(client, "crm")
    _pipeline(
        client, "orders", crm, _connection(client, "warehouse", roles=("destination",), config={**PG, "dbname": "dw"})
    )
    read = api.get_list

    def renaming(path):
        rows = read(path)
        if path == "connections":
            stored = client.get(f"/connections/{crm['id']}").json()
            _made(client.patch(f"/connections/{crm['id']}", json={"name": "crm2", "config": stored["config"]}))
        return rows

    monkeypatch.setattr(api, "get_list", renaming)
    with pytest.raises(ExportError) as refused:
        documents(api)
    assert str(refused.value) == (
        "Pipeline orders reads from crm2, which was crm when the connections were read a moment before: "
        "the deployment changed meanwhile. Run the export again"
    )


def test_a_name_passed_to_another_connection_while_the_deployment_is_read_is_said(api, client, monkeypatch):
    # The pipeline's connection is found by its id among those read, never by a name that may
    # since have become another connection's.
    crm = _connection(client, "crm")
    other = _connection(client, "other", config={**PG, "dbname": "elsewhere"})
    _pipeline(
        client, "orders", crm, _connection(client, "warehouse", roles=("destination",), config={**PG, "dbname": "dw"})
    )
    read = api.get_list

    def swapping(path):
        rows = read(path)
        if path == "connections":
            for made, name in ((crm, "between"), (other, "crm"), (crm, "other")):
                stored = client.get(f"/connections/{made['id']}").json()
                _made(client.patch(f"/connections/{made['id']}", json={"name": name, "config": stored["config"]}))
        return rows

    monkeypatch.setattr(api, "get_list", swapping)
    with pytest.raises(ExportError) as refused:
        documents(api)
    assert str(refused.value) == (
        "Pipeline orders reads from other, which was crm when the connections were read a moment before: "
        "the deployment changed meanwhile. Run the export again"
    )
