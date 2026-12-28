import uuid
from datetime import datetime, timedelta, timezone

import pytest
import sqlalchemy as sa
from sqlalchemy.orm import Session
from tests.api.conftest import login

from ferryman.db.models.audit import AuditEvent
from ferryman.db.models.connection import Connection
from ferryman.db.models.pipeline import Pipeline
from ferryman.db.models.pipeline_run import PipelineRun
from ferryman.db.models.tenant import Tenant
from ferryman.enums import (
    DeleteStrategy,
    PipelineStatus,
    ReadStrategy,
    RunStatus,
    ScheduleType,
    WriteMode,
)

T0 = datetime(2026, 10, 20, 12, 0, tzinfo=timezone.utc)


def _pipeline(api_engine, tenant_id, read=ReadStrategy.INCREMENTAL, cursor="updated_at"):
    with Session(api_engine) as s:
        sc = Connection(
            is_source=True,
            id=uuid.uuid4(),
            tenant_id=tenant_id,
            name=f"s-{uuid.uuid4().hex[:6]}",
            connector="postgres",
            config={},
        )
        dc = Connection(
            is_destination=True,
            id=uuid.uuid4(),
            tenant_id=tenant_id,
            name=f"d-{uuid.uuid4().hex[:6]}",
            connector="postgres",
            config={},
        )
        s.add_all([sc, dc])
        s.flush()
        p = Pipeline(
            id=uuid.uuid4(),
            tenant_id=tenant_id,
            name=f"orders-{uuid.uuid4().hex[:6]}",
            source_config_id=sc.id,
            destination_config_id=dc.id,
            stream="orders",
            read_strategy=read,
            primary_key_columns=["id"],
            write_mode=WriteMode.MERGE,
            delete_strategy=DeleteStrategy.HARD_DELETE if read == ReadStrategy.CDC else DeleteStrategy.IGNORE,
            read_config={"cursor_column": cursor} if read == ReadStrategy.INCREMENTAL else None,
            schedule_type=ScheduleType.MANUAL,
            status=PipelineStatus.ACTIVE,
        )
        s.add(p)
        s.commit()
        return p.id


def _run(api_engine, tenant_id, pipeline_id, status=RunStatus.SUCCEEDED, checkpoint=None, hours_ago=1):
    with Session(api_engine) as s:
        r = PipelineRun(
            id=uuid.uuid4(),
            tenant_id=tenant_id,
            pipeline_id=pipeline_id,
            status=status,
            queued_at=T0 - timedelta(hours=hours_ago),
            completed_at=T0 - timedelta(hours=hours_ago) + timedelta(minutes=1),
            checkpoint_data=checkpoint,
        )
        s.add(r)
        s.commit()
        return r.id


def _wm(value, column="updated_at"):
    return {"cursor_column": column, "cursor_value": value}


def _stored(api_engine, pipeline_id):
    with Session(api_engine) as s:
        p = s.get(Pipeline, pipeline_id)
        # SQL NULL once cleared, not a stored JSON null, which IS NOT NULL.
        assert s.scalar(sa.select(Pipeline.restart_from.is_(None)).where(Pipeline.id == pipeline_id)) == (
            p.restart_from is None
        )
        return p.restart_from, p.restart_id


def test_restart_from_the_beginning_is_recorded_on_the_pipeline_and_shown(client, user, api_engine):
    pid = _pipeline(api_engine, user.tenant_id)
    login(client, user)
    r = client.put(f"/pipelines/{pid}/restart", json={"from": "start"})
    assert r.status_code == 200
    assert r.json()["restart"]["from"] == "start"
    restart, rid = _stored(api_engine, pid)
    assert restart["from"] == "start" and rid is not None
    assert client.get(f"/pipelines/{pid}").json()["restart"]["from"] == "start"


def test_restart_from_a_run_copies_its_watermark(client, user, api_engine):
    pid = _pipeline(api_engine, user.tenant_id)
    run_id = _run(api_engine, user.tenant_id, pid, checkpoint=_wm("2026-10-19T08:00:00+00:00"))
    login(client, user)
    r = client.put(f"/pipelines/{pid}/restart", json={"from": "run", "run_id": str(run_id)})
    assert r.status_code == 200
    out = r.json()["restart"]
    assert (out["from"], out["run_id"], out["cursor_column"], out["cursor_value"]) == (
        "run",
        str(run_id),
        "updated_at",
        "2026-10-19T08:00:00+00:00",
    )
    # Copied in: purging the run later changes nothing.
    with Session(api_engine) as s:
        s.execute(sa.delete(PipelineRun).where(PipelineRun.id == run_id))
        s.commit()
    assert _stored(api_engine, pid)[0]["cursor_value"] == "2026-10-19T08:00:00+00:00"


def test_restart_from_a_capped_part_that_stopped_inside_a_tie_says_so(client, user, api_engine):
    pid = _pipeline(api_engine, user.tenant_id)
    stopped = _run(
        api_engine,
        user.tenant_id,
        pid,
        checkpoint={
            **_wm("2026-10-19T08:00:00+00:00"),
            "resume": {"cursor": "2026-10-19T08:00:00+00:00", "key": [3]},
            "key_columns": ["id"],
        },
    )
    finished = _run(api_engine, user.tenant_id, pid, checkpoint=_wm("2026-10-19T09:00:00+00:00"), hours_ago=2)
    login(client, user)
    assert client.put(f"/pipelines/{pid}/restart", json={"from": "run", "run_id": str(stopped)}).status_code == 200
    assert _stored(api_engine, pid)[0]["partial_watermark"] is True
    assert client.put(f"/pipelines/{pid}/restart", json={"from": "run", "run_id": str(finished)}).status_code == 200
    assert _stored(api_engine, pid)[0]["partial_watermark"] is False


def test_an_integer_watermark_stays_a_number(client, user, api_engine):
    pid = _pipeline(api_engine, user.tenant_id, cursor="seq")
    run_id = _run(api_engine, user.tenant_id, pid, checkpoint=_wm(41, "seq"))
    login(client, user)
    out = client.put(f"/pipelines/{pid}/restart", json={"from": "run", "run_id": str(run_id)}).json()
    assert out["restart"]["cursor_value"] == 41
    assert client.get(f"/pipelines/{pid}/restart-points").json()[0]["cursor_value"] == 41


@pytest.mark.parametrize("case", ["failed", "other_column", "other_pipeline", "unknown", "no_watermark"])
def test_only_a_successful_run_of_this_pipeline_with_a_watermark_on_its_cursor_can_be_chosen(
    client,
    user,
    api_engine,
    case,
):
    pid = _pipeline(api_engine, user.tenant_id)
    if case == "failed":
        run_id = _run(api_engine, user.tenant_id, pid, RunStatus.FAILED, _wm("x"))
    elif case == "other_column":
        run_id = _run(api_engine, user.tenant_id, pid, checkpoint=_wm("x", "created_at"))
    elif case == "other_pipeline":
        run_id = _run(api_engine, user.tenant_id, _pipeline(api_engine, user.tenant_id), checkpoint=_wm("x"))
    elif case == "no_watermark":
        run_id = _run(api_engine, user.tenant_id, pid, checkpoint=_wm(None))
    else:
        run_id = uuid.uuid4()
    login(client, user)
    r = client.put(f"/pipelines/{pid}/restart", json={"from": "run", "run_id": str(run_id)})
    assert r.status_code == 400
    assert "no watermark" in r.json()["detail"]
    assert _stored(api_engine, pid) == (None, None)


def test_a_run_restart_needs_a_run(client, user, api_engine):
    pid = _pipeline(api_engine, user.tenant_id)
    login(client, user)
    assert client.put(f"/pipelines/{pid}/restart", json={"from": "run"}).status_code == 400


def test_a_cdc_pipeline_restarts_only_from_the_beginning(client, user, api_engine):
    pid = _pipeline(api_engine, user.tenant_id, read=ReadStrategy.CDC)
    run_id = _run(api_engine, user.tenant_id, pid, checkpoint={"lsn": 100})
    login(client, user)
    r = client.put(f"/pipelines/{pid}/restart", json={"from": "run", "run_id": str(run_id)})
    assert r.status_code == 400
    assert "only restart from the beginning" in r.json()["detail"]
    assert client.put(f"/pipelines/{pid}/restart", json={"from": "start"}).status_code == 200
    assert client.get(f"/pipelines/{pid}/restart-points").json() == []


def test_a_full_load_pipeline_has_nothing_to_restart(client, user, api_engine):
    pid = _pipeline(api_engine, user.tenant_id, read=ReadStrategy.FULL_LOAD)
    login(client, user)
    r = client.put(f"/pipelines/{pid}/restart", json={"from": "start"})
    assert r.status_code == 400
    assert "nothing to restart" in r.json()["detail"]


def test_no_restart_while_a_run_is_in_progress(client, user, api_engine):
    pid = _pipeline(api_engine, user.tenant_id)
    _run(api_engine, user.tenant_id, pid, RunStatus.RUNNING)
    login(client, user)
    assert client.put(f"/pipelines/{pid}/restart", json={"from": "start"}).status_code == 409
    assert _stored(api_engine, pid) == (None, None)


def test_setting_it_again_replaces_it_under_a_new_id(client, user, api_engine):
    # The id is what stops a run that read the old one from clearing the new one.
    pid = _pipeline(api_engine, user.tenant_id)
    login(client, user)
    client.put(f"/pipelines/{pid}/restart", json={"from": "start"})
    first = _stored(api_engine, pid)[1]
    client.put(f"/pipelines/{pid}/restart", json={"from": "start"})
    assert _stored(api_engine, pid)[1] not in (None, first)


def test_cancel_clears_it_and_a_second_cancel_is_a_404(client, user, api_engine):
    pid = _pipeline(api_engine, user.tenant_id)
    login(client, user)
    client.put(f"/pipelines/{pid}/restart", json={"from": "start"})
    r = client.delete(f"/pipelines/{pid}/restart")
    assert (r.status_code, r.json()["restart"]) == (200, None)
    assert _stored(api_engine, pid) == (None, None)
    assert client.delete(f"/pipelines/{pid}/restart").status_code == 404


def test_restart_points_are_the_latest_successful_watermarks_on_the_current_cursor(client, user, api_engine):
    pid = _pipeline(api_engine, user.tenant_id)
    newest = _run(api_engine, user.tenant_id, pid, checkpoint=_wm("2026-10-20T10:00:00+00:00"), hours_ago=1)
    _run(api_engine, user.tenant_id, pid, RunStatus.FAILED, _wm("2026-10-20T09:00:00+00:00"), hours_ago=2)
    _run(api_engine, user.tenant_id, pid, checkpoint=_wm("2026-10-19T00:00:00+00:00", "created_at"), hours_ago=3)
    older = _run(api_engine, user.tenant_id, pid, checkpoint=_wm("2026-10-18T10:00:00+00:00"), hours_ago=4)
    login(client, user)
    points = client.get(f"/pipelines/{pid}/restart-points").json()
    assert [(p["run_id"], p["cursor_value"]) for p in points] == [
        (str(newest), "2026-10-20T10:00:00+00:00"),
        (str(older), "2026-10-18T10:00:00+00:00"),
    ]


def test_runs_that_moved_nothing_share_one_restart_point(client, user, api_engine):
    # A run that reads no rows keeps the watermark before it: one point per run offered the same
    # restart many times over, each under another time.
    pid = _pipeline(api_engine, user.tenant_id)
    _run(api_engine, user.tenant_id, pid, checkpoint=_wm("2026-10-20T10:00:00+00:00"), hours_ago=1)
    _run(api_engine, user.tenant_id, pid, checkpoint=_wm("2026-10-20T10:00:00+00:00"), hours_ago=2)
    reached = _run(api_engine, user.tenant_id, pid, checkpoint=_wm("2026-10-20T10:00:00+00:00"), hours_ago=3)
    older = _run(api_engine, user.tenant_id, pid, checkpoint=_wm("2026-10-18T10:00:00+00:00"), hours_ago=4)
    login(client, user)
    points = client.get(f"/pipelines/{pid}/restart-points").json()
    assert [(p["run_id"], p["cursor_value"], p["later_runs"]) for p in points] == [
        (str(reached), "2026-10-20T10:00:00+00:00", 2),
        (str(older), "2026-10-18T10:00:00+00:00", 0),
    ]
    assert points[0]["completed_at"].startswith((T0 - timedelta(hours=3) + timedelta(minutes=1)).isoformat()[:19])


def test_a_watermark_a_capped_part_stopped_at_is_one_point_and_restarts_from_that_part(client, user, api_engine):
    # The dialog shows the watermark alone, so one value is one point. From the capped part the
    # next run reads at the watermark again, which reads no less than from the run after it.
    pid = _pipeline(api_engine, user.tenant_id)
    _run(api_engine, user.tenant_id, pid, checkpoint=_wm("2026-10-20T10:00:00+00:00"), hours_ago=1)
    part = _run(
        api_engine,
        user.tenant_id,
        pid,
        checkpoint={**_wm("2026-10-20T10:00:00+00:00"), "resume": {"cursor": "2026-10-20T10:00:00+00:00", "key": [7]}},
        hours_ago=2,
    )
    _run(api_engine, user.tenant_id, pid, checkpoint=_wm("2026-10-20T10:00:00+00:00"), hours_ago=3)
    login(client, user)
    points = client.get(f"/pipelines/{pid}/restart-points").json()
    # One run is later than the part named, not two: the count stays about that run.
    assert [(p["run_id"], p["later_runs"]) for p in points] == [(str(part), 1)]
    r = client.put(f"/pipelines/{pid}/restart", json={"from": "run", "run_id": points[0]["run_id"]})
    assert r.status_code == 200 and _stored(api_engine, pid)[0]["partial_watermark"] is True


def test_a_restart_point_carries_its_watermark_as_text(client, user, api_engine):
    # A JSON number past 2^53 is rounded by the browser before it is shown.
    pid = _pipeline(api_engine, user.tenant_id)
    _run(api_engine, user.tenant_id, pid, checkpoint=_wm(9007199254740993), hours_ago=1)
    login(client, user)
    points = client.get(f"/pipelines/{pid}/restart-points").json()
    assert [(p["cursor_text"], p["cursor_value"]) for p in points] == [("9007199254740993", 9007199254740993)]
    restart = client.put(f"/pipelines/{pid}/restart", json={"from": "run", "run_id": points[0]["run_id"]}).json()
    assert restart["restart"]["cursor_text"] == "9007199254740993"
    assert client.put(f"/pipelines/{pid}/restart", json={"from": "start"}).json()["restart"]["cursor_text"] is None


def test_only_runs_that_stored_the_watermark_as_the_latest_did_are_restart_points(client, user, api_engine):
    # A cursor column whose type changed leaves 41 in one checkpoint and "41" in another. A
    # restart copies the value as stored, and the column as it is now may refuse the other type:
    # after text, integer, text again, the integer run is no point, and the text ones are.
    pid = _pipeline(api_engine, user.tenant_id)
    latest = _run(api_engine, user.tenant_id, pid, checkpoint=_wm("50"), hours_ago=1)
    _run(api_engine, user.tenant_id, pid, checkpoint=_wm(41), hours_ago=2)
    as_text = _run(api_engine, user.tenant_id, pid, checkpoint=_wm("41"), hours_ago=3)
    login(client, user)
    points = client.get(f"/pipelines/{pid}/restart-points").json()
    assert [(p["run_id"], p["cursor_value"], p["later_runs"]) for p in points] == [
        (str(latest), "50", 0),
        (str(as_text), "41", 0),
    ]


def test_restart_points_reach_past_many_runs_at_one_watermark(client, user, api_engine):
    # Sixty quiet runs filled the whole list with one watermark and hid every earlier one.
    pid = _pipeline(api_engine, user.tenant_id)
    for hour in range(1, 71):
        _run(api_engine, user.tenant_id, pid, checkpoint=_wm("2026-10-20T10:00:00+00:00"), hours_ago=hour)
    for n in range(25):
        _run(api_engine, user.tenant_id, pid, checkpoint=_wm(f"2026-09-{n + 1:02d}T00:00:00+00:00"), hours_ago=100 + n)
    login(client, user)
    points = client.get(f"/pipelines/{pid}/restart-points").json()
    assert len(points) == 20
    assert (points[0]["cursor_value"], points[0]["later_runs"]) == ("2026-10-20T10:00:00+00:00", 69)
    assert [p["cursor_value"] for p in points[1:4]] == [f"2026-09-{d:02d}T00:00:00+00:00" for d in (1, 2, 3)]


def _moved(api_engine, pipeline_id, hours_ago):
    with Session(api_engine) as s:
        s.get(Pipeline, pipeline_id).moved_at = T0 - timedelta(hours=hours_ago)
        s.commit()


def test_no_run_from_before_a_move_is_a_restart_point(client, user, api_engine):
    # #161: its watermark is the old place's, so restarting from it would skip rows of the new one.
    pid = _pipeline(api_engine, user.tenant_id)
    since = _run(api_engine, user.tenant_id, pid, checkpoint=_wm("2026-10-20T10:00:00+00:00"), hours_ago=1)
    before = _run(api_engine, user.tenant_id, pid, checkpoint=_wm("2026-10-20T09:00:00+00:00"), hours_ago=3)
    _moved(api_engine, pid, hours_ago=2)
    login(client, user)

    points = client.get(f"/pipelines/{pid}/restart-points").json()
    r = client.put(f"/pipelines/{pid}/restart", json={"from": "run", "run_id": str(before)})

    assert [p["run_id"] for p in points] == [str(since)]
    assert r.status_code == 400, r.text
    assert r.json()["detail"] == "That run is from before the pipeline's connection moved: it read from the old place"
    assert _stored(api_engine, pid) == (None, None)
    assert client.put(f"/pipelines/{pid}/restart", json={"from": "run", "run_id": str(since)}).status_code == 200


def test_restarts_are_audited_without_the_watermark(client, user, api_engine):
    pid = _pipeline(api_engine, user.tenant_id)
    run_id = _run(api_engine, user.tenant_id, pid, checkpoint=_wm("secret-ish-value"))
    login(client, user)
    client.put(f"/pipelines/{pid}/restart", json={"from": "run", "run_id": str(run_id)})
    client.delete(f"/pipelines/{pid}/restart")
    with Session(api_engine) as s:
        events = s.execute(
            sa.select(AuditEvent.action, AuditEvent.detail)
            .where(AuditEvent.action.startswith("pipeline.restart"))
            .order_by(AuditEvent.created_at)
        ).all()
    assert [a for a, _ in events] == ["pipeline.restart", "pipeline.restart_cancel"]
    assert events[0][1] == {"from": "run", "run_id": str(run_id)}
    assert "secret-ish-value" not in str(events)


def test_a_member_can_restart_since_members_edit_pipelines(client, member, api_engine):
    pid = _pipeline(api_engine, member.tenant_id)
    login(client, member)
    assert client.put(f"/pipelines/{pid}/restart", json={"from": "start"}).status_code == 200


def test_another_tenant_s_pipeline_is_a_404(client, user, api_engine):
    with Session(api_engine) as s:
        other = Tenant(id=uuid.uuid4(), name="other")
        s.add(other)
        s.commit()
        other_id = other.id
    pid = _pipeline(api_engine, other_id)
    login(client, user)
    assert client.put(f"/pipelines/{pid}/restart", json={"from": "start"}).status_code == 404
    assert client.delete(f"/pipelines/{pid}/restart").status_code == 404
    assert client.get(f"/pipelines/{pid}/restart-points").status_code == 404


def test_from_must_be_start_or_run(client, user, api_engine):
    pid = _pipeline(api_engine, user.tenant_id)
    login(client, user)
    assert client.put(f"/pipelines/{pid}/restart", json={"from": "yesterday"}).status_code == 422


@pytest.mark.parametrize(
    "patch",
    [
        {"read_config": {"cursor_column": "created_at"}},
        {"read_strategy": "FULL_LOAD", "read_config": None},
    ],
)
def test_an_edit_that_would_strand_a_pending_rewind_is_refused(client, user, api_engine, patch):
    pid = _pipeline(api_engine, user.tenant_id)
    run_id = _run(api_engine, user.tenant_id, pid, checkpoint=_wm("2026-10-19T08:00:00+00:00"))
    login(client, user)
    client.put(f"/pipelines/{pid}/restart", json={"from": "run", "run_id": str(run_id)})
    r = client.patch(f"/pipelines/{pid}", json=patch)
    assert r.status_code == 409
    assert "Cancel the restart" in r.json()["detail"]
    assert client.patch(f"/pipelines/{pid}", json={"name": "renamed-orders"}).status_code == 200
    client.delete(f"/pipelines/{pid}/restart")
    assert client.patch(f"/pipelines/{pid}", json=patch).status_code == 200


def test_a_restart_from_the_beginning_does_not_hold_up_an_edit(client, user, api_engine):
    pid = _pipeline(api_engine, user.tenant_id)
    login(client, user)
    client.put(f"/pipelines/{pid}/restart", json={"from": "start"})
    assert client.patch(f"/pipelines/{pid}", json={"read_config": {"cursor_column": "created_at"}}).status_code == 200


def test_a_restart_can_be_set_while_a_canceled_run_is_still_letting_go(client, user, api_engine):
    # That run's hold on its connections' limits is on its own row, which setting the next run's
    # start doesn't touch: only a delete waits for it (Copilot's review of #480).
    from datetime import datetime, timedelta, timezone

    pipeline_id = _pipeline(api_engine, user.tenant_id)
    with Session(api_engine) as s:
        s.add(
            PipelineRun(
                id=uuid.uuid4(),
                tenant_id=user.tenant_id,
                pipeline_id=pipeline_id,
                status=RunStatus.CANCELED,
                releasing_until=datetime.now(timezone.utc) + timedelta(minutes=10),
                releasing_token=uuid.uuid4(),
            )
        )
        s.commit()
    login(client, user)

    r = client.put(f"/pipelines/{pipeline_id}/restart", json={"from": "start"})

    assert r.status_code == 200, r.text
