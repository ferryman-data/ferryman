from datetime import datetime, timedelta, timezone

import pytest

from ferryman import parameters
from ferryman.enums import ParameterType
from ferryman.errors import PipelineConfigError
from ferryman.parameters import ParameterProblem, Value

ORDERS = {"kind": "PIPELINE", "pipeline_name": "Load orders"}


def sql(statement, name="report", beside=False) -> dict:
    return {"kind": "SQL", "name": name, "statement": statement, "with_previous": beside}


def test_a_text_names_each_parameter_once_in_the_order_it_first_appears():
    found = parameters.references(
        'SELECT {{ run.id }}, {{params.day}}, {{ steps[ "Load orders" ].rows_written }}, {{  run.id  }}, {{\nparams.day\n}}'
    )
    assert [r.key for r in found] == ["run.id", "params.day", 'steps["Load orders"].rows_written']


@pytest.mark.parametrize(
    "statement",
    [
        "SELECT '{{ not one }}'",
        'SELECT \'{"a": {{"b": 1}}}\'::jsonb',
        "SELECT {{ runs.id }}",
        "SELECT {{ }}",
        "SELECT 100 % 7, '{run.id}'",
    ],
)
def test_braces_that_start_with_no_root_are_the_texts_own(statement):
    assert parameters.references(statement) == []
    assert parameters.render(statement, None, _read, _null) == (statement, [])


@pytest.mark.parametrize(
    "inner",
    ["run", "run.id.more", "params.", "params.a b", "steps.orders.rows", "steps['orders'].rows", 'steps["a"]'],
)
def test_a_root_followed_by_anything_but_a_whole_parameter_is_refused(inner):
    with pytest.raises(ParameterProblem, match="is not a parameter"):
        parameters.references("SELECT {{ " + inner + " }}")


def test_a_job_whose_steps_name_what_is_there_passes():
    steps = [
        ORDERS,
        sql('SELECT {{ steps["Load orders"].watermark_after }}, {{ params.day }}, {{ run.scheduled_for }}'),
        sql('SELECT {{ steps["report"].rows_affected }}', name="audit"),
    ]
    parameters.check(steps, {"day": ParameterType.DATE})
    assert parameters.sources(steps, 2) == {'steps["report"].rows_affected': 1}


@pytest.mark.parametrize(
    ("steps", "said"),
    [
        ([sql("SELECT {{ params.day }}")], "Step 1 (report): {{ params.day }}: the job has no parameter named day."),
        ([sql("SELECT {{ run.finished }}")], "a run has no value named finished"),
        ([ORDERS, sql('SELECT {{ steps["orders"].rows_read }}')], 'no step named "orders"'),
        ([ORDERS, sql('SELECT {{ steps["Load orders"].rows_affected }}')], "has no value named rows_affected"),
        (
            [sql("SELECT 1", name="first"), sql('SELECT {{ steps["first"].rows_written }}')],
            "has no value named rows_written",
        ),
        # A step can't read a step that hasn't finished: itself, one beside it, one after it.
        ([ORDERS, sql('SELECT {{ steps["report"].rows_affected }}')], "has not finished when this step starts"),
        (
            [ORDERS, sql("SELECT 1", name="a"), sql('SELECT {{ steps["a"].rows_affected }}', name="b", beside=True)],
            "has not finished when this step starts",
        ),
        (
            [sql('SELECT {{ steps["later"].rows_affected }}'), sql("SELECT 1", name="later")],
            "has not finished when this step starts",
        ),
        (
            [
                sql("SELECT 1", name="same"),
                sql("SELECT 1", name="same"),
                sql('SELECT {{ steps["same"].rows_affected }}'),
            ],
            '2 steps are named "same"',
        ),
    ],
)
def test_a_step_naming_what_is_not_there_is_refused_with_its_step(steps, said):
    with pytest.raises(ParameterProblem) as refused:
        parameters.check(steps, {})
    assert said in str(refused.value)
    assert str(refused.value).startswith("Step ")


def test_a_step_beside_another_reads_the_steps_before_their_group():
    steps = [
        ORDERS,
        sql("SELECT 1", name="a"),
        sql('SELECT {{ steps["Load orders"].rows_read }}', name="b", beside=True),
    ]
    parameters.check(steps, {})


@pytest.mark.parametrize(
    ("kind", "raw", "text"),
    [
        (ParameterType.TEXT, "a 'quoted' value", "a 'quoted' value"),
        (ParameterType.TEXT, "", ""),
        (ParameterType.INTEGER, 42, "42"),
        (ParameterType.INTEGER, " -7 ", "-7"),
        (ParameterType.NUMBER, 1.5, "1.5"),
        (ParameterType.NUMBER, "1e3", "1000"),
        (ParameterType.NUMBER, 7, "7"),
        (ParameterType.DATE, "2026-11-30", "2026-11-30"),
        (ParameterType.TIMESTAMP, "2026-11-30T08:00:00+02:00", "2026-11-30T06:00:00+00:00"),
        (ParameterType.TIMESTAMP, "2026-11-30T06:00:00Z", "2026-11-30T06:00:00+00:00"),
        (
            ParameterType.TIMESTAMP,
            datetime(2026, 11, 30, 8, tzinfo=timezone(timedelta(hours=2))),
            "2026-11-30T06:00:00+00:00",
        ),
        (ParameterType.BOOLEAN, True, "true"),
        (ParameterType.BOOLEAN, "False", "false"),
        (ParameterType.DATE, None, None),
    ],
)
def test_a_value_has_one_text(kind, raw, text):
    assert parameters.canonical(kind, raw) == text


@pytest.mark.parametrize(
    ("kind", "raw", "said"),
    [
        (ParameterType.TEXT, 5, "must be text"),
        (ParameterType.TEXT, "x" * 257, "longer than 256 bytes"),
        (ParameterType.TEXT, "é" * 129, "longer than 256 bytes"),
        (ParameterType.TEXT, "a\x00b", "NUL"),
        (ParameterType.INTEGER, True, "whole number"),
        (ParameterType.INTEGER, "1.5", "whole number"),
        (ParameterType.INTEGER, 2**63, "64-bit"),
        (ParameterType.NUMBER, "NaN", "must be a number"),
        (ParameterType.NUMBER, "1.00000000001", "digits"),
        # Refused by its exponent, never written out to be counted.
        (ParameterType.NUMBER, "1e1000000", "digits"),
        (ParameterType.NUMBER, "0e1000000", "digits"),
        (ParameterType.NUMBER, "1e-1000000", "digits"),
        (ParameterType.NUMBER, "1" + "0" * 28, "digits"),
        (ParameterType.NUMBER, "1; DROP", "must be a number"),
        (ParameterType.TIMESTAMP, "0001-01-01T00:00:00+01:00", "outside the times"),
        (ParameterType.TIMESTAMP, "9999-12-31T23:59:59-01:00", "outside the times"),
        (ParameterType.DATE, "30/11/2026", "2026-01-31"),
        (ParameterType.DATE, 20261130, "2026-01-31"),
        (ParameterType.TIMESTAMP, "2026-11-30T06:00:00", "time zone"),
        (ParameterType.TIMESTAMP, "yesterday", "2026-01-31T08:00:00Z"),
        (ParameterType.BOOLEAN, "yes", "true or false"),
        (ParameterType.BOOLEAN, 1, "true or false"),
    ],
)
def test_a_value_that_is_not_of_its_type_is_refused_without_repeating_it(kind, raw, said):
    with pytest.raises(ValueError) as refused:
        parameters.canonical(kind, raw)
    assert said in str(refused.value)
    assert str(raw) not in str(refused.value) or len(str(raw)) < 3


def test_a_run_has_each_parameter_at_its_default_or_at_what_it_was_given():
    stored = [
        {"name": "day", "type": "DATE", "default": None},
        {"name": "limit", "type": "INTEGER", "default": "100"},
    ]
    assert parameters.for_run(None) is None
    assert parameters.for_run(stored) == {
        "day": {"type": "DATE", "value": None},
        "limit": {"type": "INTEGER", "value": "100"},
    }
    assert parameters.for_run(stored, {"day": "2026-11-30", "limit": None}) == {
        "day": {"type": "DATE", "value": "2026-11-30"},
        "limit": {"type": "INTEGER", "value": None},
    }
    with pytest.raises(ParameterProblem, match="Parameter day must be a date"):
        parameters.for_run(stored, {"day": "tomorrow"})
    with pytest.raises(ParameterProblem, match="no parameter named other"):
        parameters.for_run(stored, {"other": 1})


def _read(number, kind):
    return f"<{number}:{kind.value}>"


def _null(kind):
    return f"<null:{kind.value}>"


def test_a_text_is_rendered_with_expressions_and_never_with_a_value():
    values = {
        "params.day": Value(ParameterType.DATE, "2026-11-30"),
        "params.note": Value(ParameterType.TEXT, "'; DROP TABLE t; --"),
        "params.none": Value(ParameterType.INTEGER, None),
    }
    text, held = parameters.render(
        "DELETE FROM t WHERE day = {{ params.day }} AND note = {{params.note}} AND n IS NOT DISTINCT FROM "
        "{{ params.none }} OR day < {{ params.day }}",
        values,
        _read,
        _null,
    )
    assert text == (
        "DELETE FROM t WHERE day = <0:DATE> AND note = <1:TEXT> AND n IS NOT DISTINCT FROM <null:INTEGER> OR day < <0:DATE>"
    )
    assert held == ["2026-11-30", "'; DROP TABLE t; --"]


def test_a_text_is_not_rendered_without_a_value_for_each_parameter_or_with_one_too_long():
    with pytest.raises(PipelineConfigError, match="params.day"):
        parameters.render("SELECT {{ params.day }}", {}, _read, _null)
    with pytest.raises(PipelineConfigError, match="longer than 256 bytes"):
        parameters.render("SELECT {{ params.x }}", {"params.x": Value(ParameterType.TEXT, "x" * 300)}, _read, _null)
    with pytest.raises(PipelineConfigError, match="is not a parameter"):
        parameters.render("SELECT {{ params.x.y }}", {}, _read, _null)


def test_a_watermark_too_long_to_hold_stops_the_step_naming_the_parameter():
    steps = [ORDERS, sql('SELECT {{ steps["Load orders"].watermark_after }}')]
    with pytest.raises(PipelineConfigError, match="watermark_after.*longer than 256 bytes"):
        parameters.resolve(steps, 1, run={}, custom=None, outputs={"0": {"watermark_after": "x" * 300}})
