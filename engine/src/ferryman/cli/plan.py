import dataclasses
import json
from collections.abc import Callable, Mapping
from dataclasses import asdict, dataclass, field
from typing import Any

from ferryman.api.schemas import PipelineCreate
from ferryman.cli import bodies, export
from ferryman.cli.bodies import BodyError, Lookups, MissingVariable
from ferryman.cli.client import Api, ApiError
from ferryman.cli.files import Document, connection_schema_of
from ferryman.connectors.registry import get_registry
from ferryman.connectors.validation import effective_target, target_options
from ferryman.secrets import secret_fields

# What applying the files does to an object, and the order a summary counts them in.
CHANGING = ("create", "update", "replace", "rename", "status")
A_SECRET = "(a secret)"
SENT_AGAIN = "(a secret, sent again)"
# The least of a secret worth striking alone: shorter, and ordinary words would go too.
_A_PART = 8

# A pipeline's settings an edit cannot change: with any of them different, it is another pipeline.
_FIXED = ("source", "destination", "stream", "target_config")
# The settings whose edit the API checks against the source and the destination
# (pipelines._BEHAVIOR_FIELDS): an edit of any other is saved without a look at either.
_BEHAVIOR = (
    "read_strategy",
    "write_mode",
    "delete_strategy",
    "primary_key_columns",
    "accept_unverified_key",
    "read_config",
    "type_change",
    "lineage_columns",
)
# Differences the API has no check for.
_NOT_ASKED = {"name", "status", "description", "acknowledged_data_loss"}
_ENDS = ("source", "destination")


@dataclass
class Difference:
    setting: str
    old: Any
    new: Any


@dataclass
class Change:
    kind: str
    name: str
    action: str
    previously: str | None = None
    differences: list[Difference] = field(default_factory=list)
    # The secrets applying it sends: {"setting", "variable", "set"}. Never a value.
    secrets: list[dict] = field(default_factory=list)
    # What the server answered: what restarts, what data is lost.
    checks: list[str] = field(default_factory=list)
    # What could not be asked of it, and why.
    unchecked: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    # The pipelines a connection's change restarts: {"id", "name"}, as its dry run named them.
    restarts: list[dict] = field(default_factory=list)
    # The losses its last run found that the document accepts.
    accepts: list[dict] = field(default_factory=list)


@dataclass
class Work:
    # What apply needs to carry a change out, kept apart from the change itself: none of it is
    # printed, and a change is.
    document: Document | None
    found: "Found | None"
    lookups: Lookups
    # A connection's secrets to send again, and those the document no longer names.
    send: set[str] = field(default_factory=set)
    drop: set[str] = field(default_factory=set)
    # A pipeline's read options an edit may change, by its source's connector.
    editable: set[str] = field(default_factory=set)


@dataclass
class Plan:
    changes: list[Change]
    # One for each change, in step.
    work: list[Work] = field(default_factory=list)

    def exit_code(self, *, strict: bool) -> int:
        if any(change.errors for change in self.changes):
            return 1
        # Strict: nothing left unasked, and no secret apply would need that is not there to send.
        if strict and any(change.unchecked for change in self.changes):
            return 1
        if strict and any(not secret["set"] for change in self.changes for secret in change.secrets):
            return 1
        return 2 if any(change.action in CHANGING for change in self.changes) else 0


class _Set(dict):
    # Stands for the environment where only the names in a body are being checked.
    def get(self, key, default=None):
        return "set"


Found = tuple[Document, dict]


def build(documents: list[Document], api: Api, environ: Mapping[str, str], *, rotate: bool = False) -> Plan:
    # rotate: every secret a connection has is sent again, whether or not anything else changed.
    actual: dict[tuple[str, str], Found] = {
        (found.kind, found.name): (found, row) for found, row in export.snapshot(api)
    }
    lookups = Lookups(
        teams={team["name"]: team["key"] for team in api.get_list("connections/access-teams")},
        credentials={row["name"]: row["id"] for row in api.get_list("connections/cloud-credentials")},
        stores={row["name"]: row["id"] for row in api.get_list("connections/secret-stores")},
    )
    changes: list[Change] = []
    work: list[Work] = []
    matched: set[tuple[str, str]] = set()
    pairs: list[tuple[Document, Found | None, Change]] = []
    for document in documents:
        change = Change(document.kind, document.name, "create")
        found = _match(document, actual, change)
        if found is not None:
            if (found[0].kind, found[0].name) in matched:
                # The loader refuses this of files: one object, and two documents for it.
                change.errors.append(f"{found[0].name} has another document in these files")
            matched.add((found[0].kind, found[0].name))
        pairs.append((document, found, change))
        changes.append(change)
        work.append(Work(document, found, lookups))

    connections = [pair for pair in pairs if pair[0].kind == "Connection"]
    # A connection the files rename is the same connection to the pipelines that name it.
    renamed = {found[0].name: document.name for document, found, _ in connections if found is not None}
    creating = {document.name for document, found, _ in connections if found is None}
    by_name = {document.name: document for document, _, _ in connections}
    for (kind, name), (found_document, row) in actual.items():
        if kind == "Connection" and (kind, name) not in matched and name not in by_name:
            lookups.connections[name] = row["id"]
            by_name[name] = found_document
    for document, found, _ in connections:
        if found is not None:
            lookups.connections[document.name] = found[1]["id"]

    stored = {renamed.get(name, name): found for (kind, name), (found, _) in actual.items() if kind == "Connection"}
    ends = _Ends(creating=creating, by_name=by_name, renamed=renamed)
    does = {id(change): its for change, its in zip(changes, work)}
    for document, found, change in connections:
        if change.errors:
            continue
        _connection(document, found, change, lookups, environ, api, does[id(change)], rotate)
        # Where it points, how it signs in, or what it may be used for: a pipeline's pre-flight
        # would be of the old one.
        stale = ("roles", "cloud_credential")
        if any(d.setting.startswith("config.") or d.setting in stale for d in change.differences):
            ends.moving.add(document.name)
    ends.disabled = {name for name, found in stored.items() if found.status == "DISABLED"}
    ends.enabling = {
        change.name
        for _, _, change in connections
        if any(d.setting == "status" and d.old == "DISABLED" for d in change.differences)
    }
    for document, found, change in pairs:
        if document.kind == "Pipeline" and not change.errors:
            does[id(change)].editable = _editable(by_name, document.spec["source"])
            _pipeline(document, found, change, lookups, api, ends)
    unmanaged = [found for key, (found, _) in actual.items() if key not in matched and found.kind == "Pipeline"]
    for document, _, change in pairs:
        if document.kind == "Pipeline" and change.action == "create" and document.previously is None:
            change.errors += _in_the_way(document, unmanaged, renamed, by_name)
    for key, (found_document, _) in actual.items():
        if key not in matched:
            changes.append(Change(found_document.kind, found_document.name, "unmanaged"))
            work.append(Work(None, actual[key], lookups))
    return Plan(changes, work)


def _in_the_way(
    document: Document, unmanaged: list[Document], renamed: dict[str, str], by_name: dict[str, Document]
) -> list[str]:
    # A table takes one pipeline, and --prune deletes only once everything else is done: a pipeline
    # nobody's file has, writing the table of a new one, would stand in its way on every apply.
    def writes(spec: dict) -> tuple | None:
        name = renamed.get(spec["destination"], spec["destination"])
        destination = _connector(by_name, name, "destination")
        if destination is None:
            return None
        config = by_name[name].spec.get("config") or {}
        return name, *effective_target(destination, config, spec.get("target_config"), spec["stream"])

    wanted = writes(document.spec)
    return [
        f"{found.name}, which no file has, writes the same table. To put this pipeline in its place, write "
        f"previously: {found.name} in its document and pass --replace"
        for found in unmanaged
        if wanted is not None and writes(found.spec) == wanted
    ]


@dataclass
class _Ends:
    # What the plan knows of the connections pipelines name, by the names the files give them.
    creating: set[str]
    by_name: dict[str, Document]
    renamed: dict[str, str]
    moving: set[str] = field(default_factory=set)
    disabled: set[str] = field(default_factory=set)
    # Disabled now, and made active by the files.
    enabling: set[str] = field(default_factory=set)


def _match(document: Document, actual: dict[tuple[str, str], Found], change: Change) -> Found | None:
    here = actual.get((document.kind, document.name))
    before = actual.get((document.kind, document.previously)) if document.previously else None
    if before is None:
        return here
    if here is not None:
        change.errors.append(
            f"previously: {document.previously} and {document.name} are both {document.kind.lower()}s "
            "in the deployment; a rename needs one"
        )
        return here
    change.previously = document.previously
    return before


def _action(differences: list[Difference], *, replace: bool = False) -> str:
    settings = {difference.setting for difference in differences}
    if replace:
        return "replace"
    if settings - {"name", "status"}:
        return "update"
    if "name" in settings:
        return "rename"
    return "status" if settings else "unchanged"


def _top(document: Document, found: Document, change: Change) -> None:
    if document.name != found.name:
        change.differences.append(Difference("name", found.name, document.name))


def _status(document: Document, found: Document, change: Change) -> None:
    # A status the document leaves out is not managed: the object keeps the one it has.
    stored = found.status or "ACTIVE"
    if document.status is not None and document.status != stored:
        change.differences.append(Difference("status", stored, document.status))


def struck(said: str, sent: tuple[str, ...]) -> str:
    # The API's words for a refusal may quote what it was sent, as it is or escaped.
    for secret in sent:
        # Whole, and line by line: a refusal may quote the one line of a key it stopped at.
        parts = [line for line in secret.splitlines() if len(line) >= _A_PART]
        for written in (secret, repr(secret)[1:-1], json.dumps(secret)[1:-1], *parts):
            said = said.replace(written, "***")
    return said


def _asked(change: Change, what: str, ask: Callable[[], Any], sent: tuple[str, ...] = ()) -> Any:
    try:
        answer = ask()
        if not isinstance(answer, dict):
            change.errors.append(f"{what}: the API's answer was not what was asked for")
            return None
        return answer
    except ApiError as exc:
        said = struck(exc.detail or str(exc), sent)
        if exc.status == 403:
            change.unchecked.append(f"{what}: the key may not ask ({said})")
        else:
            change.errors.append(f"{what}: {said}")
        return None


def _connection(
    document: Document,
    found: Found | None,
    change: Change,
    lookups: Lookups,
    environ: Mapping[str, str],
    api: Api,
    does: Work,
    rotate: bool,
) -> None:
    secrets = bodies.secrets_of(document)

    def sent(settings) -> list[dict]:
        return [
            {"setting": setting, "variable": secrets[setting], "set": bool(environ.get(secrets[setting]))}
            for setting in secrets
            if setting in settings
        ]

    if found is None:
        change.secrets = sent(secrets)
        try:
            bodies.connection_body(document, lookups, _Set())
        except BodyError as exc:
            change.errors.append(str(exc))
        return
    stored, row = found
    spec, was = document.spec, stored.spec
    if spec["connector"] != was["connector"]:
        change.errors.append(
            f"a connection's connector cannot be changed ({was['connector']} to {spec['connector']}); "
            "make a new connection"
        )
        return
    _top(document, stored, change)
    differences = change.differences
    # Whether a setting changed, as the API means it (connections._settings): the declared ones
    # that are not secrets. Roles, access and the limit are not settings.
    moved = False
    if set(spec["roles"]) != set(was["roles"]):
        differences.append(Difference("roles", sorted(set(was["roles"])), sorted(set(spec["roles"]))))
    kept = bodies.secrets_of(stored)
    try:
        schema = connection_schema_of(spec)
        declared: set[str] | None = set(schema.get("properties", {}))
        # A secret named in a secret store is written in the file, and is no setting to the API
        # either: changing which one it names sends no stored secret anywhere new.
        named = secret_fields(schema)
    except KeyError:
        declared, named = None, set()
    for setting in dict.fromkeys([*was["config"], *spec["config"]]):
        if setting in secrets or setting in kept:
            continue
        old, new = _set(was["config"].get(setting)), _set(spec["config"].get(setting))
        if not _same(old, new):
            differences.append(Difference(f"config.{setting}", old, new))
            # A setting only a role it no longer has declared (Azure SQL's page_size) goes with
            # the role, and is none of the settings the API compares.
            # And by the API's own test of a setting changed, which is Python's: 5433 and 5433.0
            # are shown as the difference they are, and are one setting there.
            moved = moved or (old != new and setting not in named and (declared is None or setting in declared))
    for setting in dict.fromkeys([*kept, *secrets]):
        if (setting in kept) != (setting in secrets):
            # The other side has no typed secret there: nothing, or a secret store's.
            old, new = (
                A_SECRET if setting in side else _set(config.get(setting))
                for side, config in ((kept, was["config"]), (secrets, spec["config"]))
            )
            differences.append(Difference(f"config.{setting}", old, new))
    for setting in ("access_teams", "cloud_credential", "max_concurrent_runs"):
        old, new = was.get(setting), spec.get(setting)
        if setting == "access_teams":
            old, new = (sorted(set(value)) if value is not None else None for value in (old, new))
        if not _same(old, new):
            differences.append(Difference(setting, old, new))
    _status(document, stored, change)
    if rotate:
        differences += [Difference(f"config.{setting}", A_SECRET, SENT_AGAIN) for setting in secrets if setting in kept]
    change.action = _action(differences)
    if change.action not in ("update", "rename"):
        return
    # The API takes a stored secret back only while no other setting changed; a new one is sent.
    send = {setting for setting in secrets if moved or rotate or setting not in kept}
    change.secrets = sent(send)
    # A stored secret the file no longer has is dropped, unless a secret store's took its place:
    # a typed one, and one named in a store, which the API keeps as well when an edit leaves it out.
    held = {*kept, *(found["setting"] for found in row.get("store_secrets") or () if found["setting"] in named)}
    does.send, does.drop = send, {setting for setting in held - set(secrets) if not spec["config"].get(setting)}
    if row.get("store_secrets"):
        # As its cloud credential below: a store it already reads from is named by the file
        # whether or not the key may name it on another connection. The API decides the rest.
        has = {found["store_name"]: found["store_id"] for found in row["store_secrets"] if found["store_name"]}
        lookups = dataclasses.replace(lookups, stores={**has, **lookups.stores})
        does.lookups = lookups
    if row["cloud_credential"] is not None:
        # The credential it already has is its own to keep, whether or not the key may give it to
        # another: only giving one, or changing where its token goes, needs that right.
        has = row["cloud_credential"]
        lookups = dataclasses.replace(lookups, credentials={has["name"]: has["id"], **lookups.credentials})
        does.lookups = lookups
    try:
        body = bodies.connection_body(document, lookups, environ, stored=row["config"], send=send, drop=does.drop)
    except MissingVariable as exc:
        change.unchecked.append(f"what it would restart: {exc}")
        return
    except BodyError as exc:
        change.errors.append(str(exc))
        return
    del body["connector"]
    read = tuple(value for setting, value in body["config"].items() if setting in send and isinstance(value, str))
    answer = _asked(
        change,
        "what it would restart",
        lambda: api.patch(f"connections/{row['id']}", body, params={"dry_run": "true"}),
        read,
    )
    for restarted in (answer or {}).get("restarted") or []:
        change.restarts.append({"id": restarted.get("id"), "name": restarted["name"]})
        said = f"restarts {restarted['name']} from the beginning"
        if restarted.get("drops_slot"):
            said += "; its replication slot on the old server is dropped"
        if restarted.get("deletes_missing"):
            said += "; rows the new source lacks are deleted from the destination"
        change.checks.append(said)
    change.checks += (answer or {}).get("warnings") or []


def _same(old: Any, new: Any) -> bool:
    # As the API would read them, not as Python compares them: 900 is not 900.0 nor 1 True there,
    # and it refuses the wrong one. Taken for the same, a file would plan as unchanged.
    try:
        return json.dumps(old, sort_keys=True) == json.dumps(new, sort_keys=True)
    except (TypeError, ValueError):
        return bool(old == new)


def _same_in(old: dict, new: dict, key: str) -> bool:
    # A key written as null is not one left out, where the API takes what is written.
    return (key in old) == (key in new) and _same(old.get(key), new.get(key))


def _set(value: Any) -> Any:
    # Unset, null and empty are one setting, as they are to the API.
    return None if value in (None, "") else value


def _default(setting: str) -> Any:
    return PipelineCreate.model_fields[setting].get_default(call_default_factory=True)


def _connector(by_name: dict[str, Document], name: str, role: str) -> Any:
    document = by_name.get(name)
    if document is None:
        return None
    registry = get_registry()
    try:
        if role == "source":
            return registry.get_source(document.spec["connector"])
        return registry.get_destination(document.spec["connector"])
    except KeyError:
        return None


def _whole(spec: dict, by_name: dict[str, Document]) -> dict:
    # A pipeline's settings with what the API would fill in, so a document that leaves a default
    # out and one that writes it are the same.
    whole = {end: spec[end] for end in _ENDS}
    for setting in export.PIPELINE_SETTINGS:
        whole[setting] = spec.get(setting, _default(setting))
    whole["lineage_columns"] = sorted(set(whole["lineage_columns"] or []))
    # A read setting written as null is one left out. A schedule's is not: the API refuses a
    # null there, so it is kept, to differ and be asked about.
    whole["read_config"] = {key: value for key, value in (whole["read_config"] or {}).items() if value is not None}
    whole["schedule_config"] = dict(whole["schedule_config"] or {})
    target = {key: value for key, value in (whole["target_config"] or {}).items() if value is not None} or None
    destination = _connector(by_name, spec["destination"], "destination")
    if destination is not None:
        # Stored with the destination's defaults (Snowflake's names), as create stores it.
        options = target_options(destination, target)
        if options:
            target = {**options, **(target or {})}
    whole["target_config"] = target
    return whole


def _editable(by_name: dict[str, Document], source: str) -> set[str]:
    connector = _connector(by_name, source, "source")
    properties = ((getattr(connector, "read_schema", None) or {}).get("properties")) or {}
    return {key for key, rule in properties.items() if rule.get("x-editable")}


def _editable_target(by_name: dict[str, Document], destination: str) -> set[str]:
    # As pipelines._editable_target: the target settings an edit may change (SQL Server's lock).
    connector = _connector(by_name, destination, "destination")
    properties = ((getattr(connector, "target_schema", None) or {}).get("properties")) or {}
    return {key for key, rule in properties.items() if rule.get("x-editable")}


def _pipeline_differences(
    new: dict, old: dict, editable: set[str], editable_target: set[str], *, keeps: bool = True
) -> tuple[list[Difference], bool]:
    # keeps: as an edit, which keeps the fixed read settings its document leaves out. Without it,
    # as a pipeline made anew from the document alone, which is what a replacement is.
    differences: list[Difference] = []
    replace = False
    for setting in (*_ENDS, *export.PIPELINE_SETTINGS):
        if setting == "target_config" and not _same(old[setting], new[setting]):
            before, after = old[setting] or {}, new[setting] or {}
            moved = [key for key in dict.fromkeys([*before, *after]) if not _same_in(before, after, key)]
            if all(key in editable_target for key in moved):
                # As pipelines._kept_target takes an edit: these alone are the same pipeline's.
                differences += [Difference(f"target_config.{key}", before.get(key), after.get(key)) for key in moved]
                continue
        if setting not in ("read_config", "schedule_config"):
            if not _same(old[setting], new[setting]):
                differences.append(Difference(setting, old[setting], new[setting]))
                replace = replace or setting in _FIXED
            continue
        for key in dict.fromkeys([*old[setting], *new[setting]]):
            before, after = old[setting].get(key), new[setting].get(key)
            if _same(before, after) and (key in old[setting]) == (key in new[setting]):
                continue
            if setting != "read_config" or key not in ("namespace", "options"):
                differences.append(Difference(f"{setting}.{key}", before, after))
                continue
            # As pipelines._kept_namespace takes an edit: a fixed read setting the document
            # leaves out is kept, and one it writes differently is another pipeline.
            if after is None and keeps:
                continue
            if key == "namespace":
                differences.append(Difference("read_config.namespace", before, after))
                replace = True
                continue
            if before is None and after == {} and not editable:
                # No options and empty ones are not the same to the API, which refuses the edit:
                # with nothing an edit may change, options written at all must be the stored ones.
                differences.append(Difference("read_config.options", None, {}))
                replace = True
                continue
            before, after = before or {}, after or {}
            if not keeps:
                for option in dict.fromkeys([*before, *after]):
                    if not _same_in(before, after, option):
                        differences.append(
                            Difference(f"read_config.options.{option}", before.get(option), after.get(option))
                        )
                replace = True
                continue
            fixed_before = {o: v for o, v in before.items() if o not in editable}
            fixed_after = {o: v for o, v in after.items() if o not in editable}
            # Options an edit may change are merged over the stored ones, and with any of those
            # the fixed ones may be left out; with none, what is written must be what is stored.
            if not _same(fixed_after, fixed_before) and (fixed_after or not editable):
                for option in dict.fromkeys([*fixed_before, *fixed_after]):
                    was, now = fixed_before.get(option), fixed_after.get(option)
                    if not _same_in(fixed_before, fixed_after, option):
                        differences.append(Difference(f"read_config.options.{option}", was, now))
                replace = True
            for option, now in after.items():
                if option in editable and not _same_in(before, after, option):
                    differences.append(Difference(f"read_config.options.{option}", before.get(option), now))
    return differences, replace


def losses(entries: list[dict] | None) -> list[dict]:
    return [
        {
            "column": entry["column"],
            "kind": entry["kind"],
            "from": entry.get("from", entry.get("from_type")),
            "to": entry.get("to", entry.get("to_type")),
            "key": entry["key"],
        }
        for entry in entries or []
    ]


def _named(losses: list[dict]) -> str:
    return ", ".join(f"{loss['column']} ({loss['kind']})" for loss in losses)


def _to_write(losses: list[dict]) -> str:
    return f"acknowledged_data_loss: {json.dumps(losses)}"


def kept_read(new: dict | None, old: dict | None, editable: set[str]) -> dict | None:
    # An edit's read settings as the API would save them (pipelines._kept_namespace): the fixed
    # ones it leaves out are the stored ones, and the options an edit may change go over those.
    kept, stored = {key: value for key, value in (new or {}).items() if value is not None}, old or {}
    if kept.get("namespace") is None and stored.get("namespace") is not None:
        kept["namespace"] = stored["namespace"]
    if kept.get("options") is None:
        kept.pop("options", None)
        if stored.get("options"):
            kept["options"] = stored["options"]
    elif editable:
        changed = {option: value for option, value in kept["options"].items() if option in editable}
        kept["options"] = {**(stored.get("options") or {}), **changed}
    return kept or None


def _pipeline(document: Document, found: Found | None, change: Change, lookups: Lookups, api: Api, ends: _Ends) -> None:
    spec = document.spec
    absent, moved = [], []
    for end in _ENDS:
        name = spec[end]
        if name in ends.creating:
            absent.append(f"pre-flight: its {end}, {name}, does not exist yet")
        elif name not in lookups.connections:
            change.errors.append(f"its {end}, {name}, is a connection neither the files nor the deployment has")
            return
        elif name in ends.enabling:
            # Nothing is made on a disabled connection, which is all pre-flight would answer.
            absent.append(f"pre-flight: its {end}, {name}, is disabled until these files are applied")
        elif name in ends.moving:
            moved.append(f"pre-flight: its {end}, {name}, is changed by these files")
    accepted = losses(spec.get("acknowledged_data_loss"))
    row: dict | None = None
    was: dict = {}
    already: list[dict] = []
    if found is not None:
        stored, row = found
        was = {**stored.spec, **{end: ends.renamed.get(stored.spec[end], stored.spec[end]) for end in _ENDS}}
        _top(document, stored, change)
        sides = (
            _whole(spec, ends.by_name),
            _whole(was, ends.by_name),
            _editable(ends.by_name, spec["source"]),
            _editable_target(ends.by_name, spec["destination"]),
        )
        differences, replace = _pipeline_differences(*sides)
        if replace:
            differences, _ = _pipeline_differences(*sides, keeps=False)
        change.differences += differences
        already = losses(was.get("acknowledged_data_loss"))
        if not replace:
            _accepting(change, accepted, already, losses(row["data_loss_unacknowledged"]))
        _status(document, stored, change)
        change.action = _action(change.differences, replace=replace)
    if change.errors or change.action not in ("create", "replace", "update"):
        return
    edit = change.action == "update"
    settings = {difference.setting.split(".")[0] for difference in change.differences}
    if edit and not settings - _NOT_ASKED:
        return
    # An edit of what the API checks against the databases is pre-flighted whole, as a new
    # pipeline is. Any other edit is saved without a look at either: its settings alone are
    # asked about, which with no stream connects to nothing.
    connects = not edit or bool(settings & set(_BEHAVIOR))
    unasked = absent + (moved if connects else [])
    if edit:
        # Pre-flight answers for a pipeline being made, and none is made on a disabled connection:
        # an edit there is the API's to take, and can't be asked about this way.
        held = [end for end in _ENDS if spec[end] in ends.disabled - ends.enabling]
        unasked += [f"pre-flight: its {end}, {spec[end]}, is disabled" for end in held]
    if unasked:
        change.unchecked += unasked
        return
    body = bodies.pipeline_body(document, lookups)
    for left_out in ("name", "description", "acknowledged_data_loss"):
        body.pop(left_out, None)
    if not connects:
        del body["stream"]
    if row is not None:
        # The table it already writes is its own, and a replaced pipeline's is given up to it.
        body["pipeline_id"] = row["id"]
    if edit:
        editable = _editable(ends.by_name, spec["source"])
        body["read_config"] = kept_read(spec.get("read_config"), was.get("read_config"), editable)
    answer = _asked(change, "pre-flight", lambda: api.post("pipelines/validate", body))
    if answer is None:
        return
    if not answer.get("valid"):
        change.errors += [f"pre-flight: {error}" for error in answer.get("errors") or ["refused"]]
        return
    would_lose = losses(answer.get("data_loss"))
    # What was accepted before stays accepted for an edit, whether or not the document repeats it.
    stands = [*accepted, *(already if edit else [])]
    unaccepted = [loss for loss in would_lose if loss not in stands]
    if edit:
        # The edit is saved whatever pre-flight finds (its next run stops), and only what a run found can be accepted
        # for a pipeline that exists: an error here could be answered by nothing in the document.
        if unaccepted:
            change.checks.append(
                f"pre-flight finds data loss nobody has accepted: {_named(unaccepted)}. "
                "Its next run stops on it, to be accepted then"
            )
    elif unaccepted:
        change.errors.append(
            "the destination would hold less than the source has; to accept that, write in its document: "
            + _to_write(would_lose)
        )
    elif [loss for loss in accepted if loss not in would_lose]:
        change.errors.append(
            f"its acknowledged_data_loss names losses pre-flight does not find; it must be: {_to_write(would_lose)}"
        )
    elif would_lose:
        change.checks.append(f"accepts data loss: {_named(would_lose)}")


def _accepting(change: Change, accepted: list[dict], already: list[dict], found_by_a_run: list[dict]) -> None:
    # For a pipeline that exists, the API accepts exactly what its last run found and nothing
    # else, and an acceptance is never withdrawn.
    more = [loss for loss in accepted if loss not in already]
    if not more:
        if found_by_a_run:
            change.checks.append(
                "its last run found data loss nobody has accepted; to accept it, write in its document: "
                + _to_write([*already, *found_by_a_run])
            )
        return
    if sorted(map(json.dumps, more)) == sorted(map(json.dumps, found_by_a_run)):
        change.differences.append(
            Difference("acknowledged_data_loss", None, f"accepts what its last run found: {_named(more)}")
        )
        change.accepts = more
        return
    change.errors.append(
        "acknowledged_data_loss: for a pipeline that exists, only what its last run found can be accepted, "
        "and it found " + (_to_write(found_by_a_run) if found_by_a_run else "nothing more")
    )


def _show(value: Any) -> str:
    return "(not set)" if value is None else json.dumps(value, ensure_ascii=False)


def _counts(plan: Plan) -> dict[str, int]:
    counts = {action: 0 for action in (*CHANGING, "unchanged", "unmanaged")}
    for change in plan.changes:
        counts[change.action] += 1
    return counts


def render(plan: Plan, *, verbose: bool) -> str:
    lines = []
    for change in plan.changes:
        quiet = change.action == "unchanged" and not (change.errors or change.unchecked or change.checks)
        if quiet and not verbose:
            continue
        was = f" (was {change.previously})" if change.previously else ""
        lines.append(f"{change.action:<10} {change.kind} {change.name}{was}")
        lines += [f"    {d.setting}: {_show(d.old)} -> {_show(d.new)}" for d in change.differences]
        lines += [
            f"    secret {s['setting']}: sent from {s['variable']} ({'set' if s['set'] else 'not set'})"
            for s in change.secrets
        ]
        lines += [f"    {check}" for check in change.checks]
        lines += [f"    not checked: {what}" for what in change.unchecked]
        lines += [f"    error: {error}" for error in change.errors]
    counts = _counts(plan)
    lines.append(
        f"Plan: {counts['create']} to create, {counts['update']} to update, {counts['replace']} to replace, "
        f"{counts['rename']} to rename, {counts['status']} to change status; "
        f"{counts['unchanged']} unchanged, {counts['unmanaged']} unmanaged."
    )
    errors = sum(len(change.errors) for change in plan.changes)
    unchecked = sum(len(change.unchecked) for change in plan.changes)
    if errors or unchecked:
        lines.append(f"{errors} in error, {unchecked} not checked.")
    return "\n".join(lines)


def as_json(plan: Plan) -> dict:
    return {
        "changes": [asdict(change) for change in plan.changes],
        "summary": {
            **_counts(plan),
            "errors": sum(len(change.errors) for change in plan.changes),
            "unchecked": sum(len(change.unchecked) for change in plan.changes),
        },
    }
