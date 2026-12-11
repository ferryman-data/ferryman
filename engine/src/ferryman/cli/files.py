import json
import re
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import jsonschema
import yaml
from pydantic import TypeAdapter, ValidationError

from ferryman.api.schemas import ConnectionCreate, Name, PipelineCreate
from ferryman.connectors.registry import get_registry
from ferryman.connectors.validation import connection_schema, role_connectors, validate_connector_config
from ferryman.errors import PipelineConfigError
from ferryman.secret_stores import SECRET_NAME
from ferryman.secrets import check_sign_in, secret_fields

API_VERSION = "ferryman/v1"
KINDS = ("Connection", "Pipeline")
STATUSES = ("ACTIVE", "PAUSED", "DISABLED")
# Stands where a secret is named while the settings are checked: the value is not ours to read.
SECRET_PLACEHOLDER = "placeholder"

_KEYS = ("apiVersion", "kind", "name", "previously", "status", "spec")
_NAME = TypeAdapter(Name)
_VARIABLE = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
# Stands where the API takes an id and a file gives a name.
_AN_ID = uuid.UUID(int=0)
_CONNECTION_KEYS = (set(ConnectionCreate.model_fields) - {"name", "cloud_credential_id"}) | {"cloud_credential"}
_PIPELINE_NAMED = ("source", "destination")
_PIPELINE_KEYS = (set(PipelineCreate.model_fields) - {"name", "source_connection_id", "destination_connection_id"}) | {
    *_PIPELINE_NAMED
}
_MERGE = "tag:yaml.org,2002:merge"


@dataclass(frozen=True)
class Document:
    kind: str
    name: str
    spec: dict
    status: str | None = None
    previously: str | None = None
    path: Path | None = field(default=None, compare=False)
    index: int = field(default=1, compare=False)


class FilesError(Exception):
    def __init__(self, problems: list[str]) -> None:
        super().__init__("\n".join(problems))
        self.problems = problems


class _Loader(yaml.SafeLoader):
    pass


class _Refused(yaml.constructor.ConstructorError):
    pass


def _mapping(loader: yaml.SafeLoader, node: yaml.MappingNode) -> dict:
    # PyYAML keeps the last of a key written twice and says nothing: a file would then hold a
    # setting nobody reading it sees applied.
    seen = set()
    for key_node, _ in node.value:
        if key_node.tag == _MERGE:
            # What it merges in can set a key a second time, unseen by the check below.
            raise _Refused(None, None, "a merge key (<<) is not read; write the settings out", key_node.start_mark)
        key = loader.construct_object(key_node, deep=True)
        try:
            again = key in seen
        except TypeError:
            raise _Refused(None, None, "a key is not a plain value", key_node.start_mark)
        if again:
            raise _Refused(None, None, "a key is written twice", key_node.start_mark)
        seen.add(key)
    return loader.construct_mapping(node, deep=True)


_Loader.add_constructor(yaml.resolver.BaseResolver.DEFAULT_MAPPING_TAG, _mapping)
# PyYAML reads YAML 1.1's booleans: a column named no, on or off would become False or True.
_BOOL = "tag:yaml.org,2002:bool"
# Nor does it make a date of 2026-01-01: that is no JSON value, and a request could not carry it.
_TIMESTAMP = "tag:yaml.org,2002:timestamp"
_Loader.yaml_implicit_resolvers = {
    first: [(tag, pattern) for tag, pattern in resolvers if tag not in (_BOOL, _TIMESTAMP)]
    for first, resolvers in yaml.SafeLoader.yaml_implicit_resolvers.items()
}
_Loader.add_implicit_resolver(_BOOL, re.compile(r"^(?:true|True|TRUE|false|False|FALSE)$"), list("tTfF"))


def env_name(value: object) -> str | None:
    if not isinstance(value, dict) or set(value) != {"env"}:
        return None
    name = value["env"]
    return name if isinstance(name, str) and _VARIABLE.fullmatch(name) else None


def store_secret(value: object) -> tuple[str, str] | None:
    # A secret read from one of the organization's secret stores: the store by its name, and the
    # secret's name in it. Neither is a secret, so both are written in the file.
    if not isinstance(value, dict) or set(value) != {"store", "secret"}:
        return None
    store, secret = value["store"], value["secret"]
    if not isinstance(store, str) or not store or not isinstance(secret, str) or not SECRET_NAME.fullmatch(secret):
        return None
    return store, secret


def connection_schema_of(spec: dict) -> dict:
    return connection_schema(role_connectors(get_registry(), spec["connector"], spec["roles"]))


def dump(document: Document) -> str:
    body: dict[str, Any] = {"apiVersion": API_VERSION, "kind": document.kind, "name": document.name}
    if document.previously is not None:
        body["previously"] = document.previously
    if document.status is not None:
        body["status"] = document.status
    body["spec"] = document.spec
    return yaml.safe_dump(body, sort_keys=False, allow_unicode=True, default_flow_style=False)


def load(directory: Path) -> list[Document]:
    if not directory.is_dir():
        raise FilesError([f"{directory}: not a directory"])
    problems: list[str] = []
    documents: list[Document] = []
    for path in _files(directory):
        try:
            bodies = list(yaml.load_all(path.read_text(encoding="utf-8"), Loader=_Loader))  # noqa: S506
        except UnicodeDecodeError:
            problems.append(f"{path}: not UTF-8 text")
            continue
        except yaml.YAMLError as exc:
            problems.append(f"{path}: {_yaml_problem(exc)}")
            continue
        except Exception:
            # A built-in tag on a value it can't read (!!int, !!float, !!timestamp) raises what
            # Python does, quoting the value. Whatever else PyYAML raises is treated the same.
            problems.append(f"{path}: not valid YAML")
            continue
        for index, body in enumerate(bodies, 1):
            if body is None:
                continue
            found, wrong = _document(body, path, index)
            problems += [f"{path}: document {index}: {problem}" for problem in wrong]
            if found is not None:
                documents.append(found)
    problems += _across(documents)
    if problems:
        raise FilesError(problems)
    return documents


def _files(directory: Path) -> list[Path]:
    # Nothing hidden: a repository's own YAML (.github/workflows) is not ours.
    return sorted(
        path
        for path in directory.rglob("*")
        if path.suffix in (".yaml", ".yml")
        and path.is_file()
        and not any(part.startswith(".") for part in path.relative_to(directory).parts)
    )


def _yaml_problem(exc: yaml.YAMLError) -> str:
    # Never PyYAML's own words: its text quotes the line, and its short reason an alias's or a
    # tag's name, any of which may be a secret someone typed. Only our own refusals are kept.
    if isinstance(exc, _Refused):
        problem = str(exc.problem)
    elif isinstance(exc, yaml.composer.ComposerError):
        problem = "an alias (*) names no anchor in this file"
    elif isinstance(exc, yaml.constructor.ConstructorError):
        problem = "a tag (!) is not read"
    else:
        problem = "not valid YAML"
    mark = getattr(exc, "problem_mark", None)
    return f"line {mark.line + 1}: {problem}" if mark is not None else problem


def _document(body: object, path: Path, index: int) -> tuple[Document | None, list[str]]:
    if not isinstance(body, dict):
        return None, ["a document is a mapping with apiVersion, kind, name and spec"]
    try:
        # Whatever a request could not carry: what a tag made (a date, bytes, a set), an infinity.
        json.dumps(body, allow_nan=False)
    except (TypeError, ValueError):
        return None, ["a value is not text, a number, true, false, a list or a mapping"]
    unknown = [str(key) for key in body if key not in _KEYS]
    if unknown:
        return None, [f"unknown key: {key}" for key in unknown]
    if body.get("apiVersion") != API_VERSION:
        return None, [f"apiVersion must be {API_VERSION}"]
    kind = body.get("kind")
    if kind not in KINDS:
        return None, ["kind must be Connection or Pipeline"]
    problems = _name_problems("name", body.get("name"), required=True)
    previously = body.get("previously")
    problems += _name_problems("previously", previously, required=False)
    if not problems and previously == body["name"]:
        problems.append("previously: is the name it has now")
    status = body.get("status")
    if status is not None and status not in STATUSES:
        problems.append("status must be ACTIVE, PAUSED or DISABLED")
    spec = body.get("spec")
    if not isinstance(spec, dict):
        return None, [*problems, "spec must be a mapping"]
    if problems:
        return None, problems
    check = _connection_problems if kind == "Connection" else _pipeline_problems
    problems = check(body["name"], spec)
    if problems:
        return None, problems
    return Document(kind, body["name"], spec, status, previously, path, index), []


def _name_problems(where: str, value: object, *, required: bool) -> list[str]:
    if value is None:
        return [f"{where}: Field required"] if required else []
    try:
        trimmed = _NAME.validate_python(value)
    except ValidationError as exc:
        return [f"{where}: {error['msg']}" for error in exc.errors()]
    # A name is identity: one the API would trim is not the name the object would have.
    return [] if trimmed == value else [f"{where}: must not begin or end with a space"]


def _model_problems(model, body: dict, renamed: dict[str, str]) -> list[str]:
    # Only where and what: a pydantic error also carries the input.
    try:
        model.model_validate(body)
    except ValidationError as exc:
        problems = []
        for error in exc.errors():
            where = [renamed.get(str(part), str(part)) for part in error["loc"]]
            problems.append(f"spec.{'.'.join(where)}: {error['msg']}")
        return problems
    return []


def _unknown(spec: dict, known: set[str]) -> list[str]:
    return [f"spec: unknown key: {key}" for key in spec if key not in known]


def _connection_problems(name: str, spec: dict) -> list[str]:
    problems = _unknown(spec, _CONNECTION_KEYS)
    if problems:
        return problems
    body = {key: value for key, value in spec.items() if key != "cloud_credential"}
    by_cloud = "cloud_credential" in spec
    if by_cloud:
        problems = _name_problems("spec.cloud_credential", spec["cloud_credential"], required=True)
        body["cloud_credential_id"] = _AN_ID
    problems += _model_problems(ConnectionCreate, {**body, "name": name}, {})
    if problems:
        return problems
    try:
        connectors = role_connectors(get_registry(), spec["connector"], spec["roles"])
    except KeyError as exc:
        return [f"spec.connector: {exc.args[0]}"]
    schema = connection_schema(connectors)
    secrets = secret_fields(schema)
    config = {}
    for key, value in spec["config"].items():
        if key in secrets and value not in (None, ""):
            if isinstance(value, dict) and set(value) == {"env"}:
                if env_name(value) is None:
                    problems.append(
                        f"spec.config.{key}: env names an environment variable "
                        "(letters, digits and underscores, not starting with a digit)"
                    )
                config[key] = SECRET_PLACEHOLDER
            elif isinstance(value, dict) and set(value) == {"store", "secret"}:
                if store_secret(value) is None:
                    problems.append(
                        f"spec.config.{key}: store names a secret store and secret a secret in it "
                        "(letters, digits and hyphens)"
                    )
                config[key] = SECRET_PLACEHOLDER
            else:
                problems.append(
                    f"spec.config.{key}: a secret's value is never written in a file; "
                    "write { env: NAME } and set that variable where the files are applied, "
                    "or { store: NAME, secret: NAME } to read it from a secret store"
                )
        elif key not in secrets and isinstance(value, dict) and set(value) == {"env"}:
            problems.append(f"spec.config.{key}: only a secret is read from the environment; write the value")
        elif key not in secrets and isinstance(value, dict) and set(value) == {"store", "secret"}:
            problems.append(f"spec.config.{key}: only a secret is read from a secret store; write the value")
        else:
            config[key] = value
    if problems:
        return problems
    connector = next(iter(connectors.values()))
    try:
        validate_connector_config(connector, config, schema)
        check_sign_in(connector, config, by_cloud=by_cloud)
    except PipelineConfigError as exc:
        return [_config_problem(exc)]
    return []


def _config_problem(exc: PipelineConfigError) -> str:
    # Never jsonschema's own words for a value: they quote it, and a secret pasted on the wrong
    # line would be printed back. Its words for a key (missing, unknown) quote only the key.
    cause = exc.__cause__
    if not isinstance(cause, jsonschema.ValidationError):
        return f"spec.config: {exc}"
    where = ".".join(["spec", "config", *(str(part) for part in cause.absolute_path)])
    rule, wanted = cause.validator, cause.validator_value
    if rule in ("required", "additionalProperties"):
        return f"{where}: {cause.message}"
    if rule == "type":
        return f"{where}: must be of type {' or '.join(wanted) if isinstance(wanted, list) else wanted}"
    if rule == "enum":
        return f"{where}: must be one of {', '.join(str(choice) for choice in wanted)}"
    if rule in ("minimum", "maximum"):
        return f"{where}: must be at {'least' if rule == 'minimum' else 'most'} {wanted}"
    return f"{where}: does not meet the connector's rule for it ({rule})"


def _pipeline_problems(name: str, spec: dict) -> list[str]:
    problems = _unknown(spec, _PIPELINE_KEYS)
    if problems:
        return problems
    body = {key: value for key, value in spec.items() if key not in _PIPELINE_NAMED}
    renamed = {}
    for end in _PIPELINE_NAMED:
        problems += _name_problems(f"spec.{end}", spec.get(end), required=True)
        body[f"{end}_connection_id"] = _AN_ID
        renamed[f"{end}_connection_id"] = end
    problems += _model_problems(PipelineCreate, {**body, "name": name}, renamed)
    # What the model takes as any mapping, and everything that reads it takes for more.
    read = spec.get("read_config")
    if isinstance(read, dict):
        if read.get("options") is not None and not isinstance(read["options"], dict):
            problems.append("spec.read_config.options: must be a mapping")
        if read.get("namespace") is not None and not isinstance(read["namespace"], str):
            problems.append("spec.read_config.namespace: must be a string")
    return problems


def _across(documents: list[Document]) -> list[str]:
    problems = []
    first: dict[tuple[str, str], Document] = {}
    for document in documents:
        earlier = first.setdefault((document.kind, document.name), document)
        if earlier is not document:
            problems.append(
                f"{document.path}: document {document.index}: {document.kind} {document.name} "
                f"is already in {earlier.path} (document {earlier.index})"
            )
    renamed: dict[tuple[str, str], Document] = {}
    for document in documents:
        if document.previously is None:
            continue
        where = f"{document.path}: document {document.index}: previously:"
        old = (document.kind, document.previously)
        if old in first:
            problems.append(f"{where} {document.previously} is the name of another {document.kind} in these files")
            continue
        earlier = renamed.setdefault(old, document)
        if earlier is not document:
            problems.append(f"{where} {document.kind} {earlier.name} is renamed from {document.previously} too")
    return problems
