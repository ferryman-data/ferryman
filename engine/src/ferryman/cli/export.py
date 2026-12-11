import hashlib
import re
from pathlib import Path

from ferryman.api.schemas import PipelineCreate
from ferryman.cli.client import Api
from ferryman.cli.files import Document, connection_schema_of, dump
from ferryman.secrets import secret_fields

DIRECTORIES = {"Connection": "connections", "Pipeline": "pipelines"}

# A pipeline's settings in the order they are written; its connections come first, by name.
PIPELINE_SETTINGS = (
    "stream",
    "description",
    "read_strategy",
    "write_mode",
    "delete_strategy",
    "primary_key_columns",
    "accept_unverified_key",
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
LOSS = ("column", "kind", "from", "to", "key")
_STEM_BYTES = 200
_DEVICE = re.compile(r"con|prn|aux|nul|com[0-9]|lpt[0-9]")
_MARKED = re.compile(r"-[0-9a-f]{16}$")
_WORDS = re.compile(r"[a-z][a-z0-9]*(?:_[a-z0-9]+)*")


class ExportError(Exception):
    pass


def documents(api: Api) -> list[Document]:
    return [document for document, _ in snapshot(api)]


def snapshot(api: Api) -> list[tuple[Document, dict]]:
    # Each object as its document, beside the API's own answer for it (its id, its stored config).
    teams = {team["key"]: team["name"] for team in api.get_list("connections/access-teams")}
    connections = _by_name(api.get_list("connections"))
    secrets = {row["name"]: _secrets(row) for row in connections}
    found = [(_connection(row, teams, secrets[row["name"]]), row) for row in connections]
    names = {row["id"]: row["name"] for row in connections}
    return found + [(_pipeline(row, names), row) for row in _by_name(api.get_list("pipelines"))]


def _by_name(rows: list[dict]) -> list[dict]:
    return sorted(rows, key=lambda row: row["name"])


def _secrets(row: dict) -> list[str]:
    try:
        schema = connection_schema_of(row)
    except KeyError as exc:
        raise ExportError(f"Connection {row['name']}: {exc.args[0]}") from None
    return [key for key in row["config"] if key in secret_fields(schema) and row["config"][key] not in (None, "")]


def _mark(connection: str, setting: str) -> str:
    # Sixteen digits: eight were found alike for two names that clean to one variable.
    return hashlib.sha256(f"{connection}\0{setting}".encode()).hexdigest()[:16].upper()


def _variable(connection: str, setting: str) -> str:
    # Worked out from the one connection and setting, with nothing else to see: were a name told
    # apart from another only while both exist, the one left when the other is deleted would
    # take the name an environment still sets for it, and be sent its password.
    # Two forms that can never be one another. A plain one, CONNECTION__SETTING, only where it
    # reads back as exactly that pair: both are lowercase words joined by single underscores, so
    # the one double underscore is where they meet. Any other name (eu-prod, eu prod and EU_PROD
    # all give EU_PROD) has no double underscore and ends in a mark of its own.
    plain = f"{connection}__{setting}".upper()
    if _WORDS.fullmatch(connection) and _WORDS.fullmatch(setting) and not plain.startswith("FERRYMAN_"):
        return plain
    name = re.sub(r"[^A-Za-z0-9]+", "_", f"{connection}_{setting}").rstrip("_").upper()
    # FERRYMAN_API_KEY, FERRYMAN_SECRET_KEY: what the command and the server read for themselves.
    if name[0].isdigit() or name.startswith("FERRYMAN_"):
        name = f"_{name}"
    return f"{name}_{_mark(connection, setting)}"


def _secret(connection: str, setting: str, in_store: dict | None) -> dict:
    # A secret typed into Ferryman is read from the environment where the files are applied; one
    # read from a secret store is named as it is, the store by its name.
    if in_store is None:
        return {"env": _variable(connection, setting)}
    return {"store": in_store["store_name"], "secret": in_store["secret"]}


def _connection(row: dict, teams: dict[str, str], secrets: list[str]) -> Document:
    spec: dict = {"roles": row["roles"], "connector": row["connector"]}
    in_store = {found["setting"]: found for found in row.get("store_secrets") or () if found["setting"] in secrets}
    for setting, found in in_store.items():
        if found["store_name"] is None:
            raise ExportError(f"Connection {row['name']}: {setting} is read from a secret store that no longer exists")
    spec["config"] = {
        key: _secret(row["name"], key, in_store.get(key)) if key in secrets else value
        for key, value in row["config"].items()
    }
    if row["access_teams"] is not None:
        # A team deleted since is left out, as a save leaves it out (check_access_teams). By name,
        # since the API keeps them in the order of ids, which another deployment's are not.
        spec["access_teams"] = sorted(teams[key] for key in row["access_teams"] if key in teams)
    if row["cloud_credential"] is not None:
        spec["cloud_credential"] = row["cloud_credential"]["name"]
    if row["max_concurrent_runs"] is not None:
        spec["max_concurrent_runs"] = row["max_concurrent_runs"]
    return Document("Connection", row["name"], spec, _status(row))


def _pipeline(row: dict, connections: dict[str, str]) -> Document:
    spec: dict = {}
    for end, does in (("source", "reads from"), ("destination", "writes to")):
        # Three requests are not one moment. The connection is found by its id among those read,
        # and must have the name the pipeline's answer gives it: a name that has since become
        # another connection's would put this pipeline on that one's settings.
        name, read_as = row[f"{end}_connection_name"], connections.get(row[f"{end}_connection_id"])
        if name is None or name != read_as:
            was = f"was {read_as} when the connections were read" if read_as else "was not among the connections read"
            raise ExportError(
                f"Pipeline {row['name']} {does} {name}, which {was} a moment before: "
                "the deployment changed meanwhile. Run the export again"
            )
        spec[end] = name
    for setting in PIPELINE_SETTINGS:
        # What the API would fill in is left out: the file says what was chosen.
        chosen = _chosen(row, setting)
        if chosen != PipelineCreate.model_fields[setting].get_default(call_default_factory=True):
            spec[setting] = chosen
    if row["data_loss_acknowledged"]:
        spec["acknowledged_data_loss"] = [{key: loss[key] for key in LOSS} for loss in row["data_loss_acknowledged"]]
    return Document("Pipeline", row["name"], spec, _status(row))


def _chosen(row: dict, setting: str):
    # A setting as a create would send it. An accepted key is stored with who and when; the file
    # says only which acceptance it is.
    if setting == "accept_unverified_key":
        return (row["unverified_key"] or {}).get("kind")
    return row[setting]


def _status(row: dict) -> str | None:
    return None if row["status"] == "ACTIVE" else row["status"]


def _file_mark(name: str) -> str:
    return hashlib.sha256(name.encode()).hexdigest()[:16]


def _stem(name: str) -> str:
    # A file's name is worked out from its object's name alone, as a secret's variable is: a
    # forced export after another object came or went then writes each over its own file.
    # Never a path of its own (a name may hold a slash or be ".."), nor longer than a disk takes
    # (a name may be 255 characters, each several bytes).
    stem = re.sub(r"[^\w.-]+", "-", name).strip(".-").encode()[:_STEM_BYTES].decode(errors="ignore")
    # Plain only where the name is the file's name on any disk: a disk may hold Orders and
    # orders as one file, and é in two forms as one name.
    # And never where it reads as a marked name, which would then be two objects' file.
    # Nor a name Windows keeps for a device: con.yaml can't be made there, or checked out of a
    # repository, and nor can con.eu.yaml, since what is before the first dot is the device.
    device = _DEVICE.fullmatch(stem.split(".")[0].lower()) is not None
    if stem == name and name.isascii() and name == name.lower() and not _MARKED.search(name) and not device:
        return stem
    if device:
        stem = stem.replace(".", "-", 1)
    return f"{stem or 'unnamed'}-{_file_mark(name)}"


def write(documents: list[Document], directory: Path, *, force: bool) -> list[Path]:
    if directory.exists() and not directory.is_dir():
        raise ExportError(f"{directory} is not a directory")
    if not force and directory.exists() and any(directory.iterdir()):
        raise ExportError(f"{directory} is not empty; export into an empty directory, or pass --force")
    # Made even for nothing, so that what was exported can be read back.
    directory.mkdir(parents=True, exist_ok=True)
    paths: dict[Path, Document] = {}
    for document in documents:
        path = directory / DIRECTORIES[document.kind] / f"{_stem(document.name)}.yaml"
        first = paths.setdefault(path, document)
        if first is not document:
            raise ExportError(
                f"{document.kind} {document.name} would be written over {first.kind} {first.name} "
                f"({path.name}); nothing was written"
            )
    for path, document in paths.items():
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(dump(document), encoding="utf-8")
    return list(paths)
