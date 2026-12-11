import uuid
from collections.abc import Mapping
from dataclasses import dataclass, field

from ferryman.cli.files import Document, env_name, store_secret


@dataclass
class Lookups:
    # What a file names, to what the API takes for it.
    teams: dict[str, str] = field(default_factory=dict)
    credentials: dict[str, str] = field(default_factory=dict)
    # Secret stores by name, to their ids.
    stores: dict[str, str] = field(default_factory=dict)
    connections: dict[str, str] = field(default_factory=dict)


class BodyError(Exception):
    pass


class MissingVariable(BodyError):
    def __init__(self, variable: str) -> None:
        super().__init__(f"{variable} is not set")
        self.variable = variable


def secrets_of(document: Document) -> dict[str, str]:
    if document.kind != "Connection":
        return {}
    named = {setting: env_name(value) for setting, value in document.spec["config"].items()}
    return {setting: variable for setting, variable in named.items() if variable is not None}


def connection_body(
    document: Document,
    lookups: Lookups,
    environ: Mapping[str, str],
    *,
    stored: dict | None = None,
    send: set[str] | None = None,
    drop: set[str] | None = None,
) -> dict:
    # A new connection's create body, or, with `stored` (its config as the API returns it) and
    # `send` (the secrets to send again), an edit's: every other secret is its stored reference,
    # which the API keeps while no other setting changed, and its variable is never read. A
    # stored secret the document no longer has (`drop`) is sent empty: left out of an edit, the
    # API keeps it.
    spec = document.spec
    secrets = secrets_of(document)
    config = {}
    for setting, value in spec["config"].items():
        in_store = store_secret(value)
        if in_store is not None:
            store, secret = in_store
            if store not in lookups.stores:
                raise BodyError(f"there is no secret store named {store} that this key may name a secret in")
            config[setting] = f"store:{uuid.UUID(lookups.stores[store]).hex}/{secret}"
        elif setting not in secrets:
            config[setting] = value
        elif stored is not None and setting not in (send or ()) and stored.get(setting):
            config[setting] = stored[setting]
        else:
            read = environ.get(secrets[setting])
            if not read:
                raise MissingVariable(secrets[setting])
            config[setting] = read
    for setting in drop or ():
        config[setting] = ""
    teams = None
    if spec.get("access_teams") is not None:
        unknown = [name for name in spec["access_teams"] if name not in lookups.teams]
        if unknown:
            raise BodyError(f"there is no team named {', '.join(unknown)}")
        teams = [lookups.teams[name] for name in spec["access_teams"]]
    credential = spec.get("cloud_credential")
    if credential is not None and credential not in lookups.credentials:
        raise BodyError(f"there is no cloud credential named {credential} that this key may give a connection")
    # What the document leaves out is sent as None: an edit then clears it, where a field left
    # out of the request would keep what is stored.
    return {
        "name": document.name,
        "roles": spec["roles"],
        "connector": spec["connector"],
        "config": config,
        "access_teams": teams,
        "cloud_credential_id": lookups.credentials[credential] if credential is not None else None,
        "max_concurrent_runs": spec.get("max_concurrent_runs"),
    }


def pipeline_body(document: Document, lookups: Lookups) -> dict:
    body: dict = {"name": document.name}
    for end in ("source", "destination"):
        name = document.spec[end]
        if name not in lookups.connections:
            raise BodyError(f"its {end}, {name}, is not a connection in the deployment")
        body[f"{end}_connection_id"] = lookups.connections[name]
    body.update({key: value for key, value in document.spec.items() if key not in ("source", "destination")})
    if body.get("read_config") is not None:
        # A read setting written as null is one left out, as the comparison takes it.
        body["read_config"] = {k: v for k, v in body["read_config"].items() if v is not None}
    if "target_config" in body:
        # A target setting written as null is one left out, which the API would read as a value.
        body["target_config"] = {k: v for k, v in (body["target_config"] or {}).items() if v is not None} or None
    return body
