import uuid
from datetime import datetime, timedelta, timezone

from sqlalchemy.orm import Session
from tests.api.conftest import login
from tests.api.test_flow import _pipeline

from ferryman import VERSION
from ferryman.config import Settings
from ferryman.db.models.alert import AlertDelivery
from ferryman.db.models.job import Job, JobRun, SqlStepRun
from ferryman.db.models.pipeline_run import PipelineRun
from ferryman.db.models.process import Process
from ferryman.db.models.tenant import Tenant
from ferryman.enums import JobRunStatus, ProcessRole, RunStatus, ScheduleType


def _process(api_engine, role, name, *, seen_ago=0.0, state=None):
    now = datetime.now(timezone.utc)
    with Session(api_engine) as s:
        p = Process(
            id=uuid.uuid4(),
            role=role,
            name=name,
            version=VERSION,
            started_at=now - timedelta(hours=1),
            last_seen_at=now - timedelta(seconds=seen_ago),
            state=state or {},
        )
        s.add(p)
        s.commit()
        return str(p.id)


def _run(
    api_engine, tenant_id, pipeline_id, status, *, worker_id=None, scheduled_for=None, minutes_ago=5, process_id=None
):
    now = datetime.now(timezone.utc)
    with Session(api_engine) as s:
        run = PipelineRun(
            id=uuid.uuid4(),
            tenant_id=tenant_id,
            pipeline_id=pipeline_id,
            status=status,
            queued_at=now - timedelta(minutes=minutes_ago),
            started_at=None if status == RunStatus.QUEUED else now - timedelta(minutes=minutes_ago),
            scheduled_for=scheduled_for,
            worker_id=worker_id,
            process_id=uuid.UUID(process_id) if process_id else None,
        )
        s.add(run)
        s.commit()
        return str(run.id)


def test_it_needs_a_sign_in(client):
    assert client.get("/processes").status_code == 401


def test_a_member_is_refused(client, member):
    login(client, member)

    assert client.get("/processes").status_code == 403


def test_it_lists_each_process_with_the_scheduler_s_own_account_of_its_loop(client, user, api_engine):
    scheduler = _process(
        api_engine,
        ProcessRole.SCHEDULER,
        "scheduler-0",
        state={
            "last_tick_ago_seconds": 4.5,
            "tick_seconds": 0.042,
            "tick_errors": 1,
            "memory_bytes": 91_226_112,
            "cpu_percent": 1.5,
        },
    )
    worker = _process(api_engine, ProcessRole.WORKER, "worker-0")
    login(client, user)

    body = client.get("/processes").json()

    assert body["silent_after_seconds"] == 3 * Settings().worker_heartbeat_seconds
    seen = datetime.fromisoformat(body["processes"][0]["last_seen_at"])
    tick = body["processes"][0]["last_tick_at"]
    assert seen - datetime.fromisoformat(tick) == timedelta(seconds=4.5)
    assert [(p["id"], p["role"], p["name"], p["version"], p["responding"]) for p in body["processes"]] == [
        (scheduler, "SCHEDULER", "scheduler-0", VERSION, True),
        (worker, "WORKER", "worker-0", VERSION, True),
    ]
    first, second = body["processes"]
    assert (first["memory_bytes"], first["cpu_percent"]) == (91_226_112, 1.5)
    assert (second["memory_bytes"], second["cpu_percent"]) == (None, None)
    assert (first["last_tick_at"], first["tick_seconds"], first["tick_errors"], first["work"]) == (tick, 0.042, 1, [])
    assert (second["last_tick_at"], second["tick_seconds"], second["tick_errors"], second["work"]) == (
        None,
        None,
        None,
        [],
    )


def test_not_responding_is_never_later_than_the_stale_claim_threshold(client, user, api_engine, monkeypatch):
    monkeypatch.setenv("FERRYMAN_WORKER_HEARTBEAT_SECONDS", "30")
    monkeypatch.setenv("FERRYMAN_STALE_CLAIM_THRESHOLD_SECONDS", "60")
    _process(api_engine, ProcessRole.WORKER, "quiet", seen_ago=75)
    login(client, user)

    body = client.get("/processes").json()

    assert body["silent_after_seconds"] == 60
    assert [p["responding"] for p in body["processes"]] == [False]


def test_a_process_that_missed_three_heartbeats_is_not_responding(client, user, api_engine):
    late = 3 * Settings().worker_heartbeat_seconds
    _process(api_engine, ProcessRole.WORKER, "quiet", seen_ago=late + 5)
    _process(api_engine, ProcessRole.WORKER, "there", seen_ago=late - 5)
    login(client, user)

    body = client.get("/processes").json()

    assert {p["name"]: p["responding"] for p in body["processes"]} == {"quiet": False, "there": True}


def test_a_worker_shows_the_run_it_holds_and_no_other_worker_s(client, user, api_engine, tenant):
    pipeline_id = _pipeline(api_engine, tenant.id)
    other = _pipeline(api_engine, tenant.id, name="events")
    _process(api_engine, ProcessRole.WORKER, "worker-0")
    _process(api_engine, ProcessRole.WORKER, "worker-1")
    run_id = _run(api_engine, tenant.id, pipeline_id, RunStatus.MERGING, worker_id="worker-0")
    _run(api_engine, tenant.id, other, RunStatus.SUCCEEDED, worker_id="worker-1")
    login(client, user)

    body = client.get("/processes").json()

    busy, idle = body["processes"]
    assert [(w["kind"], w["run_id"], w["status"], w["pipeline_id"], w["pipeline_name"]) for w in busy["work"]] == [
        ("pipeline", run_id, "MERGING", str(pipeline_id), "orders")
    ]
    assert busy["work"][0]["since"] is not None
    assert idle["work"] == []


def test_a_worker_shows_the_sql_step_it_runs(client, user, api_engine, tenant):
    _process(api_engine, ProcessRole.WORKER, "worker-0")
    with Session(api_engine) as s:
        job = Job(id=uuid.uuid4(), tenant_id=tenant.id, name="nightly", schedule_type=ScheduleType.MANUAL)
        s.add(job)
        s.flush()
        job_run = JobRun(
            id=uuid.uuid4(),
            tenant_id=tenant.id,
            job_id=job.id,
            status=JobRunStatus.RUNNING,
            steps=[{"kind": "SQL", "name": "Refresh totals"}],
        )
        s.add(job_run)
        s.flush()
        step = SqlStepRun(
            id=uuid.uuid4(),
            tenant_id=tenant.id,
            job_run_id=job_run.id,
            position=0,
            connection_id=uuid.uuid4(),
            status=RunStatus.RUNNING,
            worker_id="worker-0",
            started_at=datetime.now(timezone.utc),
        )
        s.add(step)
        s.commit()
        expected = ("sql_step", str(step.id), "RUNNING", str(job.id), "nightly", str(job_run.id), "Refresh totals")
    login(client, user)

    (worker,) = client.get("/processes").json()["processes"]

    assert [
        (w["kind"], w["run_id"], w["status"], w["job_id"], w["job_name"], w["job_run_id"], w["step_name"])
        for w in worker["work"]
    ] == [expected]


def _sql_step(api_engine, tenant_id, status, *, worker_id=None, minutes_ago=5, scheduled_for=None):
    now = datetime.now(timezone.utc)
    with Session(api_engine) as s:
        job = Job(
            id=uuid.uuid4(), tenant_id=tenant_id, name=f"job-{uuid.uuid4().hex[:6]}", schedule_type=ScheduleType.MANUAL
        )
        s.add(job)
        s.flush()
        job_run = JobRun(
            id=uuid.uuid4(),
            tenant_id=tenant_id,
            job_id=job.id,
            status=JobRunStatus.RUNNING,
            steps=[{"kind": "SQL", "name": "Refresh totals"}],
        )
        s.add(job_run)
        s.flush()
        s.add(
            SqlStepRun(
                id=uuid.uuid4(),
                tenant_id=tenant_id,
                job_run_id=job_run.id,
                position=0,
                connection_id=uuid.uuid4(),
                status=status,
                worker_id=worker_id,
                queued_at=now - timedelta(minutes=minutes_ago),
                scheduled_for=scheduled_for,
            )
        )
        s.commit()


def test_the_oldest_wait_is_a_sql_step_s_when_that_is_what_has_waited_longest(client, user, api_engine, tenant):
    now = datetime.now(timezone.utc)
    _run(api_engine, tenant.id, _pipeline(api_engine, tenant.id), RunStatus.QUEUED, minutes_ago=3)
    _sql_step(api_engine, tenant.id, RunStatus.QUEUED, minutes_ago=9)
    login(client, user)

    queue = client.get("/processes").json()["queue"]

    assert (queue["waiting"], queue["sql_steps_waiting"]) == (1, 1)
    waited = now - datetime.fromisoformat(queue["oldest_waiting_since"])
    assert timedelta(minutes=8) < waited < timedelta(minutes=10)


def test_a_retry_waits_from_when_it_was_due_not_from_when_it_was_queued(client, user, api_engine, tenant):
    now = datetime.now(timezone.utc)
    _run(
        api_engine,
        tenant.id,
        _pipeline(api_engine, tenant.id),
        RunStatus.QUEUED,
        minutes_ago=90,
        scheduled_for=now - timedelta(minutes=3),
    )
    _sql_step(api_engine, tenant.id, RunStatus.QUEUED, minutes_ago=90, scheduled_for=now - timedelta(minutes=5))
    login(client, user)

    queue = client.get("/processes").json()["queue"]

    waited = now - datetime.fromisoformat(queue["oldest_waiting_since"])
    assert timedelta(minutes=4) < waited < timedelta(minutes=6)


def test_a_restarted_worker_s_old_row_does_not_show_the_run_its_successor_holds(client, user, api_engine, tenant):
    pipeline_id = _pipeline(api_engine, tenant.id)
    old = _process(api_engine, ProcessRole.WORKER, "worker-0", seen_ago=600)
    new = _process(api_engine, ProcessRole.WORKER, "worker-0")
    _run(api_engine, tenant.id, pipeline_id, RunStatus.RUNNING, worker_id="worker-0")
    login(client, user)

    work = {p["id"]: len(p["work"]) for p in client.get("/processes").json()["processes"]}

    assert work == {old: 0, new: 1}


def test_two_workers_sharing_a_worker_id_each_show_only_the_run_they_claimed(client, user, api_engine, tenant):
    # Two live workers started with one FERRYMAN_WORKER_ID each showed the other's runs: a claim
    # now keeps the claiming process's row.
    pipeline_id = _pipeline(api_engine, tenant.id)
    other = _pipeline(api_engine, tenant.id, name="events")
    first = _process(api_engine, ProcessRole.WORKER, "worker-0")
    second = _process(api_engine, ProcessRole.WORKER, "worker-0")
    idle = _process(api_engine, ProcessRole.WORKER, "worker-0")
    mine = _run(api_engine, tenant.id, pipeline_id, RunStatus.RUNNING, worker_id="worker-0", process_id=first)
    yours = _run(api_engine, tenant.id, other, RunStatus.RUNNING, worker_id="worker-0", process_id=second)
    login(client, user)

    work = {p["id"]: [w["run_id"] for w in p["work"]] for p in client.get("/processes").json()["processes"]}

    assert work == {first: [mine], second: [yours], idle: []}


def test_a_run_whose_claiming_process_has_no_row_shows_by_its_worker_s_name(client, user, api_engine, tenant):
    # Its worker's row was never written, or is gone: the run is still shown, as before claims
    # kept a row.
    pipeline_id = _pipeline(api_engine, tenant.id)
    worker = _process(api_engine, ProcessRole.WORKER, "worker-0")
    run_id = _run(
        api_engine, tenant.id, pipeline_id, RunStatus.RUNNING, worker_id="worker-0", process_id=str(uuid.uuid4())
    )
    login(client, user)

    [process] = client.get("/processes").json()["processes"]

    assert (process["id"], [w["run_id"] for w in process["work"]]) == (worker, [run_id])


def test_with_no_row_of_its_name_responding_a_run_shows_on_the_one_seen_last(client, user, api_engine, tenant):
    pipeline_id = _pipeline(api_engine, tenant.id)
    older = _process(api_engine, ProcessRole.WORKER, "worker-0", seen_ago=900)
    last = _process(api_engine, ProcessRole.WORKER, "worker-0", seen_ago=600)
    _run(api_engine, tenant.id, pipeline_id, RunStatus.RUNNING, worker_id="worker-0")
    login(client, user)

    work = {p["id"]: len(p["work"]) for p in client.get("/processes").json()["processes"]}

    assert work == {older: 0, last: 1}


def test_the_queue_counts_what_a_worker_could_claim_now(client, user, api_engine, tenant):
    now = datetime.now(timezone.utc)
    first = _pipeline(api_engine, tenant.id)
    second = _pipeline(api_engine, tenant.id, name="events")
    third = _pipeline(api_engine, tenant.id, name="users")
    _run(api_engine, tenant.id, first, RunStatus.QUEUED, minutes_ago=7)
    _run(api_engine, tenant.id, second, RunStatus.QUEUED, scheduled_for=now + timedelta(hours=1))
    _run(api_engine, tenant.id, third, RunStatus.RUNNING, worker_id="gone")
    with Session(api_engine) as s:
        s.add(
            AlertDelivery(
                id=uuid.uuid4(),
                tenant_id=tenant.id,
                channel_name="ops",
                event="run_failed",
                payload={},
                status="pending",
                next_attempt_at=now,
            )
        )
        s.commit()
    login(client, user)

    queue = client.get("/processes").json()["queue"]

    assert (queue["waiting"], queue["running"], queue["sql_steps_waiting"], queue["sql_steps_running"]) == (1, 1, 0, 0)
    waited = now - datetime.fromisoformat(queue["oldest_waiting_since"])
    assert timedelta(minutes=6) < waited < timedelta(minutes=8)
    assert queue["alerts_pending"] == 1
    assert queue["oldest_pending_alert_since"] is not None


def test_another_organization_s_runs_are_neither_work_nor_queue(client, user, api_engine):
    with Session(api_engine) as s:
        other = Tenant(id=uuid.uuid4(), name="other")
        s.add(other)
        s.commit()
        other_id = other.id
    theirs = _pipeline(api_engine, other_id)
    queued = _pipeline(api_engine, other_id, name="events")
    _process(api_engine, ProcessRole.WORKER, "worker-0")
    _run(api_engine, other_id, theirs, RunStatus.RUNNING, worker_id="worker-0")
    _run(api_engine, other_id, queued, RunStatus.QUEUED)
    login(client, user)

    body = client.get("/processes").json()

    assert body["processes"][0]["work"] == []
    assert (body["queue"]["waiting"], body["queue"]["running"]) == (0, 0)


def _started(api_engine, tenant_id, pipeline_id, *, started_ago, waited, due_after=None, prepared=None):
    # A finished run a worker started `started_ago` back, `waited` after it was queued; with
    # `due_after`, queued ahead of its time, as a retry is, and due that long after; with
    # `prepared`, claimed that long before it started (without, a run from before claims were kept).
    now = datetime.now(timezone.utc)
    started = now - started_ago
    with Session(api_engine) as s:
        s.add(
            PipelineRun(
                id=uuid.uuid4(),
                tenant_id=tenant_id,
                pipeline_id=pipeline_id,
                status=RunStatus.SUCCEEDED,
                queued_at=started - waited,
                scheduled_for=None if due_after is None else started - waited + due_after,
                claimed_at=None if prepared is None else started - prepared,
                started_at=started,
            )
        )
        s.commit()


def test_the_queue_wait_needs_a_sign_in_and_the_permission(client, member):
    assert client.get("/processes/queue-wait").status_code == 401
    login(client, member)
    assert client.get("/processes/queue-wait").status_code == 403


def test_the_queue_wait_is_each_hour_s_middle_and_longest_wait(client, user, api_engine, tenant):
    pipeline = _pipeline(api_engine, tenant.id)
    for waited in (10, 30, 200):
        _started(api_engine, tenant.id, pipeline, started_ago=timedelta(0), waited=timedelta(seconds=waited))
    _started(api_engine, tenant.id, pipeline, started_ago=timedelta(days=2), waited=timedelta(seconds=999))
    login(client, user)

    body = client.get("/processes/queue-wait").json()

    hours = body["hours"]
    assert len(hours) == 24
    assert [h["at"] for h in hours] == sorted(h["at"] for h in hours)
    assert (hours[-1]["runs"], hours[-1]["median_seconds"], hours[-1]["max_seconds"]) == (3, 30.0, 200.0)
    assert all((h["runs"], h["median_seconds"], h["max_seconds"]) == (0, None, None) for h in hours[:-1])


def test_a_run_queued_ahead_of_its_time_waits_only_from_when_it_was_due(client, user, api_engine, tenant):
    pipeline = _pipeline(api_engine, tenant.id)
    _started(
        api_engine,
        tenant.id,
        pipeline,
        started_ago=timedelta(0),
        waited=timedelta(minutes=10),
        due_after=timedelta(minutes=9),
    )
    login(client, user)

    last = client.get("/processes/queue-wait").json()["hours"][-1]

    assert (last["runs"], last["median_seconds"]) == (1, 60.0)


def test_the_queue_wait_ends_at_the_claim_not_when_the_run_had_prepared(client, user, api_engine, tenant):
    # started_at is written after the run has connected and prepared its table: two minutes of that
    # is the run's own work, not a wait for a worker.
    pipeline = _pipeline(api_engine, tenant.id)
    _started(
        api_engine,
        tenant.id,
        pipeline,
        started_ago=timedelta(0),
        waited=timedelta(seconds=125),
        prepared=timedelta(seconds=120),
    )
    login(client, user)

    # Whichever hour the claim fell in: two minutes ago can be the hour before this one.
    taken = [h for h in client.get("/processes/queue-wait").json()["hours"] if h["runs"]]

    assert [(h["runs"], h["median_seconds"]) for h in taken] == [(1, 5.0)]


def test_the_queue_wait_leaves_out_another_organization_s_runs(client, user, api_engine):
    with Session(api_engine) as s:
        other = Tenant(id=uuid.uuid4(), name="other")
        s.add(other)
        s.commit()
        other_id = other.id
    _started(api_engine, other_id, _pipeline(api_engine, other_id), started_ago=timedelta(0), waited=timedelta(60))
    login(client, user)

    assert all(h["runs"] == 0 for h in client.get("/processes/queue-wait").json()["hours"])
