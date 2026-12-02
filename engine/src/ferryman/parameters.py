import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from typing import assert_never

from ferryman.enums import JobStepKind, ParameterType
from ferryman.errors import PipelineConfigError
from ferryman.utc import in_utc

# A job's parameters (#582): values a SQL step's text names as {{ ... }}. One is the job run's
# own (run.id), one its job defines and a run may be given (params.day), or one an earlier step
# produced (steps["Load orders"].rows_written). A value never becomes part of the text: the
# destination holds it on the session, in a statement of Ferryman's own, and the text gets a fixed
# expression that reads it (render). So a parameter is a value, never a name or a keyword, and
# the text a database is sent is the same whatever the value holds, wherever its author put it.

_TEXT, _INTEGER, _TIMESTAMP = ParameterType.TEXT, ParameterType.INTEGER, ParameterType.TIMESTAMP

RUN_FIELDS: dict[str, ParameterType] = {"id": _TEXT, "scheduled_for": _TIMESTAMP, "started_at": _TIMESTAMP}
PIPELINE_FIELDS: dict[str, ParameterType] = {
    "rows_read": _INTEGER,
    "rows_written": _INTEGER,
    "rows_inserted": _INTEGER,
    "rows_updated": _INTEGER,
    "rows_deleted": _INTEGER,
    "started_at": _TIMESTAMP,
    "completed_at": _TIMESTAMP,
    "watermark_before": _TEXT,
    "watermark_after": _TEXT,
}
SQL_FIELDS: dict[str, ParameterType] = {
    "rows_affected": _INTEGER,
    "started_at": _TIMESTAMP,
    "completed_at": _TIMESTAMP,
}

MAX_PARAMETERS = 20
NAME_PATTERN = r"^[a-z_][a-z0-9_]{0,62}$"
# Snowflake's limit for a session variable's text, kept on every destination: one rule.
MAX_VALUE_BYTES = 256
# A NUMBER as every destination can hold it: decimal(38, 10).
_NUMBER_WHOLE_DIGITS, _NUMBER_DECIMALS = 28, 10
_INT64 = 2**63

# Only a {{ }} that starts with one of the three roots is a parameter, and must then be a whole
# one: any other braces in a step's text are its own, sent as they are.
_REFERENCE = re.compile(r"\{\{\s*((?:run|params|steps)\b.*?)\s*\}\}", re.S)
_RUN = re.compile(r"run\.(\w+)")
_PARAM = re.compile(r"params\.(\w+)")
_STEP = re.compile(r'steps\[\s*"([^"]*)"\s*\]\.(\w+)')


class ParameterProblem(ValueError):
    pass


@dataclass(frozen=True)
class Value:
    # A parameter's value as it travels: its type, and its text (None is NULL).
    type: ParameterType
    text: str | None

    def stored(self) -> dict:
        return {"type": self.type.value, "value": self.text}


@dataclass(frozen=True)
class Reference:
    # `key` is the one spelling of it: what a step's values are kept under.
    key: str
    root: str
    name: str
    field: str = ""


def references(statement: str) -> list[Reference]:
    # Each parameter a text names, once, in the order it first appears.
    found: dict[str, Reference] = {}
    for match in _REFERENCE.finditer(statement):
        reference = _parse(match.group(1))
        found.setdefault(reference.key, reference)
    return list(found.values())


def _parse(inner: str) -> Reference:
    if (run := _RUN.fullmatch(inner)) is not None:
        return Reference(f"run.{run.group(1)}", "run", run.group(1))
    if (param := _PARAM.fullmatch(inner)) is not None:
        return Reference(f"params.{param.group(1)}", "params", param.group(1))
    if (step := _STEP.fullmatch(inner)) is not None:
        return Reference(f'steps["{step.group(1)}"].{step.group(2)}', "steps", step.group(1), step.group(2))
    raise ParameterProblem(
        f"{{{{ {inner} }}}} is not a parameter. "
        'Write {{ run.id }}, {{ params.name }} or {{ steps["Step name"].rows_written }}.'
    )


def step_label(step: Mapping) -> str:
    return step.get("pipeline_name") or step.get("name") or ""


def _group_start(steps: list, index: int) -> int:
    while index > 0 and steps[index].get("with_previous"):
        index -= 1
    return index


def _numbered(index: int, step: Mapping) -> str:
    return f"Step {index + 1} ({step_label(step)})"


def _source(steps: list, index: int, reference: Reference) -> int:
    # The step a steps[...] reference of step `index` reads: the one of that name, which must
    # have finished before this one starts, so never one beside it or after it.
    named = [i for i, step in enumerate(steps) if step_label(step) == reference.name]
    if not named:
        raise ParameterProblem(f'{{{{ {reference.key} }}}}: the job has no step named "{reference.name}".')
    if len(named) > 1:
        raise ParameterProblem(
            f'{{{{ {reference.key} }}}}: {len(named)} steps are named "{reference.name}". Rename one of them.'
        )
    source = named[0]
    if source >= _group_start(steps, index):
        raise ParameterProblem(
            f"{{{{ {reference.key} }}}}: {_numbered(source, steps[source])} has not finished when this step "
            "starts. A step can use values only from steps before it, never from one it runs beside."
        )
    fields = PIPELINE_FIELDS if steps[source]["kind"] == JobStepKind.PIPELINE.value else SQL_FIELDS
    if reference.field not in fields:
        raise ParameterProblem(
            f"{{{{ {reference.key} }}}}: {_numbered(source, steps[source])} has no value named "
            f"{reference.field}. It has {', '.join(fields)}."
        )
    return source


def sources(steps: list, index: int) -> dict[str, int]:
    # For a SQL step, the step each of its steps[...] references reads, by the reference's key.
    # Raises ParameterProblem for a text that names something that isn't there.
    out: dict[str, int] = {}
    for reference in references(steps[index].get("statement") or ""):
        if reference.root == "steps":
            out[reference.key] = _source(steps, index, reference)
    return out


def check(steps: list, defined: Mapping[str, ParameterType]) -> None:
    # Every parameter every SQL step names exists, for a job's steps in the shape a job run keeps
    # them (jobs.snapshot). Raises ParameterProblem, its words starting with the step.
    for index, step in enumerate(steps):
        if step["kind"] != JobStepKind.SQL.value:
            continue
        try:
            for reference in references(step.get("statement") or ""):
                if reference.root == "run" and reference.name not in RUN_FIELDS:
                    raise ParameterProblem(
                        f"{{{{ {reference.key} }}}}: a run has no value named {reference.name}. "
                        f"It has {', '.join(RUN_FIELDS)}."
                    )
                if reference.root == "params" and reference.name not in defined:
                    raise ParameterProblem(
                        f"{{{{ {reference.key} }}}}: the job has no parameter named {reference.name}."
                    )
                if reference.root == "steps":
                    _source(steps, index, reference)
        except ParameterProblem as exc:
            raise ParameterProblem(f"{_numbered(index, step)}: {exc}") from None


def _fits(text: str) -> str:
    if "\x00" in text:
        raise ValueError("can't hold a NUL character")
    if len(text.encode()) > MAX_VALUE_BYTES:
        raise ValueError(f"is longer than {MAX_VALUE_BYTES} bytes")
    return text


def canonical(kind: ParameterType, raw: object) -> str | None:
    # The one text of a value of this type, from what a request or a run gives: the JSON value, or
    # its text. Raises ValueError saying what is wrong with it, never repeating the value.
    if raw is None:
        return None
    match kind:
        case ParameterType.TEXT:
            if not isinstance(raw, str):
                raise ValueError("must be text")
            return _fits(raw)
        case ParameterType.INTEGER:
            if isinstance(raw, bool) or not isinstance(raw, (int, str)):
                raise ValueError("must be a whole number")
            try:
                whole = int(raw.strip()) if isinstance(raw, str) else raw
            except ValueError:
                raise ValueError("must be a whole number") from None
            if not -_INT64 <= whole < _INT64:
                raise ValueError("is outside the range of a 64-bit integer")
            return str(whole)
        case ParameterType.NUMBER:
            if isinstance(raw, bool) or not isinstance(raw, (int, float, str, Decimal)):
                raise ValueError("must be a number")
            try:
                number = Decimal(repr(raw) if isinstance(raw, float) else str(raw).strip())
            except InvalidOperation:
                raise ValueError("must be a number") from None
            if not number.is_finite():
                raise ValueError("must be a number")
            # Judged from the exponent, before the digits are written out: 1e1000000 is nine
            # characters and a million digits.
            exponent = number.as_tuple().exponent
            assert isinstance(exponent, int)
            if number.adjusted() >= _NUMBER_WHOLE_DIGITS or -exponent > _NUMBER_DECIMALS:
                raise ValueError(
                    f"has more than {_NUMBER_WHOLE_DIGITS} digits before the decimal point "
                    f"or {_NUMBER_DECIMALS} after it"
                )
            return format(number, "f")
        case ParameterType.DATE:
            if not isinstance(raw, str):
                raise ValueError("must be a date written as 2026-01-31")
            try:
                return date.fromisoformat(raw.strip()).isoformat()
            except ValueError:
                raise ValueError("must be a date written as 2026-01-31") from None
        case ParameterType.TIMESTAMP:
            if isinstance(raw, datetime):
                moment = raw
            elif isinstance(raw, str):
                try:
                    moment = datetime.fromisoformat(raw.strip())
                except ValueError:
                    raise ValueError("must be a time written as 2026-01-31T08:00:00Z") from None
            else:
                raise ValueError("must be a time written as 2026-01-31T08:00:00Z")
            if moment.tzinfo is None:
                raise ValueError("must say its time zone, as in 2026-01-31T08:00:00Z")
            try:
                return in_utc(moment).isoformat()
            except OverflowError:
                # 0001-01-01T00:00:00+01:00 reads as a time and has no UTC to be written in.
                raise ValueError("is outside the times that can be held") from None
        case ParameterType.BOOLEAN:
            if isinstance(raw, bool):
                return "true" if raw else "false"
            if isinstance(raw, str) and raw.strip().lower() in ("true", "false"):
                return raw.strip().lower()
            raise ValueError("must be true or false")
        case _:
            assert_never(kind)


def definitions(stored: list | None) -> dict[str, ParameterType]:
    return {p["name"]: ParameterType(p["type"]) for p in stored or ()}


def for_run(stored: list | None, given: Mapping[str, object] | None = None) -> dict | None:
    # The values a job run is queued with (JobRun.parameters): each of the job's parameters at its
    # default, or at what the run was given. Raises ParameterProblem for a name the job doesn't
    # define or a value that isn't of its type.
    given = dict(given or {})
    out: dict = {}
    for parameter in stored or ():
        name, kind = parameter["name"], ParameterType(parameter["type"])
        text = parameter.get("default")
        if name in given:
            try:
                text = canonical(kind, given.pop(name))
            except ValueError as exc:
                raise ParameterProblem(f"Parameter {name} {exc}.") from None
        out[name] = Value(kind, text).stored()
    if given:
        raise ParameterProblem(f"The job has no parameter named {sorted(given)[0]}.")
    return out or None


def _output_text(kind: ParameterType, raw: object) -> str | None:
    # A value a step produced, as kept on its job run (JobRun.outputs): a count, an ISO time, or
    # a watermark as its checkpoint holds it.
    if raw is None:
        return None
    if kind == ParameterType.TEXT and not isinstance(raw, str):
        raw = str(raw)
    return canonical(kind, raw)


def resolve(
    steps: list,
    index: int,
    *,
    run: Mapping[str, object],
    custom: Mapping | None,
    outputs: Mapping | None,
) -> dict[str, Value]:
    # The value of every parameter step `index` names, by its key, for the run that is about to
    # send it. `run` holds the job run's own values, `custom` its parameters as it was queued with
    # them and `outputs` what its earlier steps produced. A value that isn't there is a
    # PipelineConfigError naming the parameter: sending the text without it would run other SQL.
    step = steps[index]
    values: dict[str, Value] = {}
    try:
        for reference in references(step.get("statement") or ""):
            if reference.root == "run":
                if reference.name not in RUN_FIELDS:
                    raise ParameterProblem(f"{{{{ {reference.key} }}}}: a run has no value named {reference.name}.")
                kind = RUN_FIELDS[reference.name]
                values[reference.key] = Value(kind, _output_text(kind, run.get(reference.name)))
            elif reference.root == "params":
                held = (custom or {}).get(reference.name)
                if held is None:
                    raise ParameterProblem(
                        f"{{{{ {reference.key} }}}}: this run was queued with no parameter named {reference.name}."
                    )
                values[reference.key] = Value(ParameterType(held["type"]), held["value"])
            else:
                source = _source(steps, index, reference)
                produced = (outputs or {}).get(str(source))
                if produced is None:
                    raise ParameterProblem(
                        f"{{{{ {reference.key} }}}}: {_numbered(source, steps[source])} did not run in this "
                        "job run, so it has no values."
                    )
                fields = PIPELINE_FIELDS if steps[source]["kind"] == JobStepKind.PIPELINE.value else SQL_FIELDS
                kind = fields[reference.field]
                try:
                    values[reference.key] = Value(kind, _output_text(kind, produced.get(reference.field)))
                except ValueError as exc:
                    raise ParameterProblem(f"{{{{ {reference.key} }}}}: its value {exc}.") from None
    except ParameterProblem as exc:
        raise PipelineConfigError(str(exc)) from None
    return values


def render(
    statement: str,
    values: Mapping[str, Value] | None,
    read: Callable[[int, ParameterType], str],
    null: Callable[[ParameterType], str],
) -> tuple[str, list[str]]:
    # A step's text with each parameter replaced by the destination's own expression for it, and
    # the texts the destination holds on the session for them, in order: `read(n, type)` is the
    # expression that reads the nth as that type, `null(type)` a NULL of it. Neither is ever given
    # a value, so nothing a value holds reaches the text. A text that names no parameter comes
    # back as it is.
    held: list[str] = []
    places: dict[str, str] = {}

    def swap(match: re.Match) -> str:
        try:
            key = _parse(match.group(1)).key
        except ParameterProblem as exc:
            raise PipelineConfigError(str(exc)) from None
        if key not in places:
            value = (values or {}).get(key)
            if value is None:
                raise PipelineConfigError(f"{{{{ {key} }}}} has no value in this run")
            if value.text is None:
                places[key] = null(value.type)
            else:
                if len(value.text.encode()) > MAX_VALUE_BYTES:
                    raise PipelineConfigError(f"{{{{ {key} }}}}: its value is longer than {MAX_VALUE_BYTES} bytes")
                held.append(value.text)
                places[key] = read(len(held) - 1, value.type)
        return places[key]

    return _REFERENCE.sub(swap, statement), held
