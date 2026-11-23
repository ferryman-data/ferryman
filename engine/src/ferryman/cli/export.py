import hashlib
import re
import unicodedata
from collections import Counter
from pathlib import Path

from ferryman.api.schemas import PipelineCreate
from ferryman.cli.client import Api
from ferryman.cli.files import Document, connection_schema_of, dump
from ferryman.secrets import secret_fields

DIRECTORIES = {"Connection": "connections", "Pipeline": "pipelines"}

# A pipeline's settings in the order they are written; its connections come first, by name.
_PIPELINE_SETTINGS = (
    "stream",
    "description",
    "read_strategy",
    "write_mode",
    "delete_strategy",
    "primary_key_columns",
    "read_config",
    "target_config",
    "type_change",
    "lineage_columns",
    "schedule_type",
    "schedule_config",
    "run_timeout_seconds",
    "max_rows_per_run",
    "max_retries",
    "retry_delay_seconds",
)
_LOSS = ("column", "kind", "from", "to", "key")
_STEM_BYTES = 200


class ExportError(Exception):
    pass


def documents(api: Api) -> list[Document]:
    roles = {role["key"]: role["name"] for role in api.get_list("connections/access-roles")}
    connections = _by_name(api.get_list("connections"))
    secrets = {row["name"]: _secrets(row) for row in connections}
    variables = _variables(secrets)
    found = [_connection(row, roles, secrets[row["name"]], variables) for row in connections]
    return found + [_pipeline(row) for row in _by_name(api.get_list("pipelines"))]


def _by_name(rows: list[dict]) -> list[dict]:
    return sorted(rows, key=lambda row: row["name"])


def _secrets(row: dict) -> list[str]:
    try:
        schema = connection_schema_of(row)
    except KeyError as exc:
        raise ExportError(f"Connection {row['name']}: {exc.args[0]}") from None
    return [key for key in row["config"] if key in secret_fields(schema) and row["config"][key] not in (None, "")]


def _variables(secrets: dict[str, list[str]]) -> dict[tuple[str, str], str]:
    names = {
        (connection, setting): _variable(connection, setting)
        for connection in secrets
        for setting in secrets[connection]
    }
    # What is left once every name is its own: a_b's c and a's b_c.
    shared = {name for name, count in Counter(names.values()).items() if count > 1}
    return {pair: f"{name}_{_mark(*pair)}" if name in shared else name for pair, name in names.items()}


def _mark(connection: str, setting: str) -> str:
    return hashlib.sha256(f"{connection}\0{setting}".encode()).hexdigest()[:8].upper()


def _variable(connection: str, setting: str) -> str:
    # A variable is named from its own connection and setting, whichever others exist: were one
    # of two alike told apart only while both exist, the one left when the other is deleted would
    # take the name an environment still sets for it, and be sent its password. So a name that
    # is not its variable letter for letter (eu-prod, eu prod and EU_PROD all give EU_PROD)
    # always carries a mark of its own.
    name = re.sub(r"[^A-Za-z0-9]+", "_", f"{connection}_{setting}").upper()
    if name[0].isdigit():
        name = f"_{name}"
    if not re.fullmatch(r"[a-z][a-z0-9_]*", connection):
        name = f"{name}_{_mark(connection, setting)}"
    # FERRYMAN_API_KEY, FERRYMAN_SECRET_KEY: what the command and the server read for themselves.
    return f"CONNECTION_{name}" if name.startswith("FERRYMAN_") else name


def _connection(
    row: dict, roles: dict[str, str], secrets: list[str], variables: dict[tuple[str, str], str]
) -> Document:
    spec: dict = {"roles": row["roles"], "connector": row["connector"]}
    spec["config"] = {
        key: {"env": variables[(row["name"], key)]} if key in secrets else value for key, value in row["config"].items()
    }
    if row["access_roles"] is not None:
        # A role deleted since is left out, as a save leaves it out (check_access_roles). By name,
        # since the API keeps them in the order of ids, which another deployment's are not.
        spec["access_roles"] = sorted(roles[key] for key in row["access_roles"] if key in roles)
    if row["cloud_credential"] is not None:
        spec["cloud_credential"] = row["cloud_credential"]["name"]
    if row["max_concurrent_runs"] is not None:
        spec["max_concurrent_runs"] = row["max_concurrent_runs"]
    return Document("Connection", row["name"], spec, _status(row))


def _pipeline(row: dict) -> Document:
    spec: dict = {}
    for end in ("source", "destination"):
        name = row[f"{end}_connection_name"]
        if name is None:
            raise ExportError(f"Pipeline {row['name']}: the API did not name its {end} connection")
        spec[end] = name
    for setting in _PIPELINE_SETTINGS:
        # What the API would fill in is left out: the file says what was chosen.
        if row[setting] != PipelineCreate.model_fields[setting].get_default(call_default_factory=True):
            spec[setting] = row[setting]
    if row["data_loss_acknowledged"]:
        spec["acknowledged_data_loss"] = [{key: loss[key] for key in _LOSS} for loss in row["data_loss_acknowledged"]]
    return Document("Pipeline", row["name"], spec, _status(row))


def _status(row: dict) -> str | None:
    return None if row["status"] == "ACTIVE" else row["status"]


def _free(name: str, taken: set[str], separator: str) -> str:
    # A disk may hold Orders and orders as one file, and é in two forms as one name.
    def key(candidate: str) -> str:
        return unicodedata.normalize("NFC", candidate).casefold()

    candidate, count = name, 1
    while key(candidate) in taken:
        count += 1
        candidate = f"{name}{separator}{count}"
    taken.add(key(candidate))
    return candidate


def _stem(name: str) -> str:
    # Never a path of its own: a name may hold a slash or be "..".
    # Nor longer than a disk takes: a name may be 255 characters, each several bytes.
    stem = re.sub(r"[^\w.-]+", "-", name).strip(".-")
    return stem.encode()[:_STEM_BYTES].decode(errors="ignore") or "unnamed"


def write(documents: list[Document], directory: Path, *, force: bool) -> list[Path]:
    if directory.exists() and not directory.is_dir():
        raise ExportError(f"{directory} is not a directory")
    if not force and directory.exists() and any(directory.iterdir()):
        raise ExportError(f"{directory} is not empty; export into an empty directory, or pass --force")
    # Made even for nothing, so that what was exported can be read back.
    directory.mkdir(parents=True, exist_ok=True)
    taken: dict[str, set[str]] = {kind: set() for kind in DIRECTORIES}
    paths = []
    for document in documents:
        folder = directory / DIRECTORIES[document.kind]
        folder.mkdir(parents=True, exist_ok=True)
        path = folder / f"{_free(_stem(document.name), taken[document.kind], '-')}.yaml"
        path.write_text(dump(document), encoding="utf-8")
        paths.append(path)
    return paths
