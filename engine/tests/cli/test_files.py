import textwrap
from pathlib import Path

import pytest
import yaml

from ferryman.cli.files import (
    SECRET_PLACEHOLDER,
    Document,
    FilesError,
    connection_schema_of,
    dump,
    env_name,
    load,
)
from ferryman.connectors.registry import get_registry
from ferryman.secrets import secret_fields

WAREHOUSE = Document(
    kind="Connection",
    name="warehouse",
    spec={
        "roles": ["destination"],
        "connector": "postgres",
        "config": {
            "host": "db.internal",
            "port": 5432,
            "dbname": "analytics",
            "user": "loader",
            "password": {"env": "WAREHOUSE_PASSWORD"},
        },
        "max_concurrent_runs": 4,
    },
)
ORDERS = Document(
    kind="Pipeline",
    name="orders",
    spec={
        "source": "crm",
        "destination": "warehouse",
        "stream": "orders",
        "read_strategy": "INCREMENTAL",
        "write_mode": "MERGE",
        "delete_strategy": "IGNORE",
        "primary_key_columns": ["id"],
        "read_config": {"namespace": "public", "cursor_column": "updated_at"},
        "schedule_type": "SLA_DRIVEN",
        "schedule_config": {"sla_seconds": 3600, "min_interval_seconds": 300},
    },
    status="PAUSED",
)


def _write(directory: Path, name: str, text: str) -> Path:
    path = directory / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(textwrap.dedent(text), encoding="utf-8")
    return path


def _problems(directory: Path) -> list[str]:
    with pytest.raises(FilesError) as refused:
        load(directory)
    return refused.value.problems


def _connection(**over) -> str:
    spec = {**WAREHOUSE.spec, **over}
    return dump(Document(kind="Connection", name="warehouse", spec=spec))


def test_a_connection_and_a_pipeline_are_read_back_as_they_were_written(tmp_path):
    _write(tmp_path, "all.yaml", dump(WAREHOUSE) + "---\n" + dump(ORDERS))
    assert load(tmp_path) == [WAREHOUSE, ORDERS]


def test_a_document_knows_its_file_and_its_place_in_it(tmp_path):
    path = _write(tmp_path, "all.yaml", dump(WAREHOUSE) + "---\n" + dump(ORDERS))
    assert [(d.path, d.index) for d in load(tmp_path)] == [(path, 1), (path, 2)]


def test_a_document_is_written_with_its_keys_in_one_order():
    renamed = Document(kind="Pipeline", name="orders", spec=ORDERS.spec, status="PAUSED", previously="sales")
    lines = [line.split(":")[0] for line in dump(renamed).splitlines() if not line.startswith((" ", "-"))]
    assert lines == ["apiVersion", "kind", "name", "previously", "status", "spec"]


def test_yml_files_and_nested_directories_are_read_and_other_files_are_not(tmp_path):
    _write(tmp_path, "connections/warehouse.yml", dump(WAREHOUSE))
    _write(tmp_path, "pipelines/eu/orders.yaml", dump(ORDERS))
    _write(tmp_path, "README.md", "not yaml: [")
    assert {d.name for d in load(tmp_path)} == {"warehouse", "orders"}


def test_an_empty_document_between_separators_is_nothing(tmp_path):
    _write(tmp_path, "all.yaml", "---\n" + dump(WAREHOUSE) + "---\n")
    assert load(tmp_path) == [WAREHOUSE]


def test_a_directory_that_is_not_there_is_said(tmp_path):
    assert _problems(tmp_path / "nowhere") == [f"{tmp_path / 'nowhere'}: not a directory"]


def test_every_problem_is_reported_at_once_with_its_file_and_document(tmp_path):
    path = _write(
        tmp_path,
        "all.yaml",
        """\
        apiVersion: ferryman/v2
        kind: Connection
        name: a
        spec: {}
        ---
        apiVersion: ferryman/v1
        kind: Table
        name: b
        spec: {}
        """,
    )
    problems = _problems(tmp_path)
    assert f"{path}: document 1: apiVersion must be ferryman/v1" in problems
    assert f"{path}: document 2: kind must be Connection or Pipeline" in problems


@pytest.mark.parametrize(
    "text, problem",
    [
        ("- a\n- b\n", "a document is a mapping with apiVersion, kind, name and spec"),
        (dump(WAREHOUSE) + "owner: data\n", "unknown key: owner"),
        (dump(WAREHOUSE).replace("name: warehouse", "name: ' warehouse'"), "name: must not begin or end with a space"),
        (dump(WAREHOUSE).replace("name: warehouse", "name: 12"), "name: Input should be a valid string"),
        (dump(WAREHOUSE).replace("name: warehouse\n", ""), "name: Field required"),
        (dump(WAREHOUSE) + "status: STOPPED\n", "status must be ACTIVE, PAUSED or DISABLED"),
        (dump(WAREHOUSE) + "previously: warehouse\n", "previously: is the name it has now"),
        (dump(WAREHOUSE).split("spec:")[0] + "spec: []\n", "spec must be a mapping"),
        (dump(WAREHOUSE).split("spec:")[0], "spec must be a mapping"),
    ],
)
def test_a_document_that_is_not_one_is_refused(tmp_path, text, problem):
    path = _write(tmp_path, "one.yaml", text)
    assert _problems(tmp_path) == [f"{path}: document 1: {problem}"]


@pytest.mark.parametrize(
    "over, problem",
    [
        ({"owner": "data"}, "spec: unknown key: owner"),
        ({"cloud_credential_id": "00000000-0000-0000-0000-000000000001"}, "spec: unknown key: cloud_credential_id"),
        ({"max_concurrent_runs": 0}, "spec.max_concurrent_runs: Input should be greater than or equal to 1"),
        ({"roles": []}, "spec.roles: List should have at least 1 item after validation, not 0"),
        ({"roles": ["reader"]}, "spec.roles.0: Input should be 'source' or 'destination'"),
        ({"connector": "oracle"}, "spec.connector: Destination connector not found: oracle"),
        ({"connector": "snowflake", "roles": ["source"]}, "spec.connector: Source connector not found: snowflake"),
        ({"cloud_credential": ""}, "spec.cloud_credential: String should have at least 1 character"),
    ],
)
def test_a_connection_the_api_would_refuse_is_refused_naming_the_setting(tmp_path, over, problem):
    path = _write(tmp_path, "one.yaml", _connection(**over))
    assert _problems(tmp_path) == [f"{path}: document 1: {problem}"]


def _with_config(**settings) -> str:
    return _connection(config={**WAREHOUSE.spec["config"], **settings})


def test_a_secret_s_value_is_never_read_from_a_file(tmp_path):
    path = _write(tmp_path, "one.yaml", _with_config(password="hunter2"))
    problems = _problems(tmp_path)
    assert problems == [
        f"{path}: document 1: spec.config.password: a secret's value is never written in a file; "
        "write { env: NAME } and set that variable where the files are applied, "
        "or { store: NAME, secret: NAME } to read it from a secret store"
    ]
    assert "hunter2" not in problems[0]


def test_a_secret_is_named_in_a_secret_store(tmp_path):
    named = {"store": "Prod vault", "secret": "warehouse-password"}
    _write(tmp_path, "one.yaml", _with_config(password=named))
    assert load(tmp_path)[0].spec["config"]["password"] == named


@pytest.mark.parametrize(
    "named",
    [
        {"store": "", "secret": "warehouse-password"},
        {"store": "Prod vault", "secret": "under_score"},
        {"store": "Prod vault", "secret": ""},
        {"store": 7, "secret": "warehouse-password"},
    ],
)
def test_a_store_s_secret_is_named_by_both_names(tmp_path, named):
    path = _write(tmp_path, "one.yaml", _with_config(password=named))
    assert _problems(tmp_path) == [
        f"{path}: document 1: spec.config.password: store names a secret store and secret a secret in it "
        "(letters, digits and hyphens)"
    ]


def test_only_a_secret_is_read_from_a_secret_store(tmp_path):
    path = _write(tmp_path, "one.yaml", _with_config(user={"store": "Prod vault", "secret": "warehouse-user"}))
    assert _problems(tmp_path) == [
        f"{path}: document 1: spec.config.user: only a secret is read from a secret store; write the value"
    ]


@pytest.mark.parametrize("name", ["", "1ST", "MY-PASSWORD", "A B", 5, None])
def test_a_secret_names_a_variable(tmp_path, name):
    path = _write(tmp_path, "one.yaml", _with_config(password={"env": name}))
    assert _problems(tmp_path) == [
        f"{path}: document 1: spec.config.password: env names an environment variable "
        "(letters, digits and underscores, not starting with a digit)"
    ]


def test_only_a_secret_is_read_from_the_environment(tmp_path):
    path = _write(tmp_path, "one.yaml", _with_config(host={"env": "WAREHOUSE_HOST"}))
    assert _problems(tmp_path) == [
        f"{path}: document 1: spec.config.host: only a secret is read from the environment; write the value"
    ]


def test_a_secret_left_empty_is_no_secret(tmp_path):
    _write(tmp_path, "one.yaml", _with_config(password=""))
    assert load(tmp_path)[0].spec["config"]["password"] == ""


@pytest.mark.parametrize(
    "settings, said",
    [
        ({"port": "hunter2"}, "spec.config.port: must be of type integer"),
        ({"user": ["hunter2"]}, "spec.config.user: must be of type string"),
        ({"hostname": "db"}, "spec.config: Additional properties are not allowed ('hostname' was unexpected)"),
        ({"port": 70000}, "spec.config.port: must be at most 65535"),
    ],
)
def test_a_setting_the_connector_refuses_is_refused_without_quoting_it(tmp_path, settings, said):
    # A secret pasted on the wrong line must not be printed back.
    path = _write(tmp_path, "one.yaml", _with_config(**settings))
    assert _problems(tmp_path) == [f"{path}: document 1: {said}"]


def test_a_setting_that_is_not_one_of_its_choices_is_given_them(tmp_path):
    path = _write(tmp_path, "one.yaml", _with_config(sslmode="hunter2"))
    (problem,) = _problems(tmp_path)
    assert problem.startswith(f"{path}: document 1: spec.config.sslmode: must be one of disable, ")
    assert "hunter2" not in problem


@pytest.mark.parametrize(
    "merged",
    [
        "    <<: {host: a.example}\n",
        "    <<: [{host: a.example}, {host: b.example}]\n",
    ],
)
def test_a_merge_key_is_not_read(tmp_path, merged):
    # A merged mapping can set a key a second time, which the twice-written check would not see.
    text = dump(WAREHOUSE).replace("    host: db.internal\n", "    host: db.internal\n" + merged)
    path = _write(tmp_path, "one.yaml", text)
    assert _problems(tmp_path) == [f"{path}: line 10: a merge key (<<) is not read; write the settings out"]


def test_only_true_and_false_are_booleans(tmp_path):
    # YAML 1.1 reads no, on and off as booleans: a column named "no" would become False.
    text = _pipeline(primary_key_columns=["id"]).replace("- id", "- no\n  - on\n  - off\n  - yes")
    _write(tmp_path, "one.yaml", text)
    assert load(tmp_path)[0].spec["primary_key_columns"] == ["no", "on", "off", "yes"]
    _write(tmp_path, "one.yaml", _with_config(connect_timeout=5).replace("connect_timeout: 5", "x: true"))
    assert "'x' was unexpected" in _problems(tmp_path)[0]


def test_hidden_directories_and_files_are_not_read(tmp_path):
    _write(tmp_path, ".github/workflows/ci.yml", "on: push\n")
    _write(tmp_path, ".draft.yaml", "nothing: here\n")
    _write(tmp_path, "connections/warehouse.yaml", dump(WAREHOUSE))
    assert load(tmp_path) == [WAREHOUSE]


def test_a_required_setting_left_out_is_refused(tmp_path):
    config = {k: v for k, v in WAREHOUSE.spec["config"].items() if k != "host"}
    _write(tmp_path, "one.yaml", _connection(config=config))
    (problem,) = _problems(tmp_path)
    assert "'host' is a required property" in problem


def test_a_cloud_credential_takes_the_secret_s_place(tmp_path):
    config = {k: v for k, v in WAREHOUSE.spec["config"].items() if k != "password"}
    _write(tmp_path, "one.yaml", _connection(config={**config, "sslmode": "require"}, cloud_credential="azure"))
    assert load(tmp_path)[0].spec["cloud_credential"] == "azure"


def test_a_cloud_credential_and_a_password_are_not_both_given(tmp_path):
    path = _write(tmp_path, "one.yaml", _connection(cloud_credential="azure"))
    (problem,) = _problems(tmp_path)
    assert problem.startswith(f"{path}: document 1: spec.config: A connection signs in with a password or a cloud")


def _pipeline(**over) -> str:
    return dump(Document(kind="Pipeline", name="orders", spec={**ORDERS.spec, **over}))


@pytest.mark.parametrize(
    "over, problem",
    [
        ({"owner": "data"}, "spec: unknown key: owner"),
        ({"source_connection_id": "00000000-0000-0000-0000-000000000001"}, "spec: unknown key: source_connection_id"),
        ({"name": "other"}, "spec: unknown key: name"),
        ({"source": ""}, "spec.source: String should have at least 1 character"),
        ({"destination": 7}, "spec.destination: Input should be a valid string"),
        ({"max_retries": 11}, "spec.max_retries: Input should be less than or equal to 10"),
        ({"primary_key_columns": "id"}, "spec.primary_key_columns: Input should be a valid list"),
        ({"lineage_columns": ["rid"]}, "spec.lineage_columns.0: Input should be 'run_id' or 'first_seen_at'"),
        ({"read_config": {"options": "typo"}}, "spec.read_config.options: must be a mapping"),
        ({"read_config": {"namespace": ["a"]}}, "spec.read_config.namespace: must be a string"),
    ],
)
def test_a_pipeline_the_api_would_refuse_is_refused_naming_the_setting(tmp_path, over, problem):
    path = _write(tmp_path, "one.yaml", _pipeline(**over))
    assert _problems(tmp_path) == [f"{path}: document 1: {problem}"]


@pytest.mark.parametrize("missing", ["source", "destination", "stream", "schedule_type", "read_strategy"])
def test_a_pipeline_needs_what_create_needs(tmp_path, missing):
    spec = {k: v for k, v in ORDERS.spec.items() if k != missing}
    path = _write(tmp_path, "one.yaml", dump(Document(kind="Pipeline", name="orders", spec=spec)))
    assert _problems(tmp_path) == [f"{path}: document 1: spec.{missing}: Field required"]


def test_a_pipeline_s_accepted_data_loss_is_read(tmp_path):
    loss = [{"column": "at", "kind": "FRACTION_CUT", "from": "datetime2(7)", "to": "timestamp", "key": False}]
    _write(tmp_path, "one.yaml", _pipeline(acknowledged_data_loss=loss))
    assert load(tmp_path)[0].spec["acknowledged_data_loss"] == loss


def test_a_name_is_one_document_per_kind(tmp_path):
    first = _write(tmp_path, "a.yaml", dump(WAREHOUSE))
    second = _write(tmp_path, "b.yaml", dump(WAREHOUSE))
    assert _problems(tmp_path) == [
        f"{second}: document 1: Connection warehouse is already in {first} (document 1)",
    ]


def test_a_connection_and_a_pipeline_may_share_a_name(tmp_path):
    _write(tmp_path, "a.yaml", dump(WAREHOUSE))
    _write(tmp_path, "b.yaml", dump(Document(kind="Pipeline", name="warehouse", spec=ORDERS.spec)))
    assert len(load(tmp_path)) == 2


def test_a_rename_from_a_name_the_files_still_have_is_refused(tmp_path):
    _write(tmp_path, "a.yaml", dump(WAREHOUSE))
    renamed = Document(kind="Connection", name="lake", spec=WAREHOUSE.spec, previously="warehouse")
    path = _write(tmp_path, "b.yaml", dump(renamed))
    assert _problems(tmp_path) == [
        f"{path}: document 1: previously: warehouse is the name of another Connection in these files"
    ]


def test_two_documents_are_not_renamed_from_one_name(tmp_path):
    _write(tmp_path, "a.yaml", dump(Document(kind="Connection", name="a", spec=WAREHOUSE.spec, previously="old")))
    path = _write(
        tmp_path, "b.yaml", dump(Document(kind="Connection", name="b", spec=WAREHOUSE.spec, previously="old"))
    )
    assert _problems(tmp_path) == [f"{path}: document 1: previously: Connection a is renamed from old too"]


def test_yaml_that_does_not_parse_names_its_file_and_line_and_quotes_nothing(tmp_path):
    path = _write(tmp_path, "bad.yaml", "apiVersion: ferryman/v1\nspec:\n  password: [hunter2\nkind: x\n")
    (problem,) = _problems(tmp_path)
    assert problem.startswith(f"{path}: line ")
    assert "hunter2" not in problem


@pytest.mark.parametrize(
    "line, problem",
    [
        ("password: *hunter2", "an alias (*) names no anchor in this file"),
        ("password: !hunter2 x", "a tag (!) is not read"),
        ("password: !!python/object:os.system hunter2", "a tag (!) is not read"),
        ("password: 'hunter2", "not valid YAML"),
        ("password: !!int hunter2", "not valid YAML"),
        ("password: !!float hunter2", "not valid YAML"),
        ("password: !!timestamp hunter2", "not valid YAML"),
        ("password: !!binary hunter2~", "a tag (!) is not read"),
        ("? [hunter2]\n: x", "a key is not a plain value"),
        ("password:\n  hunter2: 1\n  hunter2: 2", "a key is written twice"),
        ("password: hunter2: x", "not valid YAML"),
    ],
)
def test_no_yaml_error_says_what_was_typed(tmp_path, line, problem):
    path = _write(tmp_path, "bad.yaml", f"apiVersion: ferryman/v1\n{line}\n")
    (said,) = _problems(tmp_path)
    assert said.startswith(f"{path}: ") and said.endswith(f": {problem}")
    assert "hunter2" not in said


def test_a_key_written_twice_is_refused(tmp_path):
    text = dump(WAREHOUSE).replace("    host: db.internal\n", "    host: db.internal\n    host: db.other\n")
    path = _write(tmp_path, "one.yaml", text)
    assert _problems(tmp_path) == [f"{path}: line 10: a key is written twice"]


def test_a_file_that_is_not_text_is_said(tmp_path):
    path = tmp_path / "bad.yaml"
    path.write_bytes(b"\xff\xfe\x00")
    assert _problems(tmp_path) == [f"{path}: not UTF-8 text"]


@pytest.mark.parametrize(
    "value, name",
    [
        ({"env": "A_B1"}, "A_B1"),
        ({"env": "_x"}, "_x"),
        ({"env": "A", "other": 1}, None),
        ({"env": "1A"}, None),
        ("A", None),
        (None, None),
    ],
)
def test_env_name_reads_only_a_reference(value, name):
    assert env_name(value) == name


def test_a_connection_s_schema_is_its_connector_s_for_its_roles():
    schema = connection_schema_of({"connector": "postgres", "roles": ["source", "destination"]})
    assert secret_fields(schema) == {"password"}


def test_every_connector_s_secrets_take_the_placeholder():
    # The file's check puts SECRET_PLACEHOLDER where a secret is named: a schema that constrains a
    # secret (a pattern, a length, an enum) would refuse a valid file. Asked of the schemas the
    # check itself reads: each role's, and both roles' as one.
    registry = get_registry()
    sources, destinations = set(registry.list_sources()), set(registry.list_destinations())
    asked = [(name, ["source"]) for name in sources] + [(name, ["destination"]) for name in destinations]
    asked += [(name, ["source", "destination"]) for name in sources & destinations]
    assert len(asked) > len(sources | destinations)
    for name, roles in asked:
        schema = connection_schema_of({"connector": name, "roles": roles})
        assert secret_fields(schema), name
        for setting in secret_fields(schema):
            rule = schema["properties"][setting]
            constraints = set(rule) - {
                "title",
                "description",
                "examples",
                "x-secret",
                "x-group",
                "x-pair",
                "x-width",
                "x-multiline",
            }
            assert constraints == {"type"}, (name, roles, setting, constraints)
            assert rule["type"] == "string"
    assert isinstance(SECRET_PLACEHOLDER, str) and SECRET_PLACEHOLDER


def test_a_date_is_read_as_the_text_it_was_written_as(tmp_path):
    # PyYAML makes a date of 2026-01-01, which is no JSON value: a request could not carry it.
    text = _pipeline(read_config={"cursor_column": "at"}).replace("cursor_column: at", "cursor_column: 2026-01-01")
    _write(tmp_path, "one.yaml", text)
    assert load(tmp_path)[0].spec["read_config"] == {"cursor_column": "2026-01-01"}


def test_a_value_json_cannot_carry_is_refused(tmp_path):
    text = _pipeline(read_config={"cursor_column": "at"}).replace("cursor_column: at", "since: !!timestamp 2026-01-01")
    path = _write(tmp_path, "one.yaml", text)
    assert _problems(tmp_path) == [
        f"{path}: document 1: a value is not text, a number, true, false, a list or a mapping"
    ]


@pytest.mark.parametrize("number", [".inf", "-.inf", ".nan"])
def test_a_number_json_cannot_carry_is_refused(tmp_path, number):
    text = _pipeline(schedule_config={"interval_seconds": 900}).replace(
        "interval_seconds: 900", f"interval_seconds: {number}"
    )
    path = _write(tmp_path, "one.yaml", text)
    assert _problems(tmp_path) == [
        f"{path}: document 1: a value is not text, a number, true, false, a list or a mapping"
    ]


@pytest.mark.parametrize("text", ["14:30", "1:30:00.5", "010", "1_000", "0x1F", "0b11", "1e3", "+"])
def test_what_is_not_a_plain_number_is_the_text_it_was_written_as(text):
    # An unquoted 14:30 was 870, and 010 was 8.
    from ferryman.cli.files import _Loader

    assert yaml.load(f"at: {text}", Loader=_Loader) == {"at": text}  # noqa: S506


def test_a_plain_number_is_a_number_and_what_dump_leaves_bare_reads_back():
    from ferryman.cli.files import _Loader

    def read(text):
        return yaml.load(text, Loader=_Loader)  # noqa: S506

    assert read("[0, 12, -3, +4, 1.5, -0.25, 1.0e+20, 2.]") == [0, 12, -3, 4, 1.5, -0.25, 1e20, 2.0]
    values = [0, -7, 10**20, 0.1, 1e20, 1e-9, -2.5e300, True, None, "14:30", "010", "1e3", "12", "1.5", "0x1F", "no"]
    assert read(yaml.safe_dump(values)) == values
