import uuid
from datetime import datetime, timedelta, timezone

from sqlalchemy.orm import Session
from tests.api.conftest import login

from ferryman.api.queued import cancel_queued
from ferryman.db.models.connection import Connection
from ferryman.db.models.pipeline import Pipeline
from ferryman.db.models.pipeline_run import PipelineRun
from ferryman.enums import CancelCause, DeleteStrategy, PipelineStatus, ReadStrategy, RunStatus, ScheduleType, WriteMode

NOW = datetime.now(timezone.utc)


def _pipeline(api_engine, tenant_id):
    with Session(api_engine) as s:
        conn = Connection(
            id=uuid.uuid4(),
            tenant_id=tenant_id,
            name=f"pg-{uuid.uuid4().hex[:6]}",
            connector="postgres",
            is_source=True,
            is_destination=True,
            config={"host": "h", "dbname": "d"},
        )
        s.add(conn)
        s.flush()
        p = Pipeline(
            id=uuid.uuid4(),
            tenant_id=tenant_id,
            name=f"p-{uuid.uuid4().hex[:6]}",
            source_config_id=conn.id,
            destination_config_id=conn.id,
            stream="orders",
            read_strategy=ReadStrategy.INCREMENTAL,
            read_config={"cursor_column": "updated_at"},
            primary_key_columns=["id"],
            write_mode=WriteMode.MERGE,
            delete_strategy=DeleteStrategy.IGNORE,
            target_config={"namespace": "dw", "table": "orders"},
            schedule_type=ScheduleType.FIXED_INTERVAL,
            schedule_config={"interval_seconds": 3600},
            status=PipelineStatus.ACTIVE,
        )
        s.add(p)
        s.commit()
        return p.id


def _run(api_engine, tenant_id, pipeline_id, status=RunStatus.QUEUED, scheduled_for=None, attempt=1):
    with Session(api_engine) as s:
        r = PipelineRun(
            id=uuid.uuid4(),
            tenant_id=tenant_id,
            pipeline_id=pipeline_id,
            status=status,
            attempt=attempt,
            scheduled_for=scheduled_for,
            queued_at=NOW - timedelta(minutes=5),
        )
        s.add(r)
        s.commit()
        return r.id


def _status(api_engine, run_id):
    with Session(api_engine) as s:
        run = s.get(PipelineRun, run_id)
        return None if run is None else (run.status, run.error_message)


def _retry(api_engine, tenant_id, pid):
    # A failure, then its retry waiting out the backoff: QUEUED, due an hour from now.
    _run(api_engine, tenant_id, pid, RunStatus.FAILED)
    return _run(api_engine, tenant_id, pid, scheduled_for=NOW + timedelta(hours=1), attempt=2)


def test_only_runs_the_scheduler_queued_and_no_worker_claimed_are_canceled(api_engine, tenant):
    # One pipeline each: a pipeline has at most one active run (uix_pipeline_runs_one_active).
    runs = {}
    for case, status, at in [
        ("waiting", RunStatus.QUEUED, NOW + timedelta(hours=1)),
        ("due", RunStatus.QUEUED, NOW - timedelta(minutes=1)),
        ("manual", RunStatus.QUEUED, None),
        ("claimed", RunStatus.CLAIMED, NOW + timedelta(hours=1)),
    ]:
        pid = _pipeline(api_engine, tenant.id)
        runs[case] = (pid, _run(api_engine, tenant.id, pid, status, scheduled_for=at))
    pids = [pid for pid, _ in runs.values()]

    with Session(api_engine) as s:
        assert cancel_queued(s, pids, "Canceled: test", cause=CancelCause.EDIT, waiting_only=True) == [
            runs["waiting"][1]
        ]
        s.commit()
    assert _status(api_engine, runs["waiting"][1]) == (RunStatus.CANCELED, "Canceled: test")
    assert [_status(api_engine, runs[c][1])[0] for c in ("due", "manual", "claimed")] == [
        RunStatus.QUEUED,
        RunStatus.QUEUED,
        RunStatus.CLAIMED,
    ]

    # Not only those waiting: every one the scheduler queued, never a manual or a claimed one.
    with Session(api_engine) as s:
        assert cancel_queued(s, pids, "Canceled: test", cause=CancelCause.PAUSE, waiting_only=False) == [runs["due"][1]]
        s.commit()
    assert [_status(api_engine, runs[c][1])[0] for c in ("manual", "claimed")] == [RunStatus.QUEUED, RunStatus.CLAIMED]


def test_pausing_cancels_what_the_scheduler_queued_but_not_a_manual_run(client, user, api_engine):
    # #127: a paused pipeline kept its queued retry, which then ran.
    pid = _pipeline(api_engine, user.tenant_id)
    retry = _retry(api_engine, user.tenant_id, pid)
    login(client, user)

    assert client.post(f"/pipelines/{pid}/pause").status_code == 200

    assert _status(api_engine, retry) == (RunStatus.CANCELED, "Canceled: the pipeline was paused")
    # A manual run is still taken while paused.
    run = client.post(f"/pipelines/{pid}/runs")
    assert run.status_code in (200, 201, 202), run.text


def test_a_waiting_retry_no_longer_blocks_a_restart_and_is_replaced(client, user, api_engine):
    # #126: a retry waiting out its backoff read as "a run in progress".
    pid = _pipeline(api_engine, user.tenant_id)
    retry = _retry(api_engine, user.tenant_id, pid)
    login(client, user)

    r = client.put(f"/pipelines/{pid}/restart", json={"from": "start"})

    assert r.status_code == 200, r.text
    assert _status(api_engine, retry) == (RunStatus.CANCELED, "Canceled: the pipeline was set to restart")


def test_a_waiting_retry_is_replaced_by_run_now(client, user, api_engine):
    pid = _pipeline(api_engine, user.tenant_id)
    retry = _retry(api_engine, user.tenant_id, pid)
    login(client, user)

    r = client.post(f"/pipelines/{pid}/runs")

    assert r.status_code in (200, 201, 202), r.text
    assert _status(api_engine, retry) == (RunStatus.CANCELED, "Canceled: replaced by Run now")


def test_a_waiting_retry_no_longer_blocks_a_behavior_edit(client, user, api_engine):
    pid = _pipeline(api_engine, user.tenant_id)
    retry = _retry(api_engine, user.tenant_id, pid)
    login(client, user)

    r = client.patch(f"/pipelines/{pid}", json={"type_change": "REBUILD"})

    assert r.status_code == 200, r.text
    assert _status(api_engine, retry) == (RunStatus.CANCELED, "Canceled: the pipeline's behavior was changed")


def test_a_waiting_retry_no_longer_blocks_a_delete(client, user, api_engine, mocker):
    pid = _pipeline(api_engine, user.tenant_id)
    _retry(api_engine, user.tenant_id, pid)
    mocker.patch("ferryman.api.pipelines._connected_destination", return_value=mocker.Mock())
    login(client, user)

    r = client.delete(f"/pipelines/{pid}")

    assert r.status_code in (200, 204), r.text
    assert client.get(f"/pipelines/{pid}").status_code == 404


def test_a_retry_that_falls_due_while_a_delete_cleans_up_goes_with_the_pipeline(client, user, api_engine, mocker):
    # Copilot's review of #170: the early check passed it as waiting, and by the last step it was
    # due, so the delete refused and restored a pipeline whose table it may have dropped.
    pid = _pipeline(api_engine, user.tenant_id)
    retry = _retry(api_engine, user.tenant_id, pid)

    def destination_work(*_args, **_kwargs):
        # The retry's backoff ends during the destination work.
        later = mocker.patch("ferryman.api.queued.datetime")
        later.now.return_value = NOW + timedelta(hours=2)
        return mocker.Mock()

    mocker.patch("ferryman.api.pipelines._connected_destination", side_effect=destination_work)
    login(client, user)

    r = client.delete(f"/pipelines/{pid}")

    assert r.status_code in (200, 204), r.text
    assert _status(api_engine, retry) is None
    assert client.get(f"/pipelines/{pid}").status_code == 404


def test_a_run_a_worker_may_take_now_still_blocks(client, user, api_engine):
    # Due, so a worker can claim it at any moment: still a run in progress.
    pid = _pipeline(api_engine, user.tenant_id)
    due = _run(api_engine, user.tenant_id, pid, scheduled_for=NOW - timedelta(minutes=1))
    login(client, user)

    r = client.put(f"/pipelines/{pid}/restart", json={"from": "start"})

    assert r.status_code == 409
    assert _status(api_engine, due)[0] == RunStatus.QUEUED
