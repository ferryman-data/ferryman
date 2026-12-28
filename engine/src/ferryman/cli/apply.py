import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from functools import partial
from typing import Any

from ferryman.api.schemas import PipelineCreate
from ferryman.cli import bodies, export, plan
from ferryman.cli.bodies import BodyError
from ferryman.cli.client import Api, ApiError
from ferryman.cli.files import Document
from ferryman.cli.plan import Change, Plan, Work

DONE, FAILED, SKIPPED, REFUSED = "done", "failed", "skipped", "refused"
RESULTS = (DONE, FAILED, SKIPPED, REFUSED)

# The actions that take an object from one status to another, as the API allows them
# (connections._STATUS_ACTIONS, pipelines._TRANSITIONS): paused is two steps from disabled.
_STEPS = {
    ("ACTIVE", "PAUSED"): ("pause",),
    ("ACTIVE", "DISABLED"): ("disable",),
    ("PAUSED", "ACTIVE"): ("resume",),
    ("PAUSED", "DISABLED"): ("disable",),
    ("DISABLED", "ACTIVE"): ("enable",),
    ("DISABLED", "PAUSED"): ("enable", "pause"),
}
# Where each action leaves an object.
_LEAVES = {"pause": "PAUSED", "resume": "ACTIVE", "enable": "ACTIVE", "disable": "DISABLED"}
# The action that leaves an object in the status it already has.
_SAME = {"PAUSED": "pause", "DISABLED": "disable"}
_PATHS = {"Connection": "connections", "Pipeline": "pipelines"}
# How many times a pipeline just made is tried to be stopped, when told to wait.
_TRIES = 4
# How long between looks at whether a delete whose answer was lost was done.
_DELETE_WAIT_SECONDS = 15
_ENDS = ("source", "destination")
# What a pipeline's edit never sends: its name goes by itself, and the rest is not an edit's.
_NOT_SENT = {"name", "status", "acknowledged_data_loss", *_ENDS, "stream", "target_config"}
_DID = {"create": "created", "replace": "replaced", "rename": "renamed", "update": "updated"}


@dataclass
class Options:
    allow_restarts: bool = False
    replace: bool = False
    prune: bool = False
    rotate_secrets: bool = False


@dataclass
class Outcome:
    kind: str
    name: str
    # What was to be done: created, updated, renamed, replaced, status, deleted; or stopped.
    did: str
    result: str
    detail: str = ""
    # What the check before a save could not ask or warned of, and what the API warned of when
    # it saved: said, and stops nothing.
    notes: list[str] = field(default_factory=list)
    # The secrets sent while it was done, struck from whatever is said of it. Emptied once it is.
    sent: list[str] = field(default_factory=list, repr=False)


def exit_code(outcomes: list[Outcome]) -> int:
    return 0 if all(outcome.result == DONE for outcome in outcomes) else 1


class _Stopped(Exception):
    def __init__(self, result: str, detail: str) -> None:
        super().__init__(detail)
        self.result = result


@dataclass
class _Run:
    api: Api
    report: Callable[[Outcome], Any] | None
    outcomes: list[Outcome] = field(default_factory=list)
    # Objects that did not get as far as the files ask: nothing more is done to them, and
    # nothing is built on a connection among them.
    stopped: dict[tuple[str, str], str] = field(default_factory=dict)

    def said(self, outcome: Outcome) -> None:
        # Whatever is said of it, in the API's words or the check's, has what was sent struck.
        sent = tuple(outcome.sent)
        outcome.detail = plan.struck(outcome.detail, sent)
        outcome.notes = [plan.struck(note, sent) for note in outcome.notes]
        outcome.sent = []
        self.outcomes.append(outcome)
        if self.report is not None:
            # As each is done: what was done is known even if what follows never ends.
            self.report(outcome)

    def attempt(self, kind: str, name: str, did: str, act: Callable[[Outcome], None]) -> None:
        outcome = Outcome(kind, name, did, DONE)
        try:
            act(outcome)
        except _Stopped as exc:
            outcome.result, outcome.detail = exc.result, str(exc)
        except BodyError as exc:
            outcome.result, outcome.detail = FAILED, str(exc)
        except ApiError as exc:
            outcome.result, outcome.detail = FAILED, exc.detail or str(exc)
        self.said(outcome)
        if outcome.result != DONE:
            self.stopped[(kind, name)] = "was not made" if did == "created" else "was not changed"

    def read_again(self, after: str, read: Callable[[], Any]) -> Any:
        try:
            return read()
        except (ApiError, export.ExportError) as exc:
            detail = f"the deployment could not be read again: {exc}. What is above was done"
            self.said(Outcome("Apply", after, "stopped", FAILED, detail))
            return None


def run(
    planned: Plan,
    documents: list[Document],
    api: Api,
    environ: Mapping[str, str],
    options: Options,
    *,
    wait: Callable[[float], Any] = time.sleep,
    report: Callable[[Outcome], Any] | None = None,
) -> list[Outcome]:
    going = _Run(api, report)
    # Before anything else, the connections the files stop: left active until the statuses are set,
    # their pipelines would run while they are changed. Paused, one takes the changes and new
    # pipelines; one that is to be disabled is disabled with the statuses.
    for change, work in _of(planned, "Connection"):
        if work.document is None or work.found is None:
            continue
        if any(d.setting == "status" and d.old == "ACTIVE" for d in change.differences):
            act = partial(_status, api, "Connection", work.found[1]["id"], "ACTIVE", "PAUSED")
            going.attempt("Connection", work.document.name, "status", act)
    # Then connections: pipelines are made on them. One the files take out of disabled is taken
    # out here, since nothing is made on a disabled one; every other status is set at the end.
    for change, work in _of(planned, "Connection"):
        document = work.document
        if document is None or ("Connection", document.name) in going.stopped:
            continue
        if change.action in ("create", "update", "rename"):
            act = partial(_connection, api, change, work, environ, options, wait)
            going.attempt("Connection", document.name, _DID[change.action], act)
        out = [d for d in change.differences if d.setting == "status" and d.old == "DISABLED"]
        if out and ("Connection", document.name) not in going.stopped and work.found is not None:
            # To paused, whatever the files say of it: there it takes new pipelines and runs none.
            # Made active now, the pipelines it has would run as they were, before their own
            # changes, and an edit would meet a run in progress. It is resumed with the statuses.
            act = partial(_status, api, "Connection", work.found[1]["id"], "DISABLED", "PAUSED")
            going.attempt("Connection", document.name, "status", act)

    # The pipelines are planned again, now that their connections are as the files have them:
    # one that could not be pre-flighted before can be now.
    second = going.read_again("after the connections", partial(plan.build, documents, api, environ))
    if second is None:
        return going.outcomes
    # What the plan that was shown said would be replaced, by the pipeline's id: one made anew
    # under its name since is somebody else's, and nobody was shown its delete.
    to_replace = {
        work.found[1]["id"]
        for change, work in zip(planned.changes, planned.work)
        if change.kind == "Pipeline" and change.action == "replace" and work.found is not None
    }
    # Connections a pipeline of the files is still to be made on.
    unfinished: dict[str, list[str]] = {}
    # Connections that carry, as the deployment has it, a pipeline that was not changed.
    still_on: dict[str, set[str]] = {}
    for change, work in _of(second, "Pipeline"):
        document = work.document
        if document is None:
            continue
        if change.action in ("create", "replace", "update", "rename"):
            planned_so = change.action != "replace" or (work.found is not None and work.found[1]["id"] in to_replace)
            act = partial(_pipeline, api, change, work, document, options, going.stopped, planned_so, wait)
            going.attempt("Pipeline", document.name, _DID[change.action], act)
            if change.action in ("create", "replace") and going.outcomes[-1].result != DONE:
                for end in _ENDS:
                    unfinished.setdefault(document.spec[end], []).append(document.name)
        elif change.errors:
            # An error the plan had not when it was shown (a run ended meanwhile): whatever was
            # left to do to it, its status too, is not done.
            did = "status" if change.action == "status" else "checked"
            going.said(Outcome("Pipeline", document.name, did, FAILED, "; ".join(change.errors)))
            going.stopped[("Pipeline", document.name)] = "was not changed"
        if ("Pipeline", document.name) in going.stopped and work.found is not None:
            # Where it runs now, which is not always where its document puts it: one that was to
            # be moved to another connection and was not is still on the one it had.
            for end in _ENDS:
                still_on.setdefault(work.found[0].spec[end], set()).add(document.name)

    # Statuses last, from the deployment as it now is: a paused or disabled connection is made
    # active, has its pipelines made, and is then set as the files have it.
    snapshot = going.read_again("after the pipelines", partial(export.snapshot, api))
    if snapshot is None:
        return going.outcomes
    now = {(found.kind, found.name): (found, row) for found, row in snapshot}

    # What is to be stopped first, and only then what is to be made active, pipelines before the
    # connections they run through: nothing runs that the files stop, nor before it is changed.
    def turn(d: Document) -> tuple[bool, int, str, str]:
        active = d.status == "ACTIVE"
        return (active, 1 if active and d.kind == "Connection" else 0, d.kind, d.name)

    for document in sorted(documents, key=turn):
        key = (document.kind, document.name)
        if document.status is None or key in going.stopped or key not in now:
            continue
        found, row = now[key]
        current = found.status or "ACTIVE"
        if current == document.status:
            continue
        # By way of active too: disabled to paused is enabled, then paused.
        through = document.status == "ACTIVE" or "enable" in _STEPS.get((current, document.status), ())
        held = _held(document, going.stopped) if document.kind == "Pipeline" and through else None
        if held is not None:
            # Brought back, it would run through a connection that is not as the files have it.
            going.said(Outcome("Pipeline", document.name, "status", SKIPPED, held))
            continue
        if document.kind == "Connection" and document.status == "ACTIVE":
            # Not while a pipeline of the files on it is not as the files have it, nor while one's
            # other connection is not: it would run.
            on_it = [
                d
                for d in documents
                if d.kind == "Pipeline" and document.name in (d.spec["source"], d.spec["destination"])
            ]
            named = {d.name for d in on_it if ("Pipeline", d.name) in going.stopped}
            behind = sorted(named | still_on.get(document.name, set()))
            others = sorted(
                {d.spec[end] for d in on_it for end in _ENDS if ("Connection", d.spec[end]) in going.stopped}
            )
            why = None
            if behind:
                why = f"it is not made active: {', '.join(behind)}, on it, was not changed"
            elif others:
                waiting_on = sorted(d.name for d in on_it if _held(d, going.stopped) is not None)
                why = (
                    f"it is not made active: {', '.join(waiting_on)}, on it, would run though "
                    f"{', '.join(others)} was not changed"
                )
            if why is not None:
                going.said(Outcome("Connection", document.name, "status", SKIPPED, why))
                continue
        waiting = unfinished.get(document.name) if document.kind == "Connection" else None
        if waiting and document.status == "DISABLED":
            # Disabled, it would take no pipeline, and the next apply could not finish what this
            # one left. Paused holds its pipelines as well, and takes new ones.
            act = partial(_paused_for_now, api, row["id"], current, sorted(set(waiting)))
            going.attempt("Connection", document.name, "status", act)
            continue
        act = partial(_status, api, document.kind, row["id"], current, document.status)
        going.attempt(document.kind, document.name, "status", act)

    if options.prune:
        # Only what the plan showed as unmanaged: what someone made since, nobody agreed to delete.
        shown = {
            work.found[1]["id"]
            for change, work in zip(planned.changes, planned.work)
            if change.action == "unmanaged" and work.found is not None
        }
        _prune(going, documents, {key: found for key, found in now.items() if found[1]["id"] in shown})
    return going.outcomes


def _paused_for_now(api: Api, object_id: str, current: str, waiting: list[str], outcome: Outcome) -> None:
    if current != "PAUSED":
        _status(api, "Connection", object_id, current, "PAUSED", outcome)
    raise _Stopped(
        FAILED,
        f"it is paused, not disabled: {', '.join(waiting)} is still to be made on it, and nothing is made on a "
        "disabled connection. Run apply again",
    )


def _held(document: Document, stopped: dict[tuple[str, str], str]) -> str | None:
    for end in _ENDS:
        why = stopped.get(("Connection", document.spec[end]))
        if why is not None:
            return f"its {end}, {document.spec[end]}, {why}"
    return None


def _of(planned: Plan, kind: str) -> list[tuple[Change, Work]]:
    pairs = [(change, work) for change, work in zip(planned.changes, planned.work) if change.kind == kind]
    return sorted(pairs, key=lambda pair: pair[0].name)


def _warned(answer: Any, outcome: Outcome) -> None:
    # What a save or a delete could not clean up after itself (a replication slot, a staging
    # table): the API says so beside its answer.
    if isinstance(answer, dict):
        outcome.notes += [str(warning) for warning in answer.get("warnings") or []]


def _checked(api: Api, body: dict, wait: Callable[[float], Any], outcome: Outcome) -> None:
    # As the app does before every save (#288). The one place apply waits: the check is limited
    # to so many a minute for a key.
    while True:
        try:
            answer = api.post("connections/check", body)
            break
        except ApiError as exc:
            if exc.status != 429 or exc.retry_after is None:
                raise
            wait(exc.retry_after)
    checks = [c for c in (answer.get("checks") or []) if isinstance(c, dict)] if isinstance(answer, dict) else []
    said = [
        f"as a {check.get('role')}, {check.get('check')}" + (f": {check['detail']}" if check.get("detail") else "")
        for check in checks
    ]
    failed = [text for text, check in zip(said, checks) if check.get("outcome") == "failed"]
    if failed or not (isinstance(answer, dict) and answer.get("ok")):
        raise _Stopped(FAILED, "its check failed: " + ("; ".join(failed) or "the API did not say why"))
    outcome.notes += [
        f"{check['outcome'].replace('_', ' ')}: {text}"
        for text, check in zip(said, checks)
        if check.get("outcome") in ("not_checked", "warning")
    ]


def _connection(
    api: Api,
    change: Change,
    work: Work,
    environ: Mapping[str, str],
    options: Options,
    wait: Callable[[float], Any],
    outcome: Outcome,
) -> None:
    document = work.document
    if document is None:
        return
    secrets = bodies.secrets_of(document)
    if change.action == "create":
        body = bodies.connection_body(document, work.lookups, environ)
        # Only the secrets: its host and its user are not struck from what the API says.
        outcome.sent += [body["config"][setting] for setting in secrets if isinstance(body["config"][setting], str)]
        _checked(
            api, {key: body[key] for key in ("connector", "roles", "config", "cloud_credential_id")}, wait, outcome
        )
        made = api.post("connections", body)
        if document.status in ("PAUSED", "DISABLED"):
            # A new connection is active, and so are the pipelines about to be made on it.
            try:
                _status(api, "Connection", made["id"], "ACTIVE", "PAUSED", outcome)
            except ApiError as exc:
                raise _Stopped(
                    FAILED,
                    f"it was made, and is active where it was to be {document.status.lower()}: {exc.detail or exc}",
                ) from None
        return
    if work.found is None:
        return
    row = work.found[1]
    if change.restarts and not options.allow_restarts:
        names = ", ".join(restart["name"] for restart in change.restarts)
        raise _Stopped(REFUSED, f"it would restart {names}: pass --allow-restarts")
    body = bodies.connection_body(document, work.lookups, environ, stored=row["config"], send=work.send, drop=work.drop)
    del body["connector"]
    outcome.sent += [body["config"][setting] for setting in work.send if isinstance(body["config"].get(setting), str)]
    check = {key: body[key] for key in ("roles", "config", "cloud_credential_id")}
    _checked(api, {**check, "connection_id": row["id"]}, wait, outcome)
    # Exactly the pipelines the plan showed: were the server to name another now, it refuses.
    body["confirmed_restarts"] = [restart["id"] for restart in change.restarts]
    _warned(api.patch(f"connections/{row['id']}", body), outcome)


def _status(api: Api, kind: str, object_id: str, current: str, wanted: str, outcome: Outcome) -> None:
    at = current
    for step in _STEPS.get((current, wanted), ()):
        try:
            api.post(f"{_PATHS[kind]}/{object_id}/{step}", {})
        except ApiError as exc:
            if at == current:
                raise
            # Half way: it is not as it was, and not as the files have it.
            said = exc.detail or str(exc)
            where = f"it is now {at.lower()}, where it was {current.lower()} and was to be {wanted.lower()}"
            raise _Stopped(FAILED, f"{where}: {said}") from None
        at = _LEAVES[step]


def _pipeline(
    api: Api,
    change: Change,
    work: Work,
    document: Document,
    options: Options,
    stopped: dict[tuple[str, str], str],
    shown: bool,
    wait: Callable[[float], Any],
    outcome: Outcome,
) -> None:
    held = _held(document, stopped)
    if held is not None:
        raise _Stopped(SKIPPED, held)
    if not shown:
        raise _Stopped(REFUSED, "the plan did not show it would be replaced: it changed since. Run apply again")
    if change.errors:
        raise _Stopped(FAILED, "; ".join(change.errors))
    if change.action in ("create", "replace"):
        _made(api, change, work, document, options, wait, outcome)
        return
    if work.found is None:
        return
    stored, row = work.found
    settings = {difference.setting.split(".")[0] for difference in change.differences}
    body: dict[str, Any] = {}
    if "name" in settings:
        body["name"] = document.name
    for setting in sorted(settings - _NOT_SENT):
        default = PipelineCreate.model_fields[setting].get_default(call_default_factory=True)
        body[setting] = document.spec.get(setting, default)
    if "primary_key_columns" in body and document.spec.get("accept_unverified_key"):
        # An acceptance covers the columns it was given for: with another key it is given again.
        body["accept_unverified_key"] = document.spec["accept_unverified_key"]
    # Of the target, only the settings an edit may change, which is all a plan calls an update.
    target = {d.setting.split(".", 1)[1]: d.new for d in change.differences if d.setting.startswith("target_config.")}
    if target:
        body["target_config"] = target
    if "read_config" in body:
        # With the fixed read settings the document leaves out, which the API keeps.
        read = plan.kept_read(document.spec.get("read_config"), stored.spec.get("read_config"), work.editable)
        body["read_config"] = read
    if body:
        api.patch(f"pipelines/{row['id']}", body)
    if change.accepts:
        api.post(f"pipelines/{row['id']}/data-loss/acknowledge", {"losses": change.accepts})


def _made(
    api: Api,
    change: Change,
    work: Work,
    document: Document,
    options: Options,
    wait: Callable[[float], Any],
    outcome: Outcome,
) -> None:
    body = bodies.pipeline_body(document, work.lookups)
    # A new pipeline is active. One the files pause or disable is set so at once: left active
    # until the statuses are set, it would be queued, and run from the beginning.
    wanted = document.status or "ACTIVE"
    if change.action == "replace":
        if not options.replace:
            raise _Stopped(REFUSED, "it would be deleted and made again, from the beginning: pass --replace")
        if change.unchecked:
            # Whether it can be made again is not known, and its delete is not taken back.
            why = "; ".join(change.unchecked)
            raise _Stopped(REFUSED, f"it is not deleted while its pre-flight cannot be checked: {why}")
        if work.found is not None:
            was = work.found[0].status or "ACTIVE"
            if document.status is None and was != "ACTIVE":
                # Made again it is active. Its status, kept only while this apply ran, would be
                # lost with a delete that a failed create followed: the next apply would make it
                # active, to run from the beginning. In its document, every apply knows it.
                raise _Stopped(
                    REFUSED,
                    f"it is {was.lower()}, and its document does not say what status it is to have: made again it "
                    f"would be active. Write its status (status: {was}) and apply again",
                )
            _still_passes(api, body, work.found[1]["id"], document)
            if wanted != "ACTIVE":
                # Made again it is active. That it can be stopped again is shown on the one that
                # is there: a key that may delete and make pipelines may not operate them. One
                # that is stopped is set as it already is, which changes nothing and never
                # starts it; an active one is stopped as the new one is to be.
                old = work.found[0].status or "ACTIVE"
                steps = _STEPS[(old, wanted)] if old == "ACTIVE" else (_SAME[old],)
                try:
                    for step in steps:
                        api.post(f"pipelines/{work.found[1]['id']}/{step}", {})
                except ApiError as exc:
                    said = exc.detail or str(exc)
                    raise _Stopped(
                        REFUSED,
                        "it is not deleted: made again it would be active, and it could not be "
                        f"{wanted.lower()} again ({said})",
                    ) from None
            _deleted(api, work.found[1]["id"], wait, outcome)
    try:
        made = api.post("pipelines", body)
    except ApiError as exc:
        if change.action != "replace":
            raise
        said = exc.detail or str(exc)
        if _unanswered(exc):
            said += ". The API may have made it all the same: run apply again, which makes it if it did not"
        raise _Stopped(FAILED, f"it was deleted and could not be made again: {said}") from None
    if wanted == "ACTIVE":
        return
    made_id = made.get("id") if isinstance(made, dict) else None
    # A pipeline that is active and should not be runs. Told to wait (a key's limit on requests),
    # apply waits here too, a few times: nothing later would stop it.
    for _ in range(_TRIES):
        try:
            if made_id is None:
                raise ApiError("the API did not say which pipeline it made")
            _status(api, "Pipeline", made_id, "ACTIVE", wanted, outcome)
            return
        except ApiError as exc:
            refused = exc
            if exc.status != 429 or exc.retry_after is None:
                break
            wait(exc.retry_after)
    # Its document says the status, so the next apply sets it.
    raise _Stopped(
        FAILED, f"it was made, and is active where it was to be {wanted.lower()}: {refused.detail or refused}"
    )


def _unanswered(exc: ApiError) -> bool:
    # Nothing said the request was refused: the connection was lost, or a proxy gave up on it.
    return exc.status is None or exc.status >= 500


def _deleted(api: Api, row_id: str, wait: Callable[[float], Any], outcome: Outcome) -> None:
    try:
        _warned(api.delete(f"pipelines/{row_id}"), outcome)
        return
    except ApiError as exc:
        if not _unanswered(exc):
            raise
        lost = exc
    # The delete drops a table and may still be at it. Taken for refused, it would leave the
    # pipeline deleted and nothing made in its place.
    for _ in range(_TRIES):
        wait(_DELETE_WAIT_SECONDS)
        try:
            api.get(f"pipelines/{row_id}")
        except ApiError as exc:
            if exc.status == 404:
                return
    raise lost


def _still_passes(api: Api, body: dict, row_id: str, document: Document) -> None:
    # Asked again at the last moment: the plan's pre-flight was before anything was made, and a
    # pipeline made since may have taken its table. Its delete is not taken back.
    asked = {k: v for k, v in body.items() if k not in ("name", "description", "acknowledged_data_loss")}
    try:
        answer = api.post("pipelines/validate", {**asked, "pipeline_id": row_id})
    except ApiError as exc:
        raise _Stopped(
            REFUSED, f"it is not deleted: its pre-flight could not be asked again: {exc.detail or exc}"
        ) from None
    if not (isinstance(answer, dict) and answer.get("valid")):
        errors = answer.get("errors") if isinstance(answer, dict) else None
        raise _Stopped(
            REFUSED, "it is not deleted: pre-flight now refuses it: " + "; ".join(errors or ["no reason given"])
        )
    accepted = plan.losses(document.spec.get("acknowledged_data_loss"))
    if sorted(map(str, plan.losses(answer.get("data_loss")))) != sorted(map(str, accepted)):
        raise _Stopped(REFUSED, "it is not deleted: the data it would lose is no longer what its document accepts")


def _prune(going: _Run, documents: list[Document], now: dict[tuple[str, str], tuple[Document, dict]]) -> None:
    # What the deployment has and no file does. Never one a file says it was renamed from: were
    # the rename not made, the object would still be there under its old name.
    named = {(d.kind, d.name) for d in documents} | {(d.kind, d.previously) for d in documents if d.previously}
    unmanaged = sorted(key for key in now if key not in named)
    for kind, name in unmanaged:
        if kind == "Pipeline":
            act = partial(_delete, going.api, f"pipelines/{now[(kind, name)][1]['id']}")
            going.attempt(kind, name, "deleted", act)
    pipelines = [d for d in documents if d.kind == "Pipeline"]
    for kind, name in unmanaged:
        if kind != "Connection":
            continue
        using = sorted(d.name for d in pipelines if name in (d.spec["source"], d.spec["destination"]))
        if using:
            detail = f"pipelines in the files use it: {', '.join(using)}"
            going.said(Outcome(kind, name, "deleted", SKIPPED, detail))
            continue
        act = partial(_delete, going.api, f"connections/{now[(kind, name)][1]['id']}")
        going.attempt(kind, name, "deleted", act)


def _delete(api: Api, path: str, outcome: Outcome) -> None:
    _warned(api.delete(path), outcome)
