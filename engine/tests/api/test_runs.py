import uuid
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

from sqlalchemy.orm import Session
from tests.api.conftest import login

from ferryman.db.models.connection import Connection
from ferryman.db.models.pipeline import Pipeline
from ferryman.db.models.pipeline_run import PipelineRun
from ferryman.db.models.schema_change import SchemaChangeEvent
from ferryman.db.models.tenant import Tenant
from ferryman.enums import (
    DeleteStrategy,
    PipelineStatus,
    ReadStrategy,
    RunStatus,
    ScheduleType,
    WriteMode,
)


def _seed(api_engine, tenant_id):
    now = datetime.now(timezone.utc)
    with Session(api_engine) as s:
        sc = Connection(is_source=True, id=uuid.uuid4(), tenant_id=tenant_id, name="s", connector="postgres", config={})
        dc = Connection(
            is_destination=True, id=uuid.uuid4(), tenant_id=tenant_id, name="d", connector="postgres", config={}
        )
        s.add_all([sc, dc])
        s.flush()
        p = Pipeline(
            id=uuid.uuid4(),
            tenant_id=tenant_id,
            name="p",
            source_config_id=sc.id,
            destination_config_id=dc.id,
            stream="orders",
            read_strategy=ReadStrategy.FULL_LOAD,
            primary_key_columns=["id"],
            write_mode=WriteMode.MERGE,
            delete_strategy=DeleteStrategy.IGNORE,
            schedule_type=ScheduleType.MANUAL,
            status=PipelineStatus.ACTIVE,
        )
        s.add(p)
        s.flush()
        old = PipelineRun(
            id=uuid.uuid4(),
            tenant_id=tenant_id,
            pipeline_id=p.id,
            status=RunStatus.SUCCEEDED,
            queued_at=now - timedelta(minutes=10),
            records_extracted=10,
            records_written=10,
        )
        recent = PipelineRun(
            id=uuid.uuid4(),
            tenant_id=tenant_id,
            pipeline_id=p.id,
            status=RunStatus.FAILED,
            queued_at=now,
            attempt=2,
            error_message="boom",
        )
        s.add_all([old, recent])
        s.commit()
        return str(p.id), str(old.id), str(recent.id)


def test_runs_require_auth(client):
    assert client.get("/runs").status_code == 401


def test_list_runs_tenant_scoped_and_ordered(client, user, api_engine):
    pid, old_id, recent_id = _seed(api_engine, user.tenant_id)
    login(client, user)
    runs = client.get("/runs").json()["items"]
    assert [r["id"] for r in runs] == [recent_id, old_id]  # most recent first
    # Named, since runs:view doesn't imply pipelines:view, which listing pipelines needs (#138).
    assert [r["pipeline_name"] for r in runs] == ["p", "p"]
    assert runs[0]["status"] == "FAILED"
    assert runs[0]["error_message"] == "boom"
    assert runs[0]["attempt"] == 2


def test_list_runs_status_filter(client, user, api_engine):
    pid, old_id, recent_id = _seed(api_engine, user.tenant_id)
    login(client, user)
    failed = client.get("/runs?status=FAILED").json()["items"]
    assert [r["id"] for r in failed] == [recent_id]


def test_pipeline_runs(client, user, api_engine):
    pid, old_id, recent_id = _seed(api_engine, user.tenant_id)
    login(client, user)
    runs = client.get(f"/pipelines/{pid}/runs").json()["items"]
    assert {r["id"] for r in runs} == {old_id, recent_id}
    assert client.get(f"/pipelines/{uuid.uuid4()}/runs").status_code == 404


def test_schema_changes_require_auth(client):
    assert client.get(f"/pipelines/{uuid.uuid4()}/schema-changes").status_code == 401


def test_a_pipeline_s_schema_changes_are_listed_newest_first_with_and_without_their_run(client, user, api_engine):
    pid, old_id, recent_id = _seed(api_engine, user.tenant_id)
    now = datetime.now(timezone.utc)
    added = [{"column": "c", "change": "added", "to": "text"}]
    widened = [{"column": "n", "change": "widened", "from": "integer", "to": "bigint"}]
    with Session(api_engine) as s:
        for run_id, changes, age in ((None, widened, 90), (uuid.UUID(recent_id), added, 1)):
            s.add(
                SchemaChangeEvent(
                    tenant_id=user.tenant_id,
                    pipeline_id=uuid.UUID(pid),
                    run_id=run_id,
                    changed_at=now - timedelta(days=age),
                    changes=changes,
                )
            )
        s.commit()
    login(client, user)

    page = client.get(f"/pipelines/{pid}/schema-changes").json()

    assert page["total"] == 2
    assert [(e["run_id"], e["changes"]) for e in page["items"]] == [(recent_id, added), (None, widened)]
    second = client.get(f"/pipelines/{pid}/schema-changes?limit=1&offset=1").json()
    assert (second["total"], [e["changes"] for e in second["items"]]) == (2, [widened])
    assert client.get(f"/pipelines/{uuid.uuid4()}/schema-changes").status_code == 404


def _seed_pipeline_only(api_engine, tenant_id, status=PipelineStatus.ACTIVE):
    with Session(api_engine) as s:
        sc = Connection(
            is_source=True, id=uuid.uuid4(), tenant_id=tenant_id, name="s2", connector="postgres", config={}
        )
        dc = Connection(
            is_destination=True, id=uuid.uuid4(), tenant_id=tenant_id, name="d2", connector="postgres", config={}
        )
        s.add_all([sc, dc])
        s.flush()
        p = Pipeline(
            id=uuid.uuid4(),
            tenant_id=tenant_id,
            name="trigger-me",
            source_config_id=sc.id,
            destination_config_id=dc.id,
            stream="orders",
            read_strategy=ReadStrategy.FULL_LOAD,
            primary_key_columns=["id"],
            write_mode=WriteMode.MERGE,
            delete_strategy=DeleteStrategy.IGNORE,
            schedule_type=ScheduleType.FIXED_INTERVAL,
            schedule_config={"interval_seconds": 900},
            status=status,
        )
        s.add(p)
        s.commit()
        return str(p.id)


def test_trigger_run_requires_auth(client, user, api_engine):
    pid = _seed_pipeline_only(api_engine, user.tenant_id)
    assert client.post(f"/pipelines/{pid}/runs").status_code == 401


def test_trigger_run_queues_unscheduled_run(client, user, api_engine):
    pid = _seed_pipeline_only(api_engine, user.tenant_id)
    login(client, user)

    res = client.post(f"/pipelines/{pid}/runs")
    assert res.status_code == 201
    body = res.json()
    assert body["status"] == "QUEUED"
    assert body["pipeline_id"] == pid
    assert body["pipeline_name"] == "trigger-me"
    assert body["attempt"] == 1

    # scheduled_for must be NULL so the worker claims it immediately and it stays
    # out of the scheduler's partial unique dedup index.
    with Session(api_engine) as s:
        run = s.get(PipelineRun, uuid.UUID(body["id"]))
        assert run.scheduled_for is None
        assert run.queued_at is not None


def test_trigger_run_rejects_when_run_active(client, user, api_engine):
    pid = _seed_pipeline_only(api_engine, user.tenant_id)
    login(client, user)
    with Session(api_engine) as s:
        s.add(
            PipelineRun(
                id=uuid.uuid4(),
                tenant_id=user.tenant_id,
                pipeline_id=uuid.UUID(pid),
                status=RunStatus.RUNNING,
                queued_at=datetime.now(timezone.utc),
            )
        )
        s.commit()

    res = client.post(f"/pipelines/{pid}/runs")
    assert res.status_code == 409
    assert "already in progress" in res.json()["detail"]


def test_trigger_run_allowed_while_paused(client, user, api_engine):
    pid = _seed_pipeline_only(api_engine, user.tenant_id, status=PipelineStatus.PAUSED)
    login(client, user)
    assert client.post(f"/pipelines/{pid}/runs").status_code == 201


def test_trigger_run_unknown_pipeline_404(client, user):
    login(client, user)
    assert client.post(f"/pipelines/{uuid.uuid4()}/runs").status_code == 404


def test_runs_page_reports_total_and_window(client, user, api_engine):
    pid, old_id, recent_id = _seed(api_engine, user.tenant_id)
    login(client, user)

    first = client.get("/runs?limit=1").json()
    assert first["total"] == 2  # the whole filtered set, not the page
    assert [r["id"] for r in first["items"]] == [recent_id]

    second = client.get("/runs?limit=1&offset=1").json()
    assert second["total"] == 2
    assert [r["id"] for r in second["items"]] == [old_id]


def test_runs_total_reflects_the_status_filter(client, user, api_engine):
    _seed(api_engine, user.tenant_id)
    login(client, user)
    page = client.get("/runs?status=FAILED").json()
    assert page["total"] == 1
    assert len(page["items"]) == 1


def test_runs_offset_past_the_end_is_an_empty_page(client, user, api_engine):
    _seed(api_engine, user.tenant_id)
    login(client, user)
    page = client.get("/runs?offset=500").json()
    assert page["items"] == []
    assert page["total"] == 2


def test_pipeline_runs_paginate(client, user, api_engine):
    pid, old_id, recent_id = _seed(api_engine, user.tenant_id)
    login(client, user)
    page = client.get(f"/pipelines/{pid}/runs?limit=1&offset=1").json()
    assert page["total"] == 2
    assert [r["id"] for r in page["items"]] == [old_id]


def test_pipeline_runs_filter_by_status(client, user, api_engine):
    pid, old_id, recent_id = _seed(api_engine, user.tenant_id)
    login(client, user)
    page = client.get(f"/pipelines/{pid}/runs?status=FAILED").json()
    assert page["total"] == 1
    assert [r["id"] for r in page["items"]] == [recent_id]


def test_trigger_run_rejected_while_disabled(client, user, api_engine):
    pid = _seed_pipeline_only(api_engine, user.tenant_id, status=PipelineStatus.DISABLED)
    login(client, user)
    res = client.post(f"/pipelines/{pid}/runs")
    assert res.status_code == 409
    assert "disabled" in res.json()["detail"].lower()


def test_trigger_run_still_allowed_while_paused(client, user, api_engine):
    # Guards the distinction: pause stops the schedule, disable stops everything.
    pid = _seed_pipeline_only(api_engine, user.tenant_id, status=PipelineStatus.PAUSED)
    login(client, user)
    assert client.post(f"/pipelines/{pid}/runs").status_code == 201


def test_trigger_losing_the_race_is_a_409_not_a_500(client, user, api_engine, mocker):
    # The scheduler can insert its run between this request's "no active run" check and
    # its insert; the one-active-run index then rejects ours.
    from sqlalchemy.orm import Session

    login(client, user)
    pipeline_id = _seed_pipeline_only(api_engine, user.tenant_id)
    original = Session.scalar
    raced = {"done": False}

    def scalar_then_race(self, stmt, *a, **kw):
        result = original(self, stmt, *a, **kw)
        if not raced["done"] and "pipeline_runs" in str(stmt):
            raced["done"] = True
            with Session(api_engine) as other:
                other.add(
                    PipelineRun(
                        id=uuid.uuid4(),
                        tenant_id=user.tenant_id,
                        pipeline_id=uuid.UUID(pipeline_id),
                        status=RunStatus.QUEUED,
                        queued_at=datetime.now(timezone.utc),
                    )
                )
                other.commit()
        return result

    mocker.patch.object(Session, "scalar", scalar_then_race)
    r = client.post(f"/pipelines/{pipeline_id}/runs")
    assert r.status_code == 409, r.text


# --- cancellation (M-18) ---


def _active_run(api_engine, user, status="QUEUED", claimed=False):
    from ferryman.db.models.run_claim import RunClaim

    pid = _seed_pipeline_only(api_engine, user.tenant_id)
    with Session(api_engine) as s:
        run = PipelineRun(
            id=uuid.uuid4(),
            tenant_id=user.tenant_id,
            pipeline_id=uuid.UUID(pid),
            status=status,
            queued_at=datetime.now(timezone.utc),
            worker_id="w1" if claimed else None,
            claim_token=uuid.uuid4() if claimed else None,
        )
        s.add(run)
        s.flush()
        if claimed:
            s.add(RunClaim(run_id=run.id, worker_id="w1"))
        s.commit()
        return run.id


def test_cancel_requires_auth(client, user, api_engine):
    run_id = _active_run(api_engine, user)
    assert client.post(f"/runs/{run_id}/cancel").status_code == 401


def test_cancel_a_running_run_revokes_its_claim(client, user, api_engine):
    # CANCELED was never written: a stuck or unwanted run could only be waited out.
    from ferryman.db.models.run_claim import RunClaim

    run_id = _active_run(api_engine, user, status="RUNNING", claimed=True)
    login(client, user)
    r = client.post(f"/runs/{run_id}/cancel")
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["status"] == "CANCELED"
    assert body["completed_at"] is not None
    assert user.email in body["error_message"]
    with Session(api_engine) as s:
        run = s.get(PipelineRun, run_id)
        assert run.claim_token is None, "the worker's fenced writes must stop matching"
        assert s.get(RunClaim, run_id) is None


def test_cancel_records_the_finish_for_alerts_in_its_transaction(client, user, api_engine, mocker):
    # #135: every writer of a terminal status calls record_run_finished; cancel didn't.
    recorded = mocker.patch("ferryman.api.runs.record_run_finished")
    run_id = _active_run(api_engine, user, status="RUNNING", claimed=True)
    login(client, user)
    assert client.post(f"/runs/{run_id}/cancel").status_code == 200
    (call,) = recorded.call_args_list
    assert call.args[1] == run_id


def test_cancel_a_finished_run_is_409(client, user, api_engine):
    run_id = _active_run(api_engine, user, status="SUCCEEDED")
    login(client, user)
    assert client.post(f"/runs/{run_id}/cancel").status_code == 409


def test_cancel_another_tenants_run_is_404(client, user, api_engine):
    from ferryman.db.models.tenant import Tenant

    with Session(api_engine) as s:
        other = Tenant(id=uuid.uuid4(), name="other")
        s.add(other)
        s.commit()
        other_id = other.id
    run_id = _active_run(api_engine, SimpleNamespace(tenant_id=other_id))
    login(client, user)
    assert client.post(f"/runs/{run_id}/cancel").status_code == 404


# UX-08: a FAILED run said "retry 3" with nothing about whether another attempt was coming.
# The retry state is worked out here, beside the scheduler's rule, not guessed by the SPA.
def _retry_fixture(api_engine, tenant_id, runs, pipeline_status=PipelineStatus.ACTIVE, max_retries=2):
    now = datetime.now(timezone.utc)
    with Session(api_engine) as s:
        sc = Connection(is_source=True, id=uuid.uuid4(), tenant_id=tenant_id, name="s", connector="postgres", config={})
        dc = Connection(
            is_destination=True, id=uuid.uuid4(), tenant_id=tenant_id, name="d", connector="postgres", config={}
        )
        s.add_all([sc, dc])
        s.flush()
        p = Pipeline(
            id=uuid.uuid4(),
            tenant_id=tenant_id,
            name="p",
            source_config_id=sc.id,
            destination_config_id=dc.id,
            stream="orders",
            read_strategy=ReadStrategy.FULL_LOAD,
            primary_key_columns=["id"],
            write_mode=WriteMode.MERGE,
            delete_strategy=DeleteStrategy.IGNORE,
            schedule_type=ScheduleType.MANUAL,
            status=pipeline_status,
            max_retries=max_retries,
        )
        s.add(p)
        s.flush()
        ids = []
        for i, (status, attempt, scheduled_in) in enumerate(runs):
            r = PipelineRun(
                id=uuid.uuid4(),
                tenant_id=tenant_id,
                pipeline_id=p.id,
                status=status,
                attempt=attempt,
                queued_at=now - timedelta(minutes=10 - i),
                scheduled_for=None if scheduled_in is None else now + timedelta(seconds=scheduled_in),
            )
            s.add(r)
            ids.append(str(r.id))
        s.commit()
        return ids


def _by_id(client):
    return {r["id"]: r for r in client.get("/runs").json()["items"]}


def test_failed_run_reports_the_queued_retry(client, user, api_engine):
    failed, retry = _retry_fixture(
        api_engine, user.tenant_id, [(RunStatus.FAILED, 1, None), (RunStatus.QUEUED, 2, 120)]
    )
    login(client, user)
    runs = _by_id(client)
    assert runs[failed]["max_attempts"] == 3
    assert runs[failed]["retry"] == "retried"
    assert runs[failed]["next_attempt_at"] == runs[retry]["scheduled_for"]
    assert runs[retry]["scheduled_for"] is not None
    assert runs[retry]["retry"] is None


def test_failed_run_whose_retry_already_ran_has_no_next_time(client, user, api_engine):
    failed, _ = _retry_fixture(
        api_engine, user.tenant_id, [(RunStatus.FAILED, 1, None), (RunStatus.SUCCEEDED, 2, None)]
    )
    login(client, user)
    run = _by_id(client)[failed]
    assert run["retry"] == "retried"
    assert run["next_attempt_at"] is None


def test_latest_failed_run_of_an_active_pipeline_is_pending(client, user, api_engine):
    (failed,) = _retry_fixture(api_engine, user.tenant_id, [(RunStatus.FAILED, 1, None)])
    login(client, user)
    assert _by_id(client)[failed]["retry"] == "pending"


def test_failed_run_past_max_retries_is_exhausted(client, user, api_engine):
    (failed,) = _retry_fixture(api_engine, user.tenant_id, [(RunStatus.FAILED, 3, None)])
    login(client, user)
    assert _by_id(client)[failed]["retry"] == "exhausted"


def test_failed_run_of_a_paused_pipeline_is_not_retried(client, user, api_engine):
    (failed,) = _retry_fixture(
        api_engine, user.tenant_id, [(RunStatus.FAILED, 1, None)], pipeline_status=PipelineStatus.PAUSED
    )
    login(client, user)
    assert _by_id(client)[failed]["retry"] == "inactive"


def test_failed_run_followed_by_an_unrelated_run_is_superseded(client, user, api_engine):
    failed, _ = _retry_fixture(
        api_engine, user.tenant_id, [(RunStatus.FAILED, 1, None), (RunStatus.SUCCEEDED, 1, None)]
    )
    login(client, user)
    assert _by_id(client)[failed]["retry"] == "superseded"


def test_retry_matches_the_attempt_that_followed_this_run(client, user, api_engine):
    # Two failure sequences: the first run's retry is the attempt-2 run right after it, not
    # the later sequence's attempt-2 run.
    first, first_retry, second, second_retry = _retry_fixture(
        api_engine,
        user.tenant_id,
        [
            (RunStatus.FAILED, 1, None),
            (RunStatus.FAILED, 2, None),
            (RunStatus.FAILED, 1, None),
            (RunStatus.QUEUED, 2, 300),
        ],
        max_retries=1,
    )
    login(client, user)
    runs = _by_id(client)
    assert runs[first]["retry"] == "retried"
    assert runs[first]["next_attempt_at"] is None
    assert runs[first_retry]["retry"] == "exhausted"
    assert runs[second]["next_attempt_at"] == runs[second_retry]["scheduled_for"]


def test_a_queued_retry_is_still_retried_after_the_retries_are_lowered(client, user, api_engine):
    # Lowering max_retries leaves a retry already queued in place: the run it follows was said
    # to be out of retries, with no time for the retry that was coming.
    failed, retry = _retry_fixture(
        api_engine, user.tenant_id, [(RunStatus.FAILED, 1, None), (RunStatus.QUEUED, 2, 120)], max_retries=0
    )
    login(client, user)
    runs = _by_id(client)
    assert runs[failed]["retry"] == "retried"
    assert runs[failed]["next_attempt_at"] == runs[retry]["scheduled_for"]


def test_a_run_past_lowered_retries_has_no_attempt_total(client, user, api_engine):
    # Lowering max_retries from 3 to 0 left an earlier fourth attempt "of 1".
    first, fourth = _retry_fixture(
        api_engine, user.tenant_id, [(RunStatus.FAILED, 1, None), (RunStatus.FAILED, 4, None)], max_retries=0
    )
    login(client, user)
    runs = _by_id(client)
    assert runs[first]["max_attempts"] == 1
    assert runs[fourth]["max_attempts"] is None
    assert runs[fourth]["retry"] == "exhausted"


def _statements_for_runs_page(client, api_engine, limit):
    from sqlalchemy import event

    count = {"n": 0}

    def before(*_):
        count["n"] += 1

    event.listen(api_engine, "before_cursor_execute", before)
    try:
        page = client.get(f"/runs?limit={limit}")
    finally:
        event.remove(api_engine, "before_cursor_execute", before)
    assert len(page.json()["items"]) == limit
    return count["n"]


def test_runs_page_queries_do_not_grow_with_its_failed_runs(client, user, api_engine):
    # #135: each failed run with retries left asked for the run after it on its own.
    _retry_fixture(
        api_engine,
        user.tenant_id,
        [(RunStatus.FAILED, 1, None), (RunStatus.FAILED, 2, None)] * 40,
        max_retries=5,
    )
    login(client, user)
    assert _statements_for_runs_page(client, api_engine, 80) == _statements_for_runs_page(client, api_engine, 2)


def _add_runs(api_engine, tenant_id, pipeline_id, *runs, now=None):
    now = now or datetime.now(timezone.utc)
    with Session(api_engine) as s:
        for minutes_ago, status, extracted, changes in runs:
            inserted, updated, deleted = changes or (None, None, None)
            s.add(
                PipelineRun(
                    id=uuid.uuid4(),
                    tenant_id=tenant_id,
                    pipeline_id=uuid.UUID(pipeline_id),
                    status=status,
                    queued_at=now - timedelta(minutes=minutes_ago),
                    records_extracted=extracted,
                    records_inserted=inserted,
                    records_updated=updated,
                    records_deleted=deleted,
                )
            )
            s.flush()
        s.commit()
    return now


def test_pipeline_stats_require_auth(client, user, api_engine):
    pid = _seed_pipeline_only(api_engine, user.tenant_id)
    assert client.get(f"/pipelines/{pid}/stats").status_code == 401


def test_pipeline_stats_total_successful_runs_only(client, user, api_engine):
    pid = _seed_pipeline_only(api_engine, user.tenant_id)
    now = _add_runs(
        api_engine,
        user.tenant_id,
        pid,
        (30, RunStatus.SUCCEEDED, 100, None),  # before the change counts were recorded
        (20, RunStatus.SUCCEEDED, 50, (10, 40, 2)),
        (10, RunStatus.FAILED, 999, None),  # partial extract, read again by its retry
        (5, RunStatus.SUCCEEDED, 7, (1, 6, 0)),
    )
    login(client, user)
    body = client.get(f"/pipelines/{pid}/stats").json()
    assert {k: v for k, v in body.items() if k not in ("changes_counted_since", "counted_since")} == {
        "succeeded_runs": 3,
        "records_read": 157,
        "records_inserted": 11,
        "records_updated": 46,
        "records_deleted": 2,
    }

    def at(key):
        t = datetime.fromisoformat(body[key])
        return t if t.tzinfo else t.replace(tzinfo=timezone.utc)

    assert abs(at("changes_counted_since") - (now - timedelta(minutes=20))) < timedelta(seconds=1)
    # The oldest successful run counted, which run retention moves forward.
    assert abs(at("counted_since") - (now - timedelta(minutes=30))) < timedelta(seconds=1)


def test_pipeline_stats_of_a_pipeline_without_runs_are_zero(client, user, api_engine):
    pid = _seed_pipeline_only(api_engine, user.tenant_id)
    login(client, user)
    assert client.get(f"/pipelines/{pid}/stats").json() == {
        "succeeded_runs": 0,
        "records_read": 0,
        "records_inserted": 0,
        "records_updated": 0,
        "records_deleted": 0,
        "counted_since": None,
        "changes_counted_since": None,
    }


def test_pipeline_stats_of_another_tenants_pipeline_is_404(client, user, api_engine):
    with Session(api_engine) as s:
        other = Tenant(id=uuid.uuid4(), name="other")
        s.add(other)
        s.commit()
        other_id = other.id
    pid = _seed_pipeline_only(api_engine, other_id)
    login(client, user)
    assert client.get(f"/pipelines/{pid}/stats").status_code == 404


def test_runs_carry_the_change_counts(client, user, api_engine):
    pid = _seed_pipeline_only(api_engine, user.tenant_id)
    _add_runs(api_engine, user.tenant_id, pid, (1, RunStatus.SUCCEEDED, 5, (3, 2, 1)))
    login(client, user)
    run = client.get(f"/pipelines/{pid}/runs").json()["items"][0]
    assert (run["records_inserted"], run["records_updated"], run["records_deleted"]) == (3, 2, 1)


def test_run_stats_require_auth(client):
    assert client.get("/runs/stats").status_code == 401


def test_run_stats_total_the_tenants_successful_runs_across_its_pipelines(client, user, api_engine):
    first = _seed_pipeline_only(api_engine, user.tenant_id)
    with Session(api_engine) as s:
        other = Tenant(id=uuid.uuid4(), name="other")
        s.add(other)
        s.commit()
        other_id = other.id
    theirs = _seed_pipeline_only(api_engine, other_id)
    # _seed adds a successful run from before the change counts (10 read) and a failed one.
    second, _, _ = _seed(api_engine, user.tenant_id)
    _add_runs(api_engine, user.tenant_id, first, (20, RunStatus.SUCCEEDED, 50, (10, 40, 2)))
    _add_runs(api_engine, user.tenant_id, first, (10, RunStatus.FAILED, 999, None))
    _add_runs(api_engine, user.tenant_id, second, (5, RunStatus.SUCCEEDED, 7, (1, 6, 0)))
    _add_runs(api_engine, other_id, theirs, (5, RunStatus.SUCCEEDED, 1000, (1000, 0, 0)))
    login(client, user)
    body = client.get("/runs/stats").json()
    assert {k: v for k, v in body.items() if k not in ("changes_counted_since", "counted_since")} == {
        "succeeded_runs": 3,
        "records_read": 67,
        "records_inserted": 11,
        "records_updated": 46,
        "records_deleted": 2,
    }
    assert body["changes_counted_since"] is not None


def _seed_checkpoint(api_engine, tenant_id, connector, checkpoint):
    with Session(api_engine) as s:
        sc = Connection(is_source=True, id=uuid.uuid4(), tenant_id=tenant_id, name="cs", connector=connector, config={})
        dc = Connection(
            is_destination=True, id=uuid.uuid4(), tenant_id=tenant_id, name="cd", connector="postgres", config={}
        )
        s.add_all([sc, dc])
        s.flush()
        p = Pipeline(
            id=uuid.uuid4(),
            tenant_id=tenant_id,
            name="checkpointed",
            source_config_id=sc.id,
            destination_config_id=dc.id,
            stream="sales",
            read_strategy=ReadStrategy.INCREMENTAL,
            read_config={"cursor_column": "_file_modified_at"},
            primary_key_columns=["_file", "_file_row"],
            write_mode=WriteMode.MERGE,
            delete_strategy=DeleteStrategy.IGNORE,
            schedule_type=ScheduleType.MANUAL,
            status=PipelineStatus.ACTIVE,
        )
        s.add(p)
        s.flush()
        s.add(
            PipelineRun(
                id=uuid.uuid4(),
                tenant_id=tenant_id,
                pipeline_id=p.id,
                status=RunStatus.SUCCEEDED,
                queued_at=datetime.now(timezone.utc),
                checkpoint_data=checkpoint,
            )
        )
        s.commit()
        return str(p.id)


_WATERMARK = {"cursor_column": "_file_modified_at", "cursor_value": "2026-11-07T12:00:00+00:00"}
_SEEN = [[f"sales/{i}.csv", f"0x{i}", "2026-11-07T12:00:00+00:00"] for i in range(3)]


def test_a_folder_s_files_read_show_as_how_many(client, user, api_engine):
    # A busy folder's list runs to thousands of files a run, sent on every poll of a run list (#207).
    discovery = {"newest": "2026-11-07T12:00:00+00:00", "seen": _SEEN, "from": "2026-11-07T11:00:00+00:00"}
    pid = _seed_checkpoint(api_engine, user.tenant_id, "azureblob", {**_WATERMARK, "discovery": discovery})
    login(client, user)
    for url in ("/runs", f"/pipelines/{pid}/runs"):
        [run] = [r for r in client.get(url).json()["items"] if r["pipeline_id"] == pid]
        assert run["checkpoint_data"] == {
            **_WATERMARK,
            "discovery": {"newest": "2026-11-07T12:00:00+00:00", "from": "2026-11-07T11:00:00+00:00", "seen_files": 3},
        }


def test_a_source_without_a_summary_shows_its_discovery_whole(client, user, api_engine):
    pid = _seed_checkpoint(api_engine, user.tenant_id, "postgres", {**_WATERMARK, "discovery": {"from": "x"}})
    login(client, user)
    [run] = client.get(f"/pipelines/{pid}/runs").json()["items"]
    assert run["checkpoint_data"]["discovery"] == {"from": "x"}


def test_a_connector_no_longer_installed_shows_no_discovery(client, user, api_engine):
    pid = _seed_checkpoint(api_engine, user.tenant_id, "gone", {**_WATERMARK, "discovery": {"seen": _SEEN}})
    login(client, user)
    [run] = client.get(f"/pipelines/{pid}/runs").json()["items"]
    assert run["checkpoint_data"] == _WATERMARK


def test_a_checkpoint_without_discovery_shows_as_it_is(client, user, api_engine):
    pid = _seed_checkpoint(api_engine, user.tenant_id, "azureblob", _WATERMARK)
    login(client, user)
    [run] = client.get(f"/pipelines/{pid}/runs").json()["items"]
    assert run["checkpoint_data"] == _WATERMARK


def test_a_run_is_read_by_its_id_as_a_list_shows_it(client, user, api_engine):
    # #272: Run now returns an id and cancel takes one, but the only reads were the paged lists.
    pid, old_id, recent_id = _seed(api_engine, user.tenant_id)
    assert client.get(f"/runs/{recent_id}").status_code == 401
    login(client, user)

    one = client.get(f"/runs/{recent_id}")

    assert one.status_code == 200
    assert one.json() == next(r for r in client.get("/runs").json()["items"] if r["id"] == recent_id)
    assert (one.json()["retry"], one.json()["pipeline_name"]) == ("pending", "p")
    queued = client.post(f"/pipelines/{pid}/runs").json()["id"]
    assert client.get(f"/runs/{queued}").json()["status"] == "QUEUED"
    assert client.get(f"/runs/{uuid.uuid4()}").status_code == 404
    assert client.get("/runs/stats").status_code == 200


def test_another_tenants_run_is_not_found_by_its_id(client, user, api_engine):
    with Session(api_engine) as s:
        other = Tenant(id=uuid.uuid4(), name="other")
        s.add(other)
        s.commit()
        other_id = other.id
    _, _, theirs = _seed(api_engine, other_id)
    login(client, user)
    assert client.get(f"/runs/{theirs}").status_code == 404


def test_runs_are_filtered_by_when_they_were_queued_and_by_several_statuses(client, user, api_engine):
    # #272: no filter by time, and status took one value.
    pid, old_id, recent_id = _seed(api_engine, user.tenant_id)
    login(client, user)
    with Session(api_engine) as s:
        recent_at = s.get(PipelineRun, uuid.UUID(recent_id)).queued_at.replace(tzinfo=timezone.utc)
    cut = (recent_at - timedelta(minutes=5)).strftime("%Y-%m-%dT%H:%M:%SZ")

    def ids(path, **params):
        r = client.get(path, params=params)
        assert r.status_code == 200, r.text
        return [run["id"] for run in r.json()["items"]], r.json()["total"]

    for path in ("/runs", f"/pipelines/{pid}/runs"):
        assert ids(path, queued_after=cut) == ([recent_id], 1)
        assert ids(path, queued_before=cut) == ([old_id], 1)
        # From, up to and not including: the run queued at the boundary is in the window it starts.
        exact = recent_at.isoformat()
        assert ids(path, queued_after=exact) == ([recent_id], 1)
        assert ids(path, queued_before=exact) == ([old_id], 1)
        # Without an offset it is UTC, and another offset is the same moment.
        assert ids(path, queued_after=cut[:-1]) == ([recent_id], 1)
        elsewhere = (recent_at - timedelta(minutes=5) + timedelta(hours=2)).strftime("%Y-%m-%dT%H:%M:%S+02:00")
        assert ids(path, queued_after=elsewhere) == ([recent_id], 1)
        assert ids(path, status=["FAILED", "SUCCEEDED"]) == ([recent_id, old_id], 2)
        assert ids(path, status=["SUCCEEDED"], queued_after=cut) == ([], 0)
        bad = client.get(path, params={"status": ["FAILED", "NOPE", "WHAT"]})
        assert (bad.status_code, bad.json()["detail"]) == (400, "Invalid status: NOPE, WHAT")
        assert client.get(path, params={"queued_after": "yesterday"}).status_code == 422


def test_runs_are_filtered_by_the_rows_they_read_and_the_time_they_worked(client, user, api_engine):
    # The pipeline page's trend is of rated runs: on a pipeline whose runs mostly read nothing,
    # the latest successful runs held too few of them, and it showed no trend.
    pid, old_id, _ = _seed(api_engine, user.tenant_id)
    login(client, user)
    # A time of day whose Julian days, subtracted, come to 4.99997 s for a run of 5 s exactly.
    now = datetime.now(timezone.utc).replace(hour=12, minute=34, second=56, microsecond=123456)

    def run(minutes_ago, rows, worked, status=RunStatus.SUCCEEDED):
        started = now - timedelta(minutes=minutes_ago)
        with Session(api_engine) as s:
            added = PipelineRun(
                id=uuid.uuid4(),
                tenant_id=user.tenant_id,
                pipeline_id=uuid.UUID(pid),
                status=status,
                queued_at=started,
                started_at=started,
                completed_at=None if worked is None else started + timedelta(seconds=worked),
                records_extracted=rows,
            )
            s.add(added)
            s.commit()
            return str(added.id)

    exact = run(0, 500, 5)
    long_and_empty = run(9, 0, 60)
    short = run(8, 500, 4.5)
    rated = run(7, 500, 5.5)
    never_ended = run(6, 500, None, status=RunStatus.FAILED)
    newest = run(5, 1, 3600)

    def ids(path, **params):
        r = client.get(path, params=params)
        assert r.status_code == 200, r.text
        return [item["id"] for item in r.json()["items"]], r.json()["total"]

    for path in ("/runs", f"/pipelines/{pid}/runs"):
        assert ids(path, min_rows=1, min_seconds=5) == ([exact, newest, rated], 3)
        assert ids(path, min_rows=2, min_seconds=5) == ([exact, rated], 2)
        # A run with no start or no end worked no time anyone can count: the seeded two, and the
        # one that never ended.
        assert ids(path, min_seconds=0) == ([exact, newest, rated, short, long_and_empty], 5)
        assert ids(path, min_seconds=5) == ([exact, newest, rated, long_and_empty], 4)
        assert set(ids(path, min_rows=1)[0]) == {exact, newest, never_ended, rated, short, old_id}
        assert ids(path, min_rows=1, min_seconds=5, status=["FAILED"]) == ([], 0)
        for bad in ({"min_rows": -1}, {"min_seconds": -1}, {"min_rows": 2**31}, {"min_seconds": "soon"}):
            assert client.get(path, params=bad).status_code == 422


def _limited(api_engine, tenant_id, *, source_limit=None, destination_limit=None):
    # One source and one destination, each with its limit, and a way to add a pipeline's run on them.
    with Session(api_engine) as s:
        sc = Connection(
            is_source=True,
            id=uuid.uuid4(),
            tenant_id=tenant_id,
            name="Orders DB",
            connector="postgres",
            config={},
            max_concurrent_runs=source_limit,
        )
        dc = Connection(
            is_destination=True,
            id=uuid.uuid4(),
            tenant_id=tenant_id,
            name="Warehouse",
            connector="postgres",
            config={},
            max_concurrent_runs=destination_limit,
        )
        s.add_all([sc, dc])
        s.commit()
        source_id, destination_id = sc.id, dc.id

    def run(status=RunStatus.QUEUED, scheduled_in=None, with_run=True):
        with Session(api_engine) as s:
            p = Pipeline(
                id=uuid.uuid4(),
                tenant_id=tenant_id,
                name=f"p-{uuid.uuid4().hex[:8]}",
                source_config_id=source_id,
                destination_config_id=destination_id,
                stream="orders",
                read_strategy=ReadStrategy.FULL_LOAD,
                primary_key_columns=["id"],
                write_mode=WriteMode.MERGE,
                delete_strategy=DeleteStrategy.IGNORE,
                schedule_type=ScheduleType.MANUAL,
                status=PipelineStatus.ACTIVE,
            )
            s.add(p)
            s.flush()
            if not with_run:
                s.commit()
                return str(p.id)
            now = datetime.now(timezone.utc)
            r = PipelineRun(
                id=uuid.uuid4(),
                tenant_id=tenant_id,
                pipeline_id=p.id,
                status=status,
                queued_at=now,
                scheduled_for=None if scheduled_in is None else now + timedelta(seconds=scheduled_in),
            )
            s.add(r)
            s.commit()
            return str(r.id)

    return str(source_id), str(destination_id), run


def test_a_queued_run_on_a_full_connection_says_what_it_waits_on(client, user, api_engine):
    source_id, _, run = _limited(api_engine, user.tenant_id, source_limit=1)
    run(RunStatus.RUNNING)
    waiting = run()
    login(client, user)

    want = {"connection_id": source_id, "connection_name": "Orders DB", "limit": 1, "reason": "limit"}
    assert _by_id(client)[waiting]["waiting_on"] == want
    assert client.get(f"/runs/{waiting}").json()["waiting_on"] == want


def test_a_run_waiting_on_its_destination_names_it(client, user, api_engine):
    _, destination_id, run = _limited(api_engine, user.tenant_id, destination_limit=2)
    run(RunStatus.MERGING)
    run(RunStatus.CLAIMED)
    waiting = run()
    login(client, user)

    want = {"connection_id": destination_id, "connection_name": "Warehouse", "limit": 2, "reason": "limit"}
    assert client.get(f"/runs/{waiting}").json()["waiting_on"] == want


def test_the_source_is_named_when_both_connections_are_full(client, user, api_engine):
    source_id, _, run = _limited(api_engine, user.tenant_id, source_limit=1, destination_limit=1)
    run(RunStatus.RUNNING)
    waiting = run()
    login(client, user)

    assert client.get(f"/runs/{waiting}").json()["waiting_on"]["connection_id"] == source_id


def test_a_run_under_the_limit_waits_on_nothing(client, user, api_engine):
    _, _, run = _limited(api_engine, user.tenant_id, source_limit=2)
    run(RunStatus.RUNNING)
    queued = run()
    login(client, user)

    assert client.get(f"/runs/{queued}").json()["waiting_on"] is None


def test_a_run_on_connections_with_no_limit_waits_on_nothing(client, user, api_engine):
    _, _, run = _limited(api_engine, user.tenant_id)
    run(RunStatus.RUNNING)
    queued = run()
    login(client, user)

    assert client.get(f"/runs/{queued}").json()["waiting_on"] is None


def test_a_retry_in_its_backoff_waits_on_nothing(client, user, api_engine):
    # It is not due: the limit is not what holds it.
    _, _, run = _limited(api_engine, user.tenant_id, source_limit=1)
    run(RunStatus.RUNNING)
    backing_off = run(scheduled_in=3600)
    due = run(scheduled_in=-60)
    login(client, user)

    assert client.get(f"/runs/{backing_off}").json()["waiting_on"] is None
    assert client.get(f"/runs/{due}").json()["waiting_on"]["limit"] == 1


def test_only_a_queued_run_waits(client, user, api_engine):
    _, _, run = _limited(api_engine, user.tenant_id, source_limit=1)
    running = run(RunStatus.RUNNING)
    run()
    login(client, user)

    assert client.get(f"/runs/{running}").json()["waiting_on"] is None


def test_without_pipelines_view_the_connection_is_not_named(client, new_client, user, api_engine):
    # runs:view doesn't imply seeing pipelines or their places (#138): the limit alone says why.
    _, _, run = _limited(api_engine, user.tenant_id, source_limit=1)
    run(RunStatus.RUNNING)
    waiting = run()
    login(client, user)
    token = client.post("/api-keys", json={"name": "runs only", "permissions": ["runs:view"]}).json()["token"]
    key = {"Authorization": f"Bearer {token}"}
    bare = new_client(csrf=False)

    want = {"connection_id": None, "connection_name": None, "limit": 1, "reason": "limit"}
    assert bare.get(f"/runs/{waiting}", headers=key).json()["waiting_on"] == want
    listed = {r["id"]: r for r in bare.get("/runs", headers=key).json()["items"]}
    assert listed[waiting]["waiting_on"] == want


def test_run_now_on_a_full_connection_answers_with_what_it_waits_on(client, user, api_engine):
    source_id, _, run = _limited(api_engine, user.tenant_id, source_limit=1)
    run(RunStatus.RUNNING)
    pipeline_id = run(with_run=False)
    login(client, user)

    r = client.post(f"/pipelines/{pipeline_id}/runs")

    assert r.status_code == 201, r.text
    assert r.json()["waiting_on"] == {
        "connection_id": source_id,
        "connection_name": "Orders DB",
        "limit": 1,
        "reason": "limit",
    }


def test_a_canceled_run_waits_on_nothing(client, user, api_engine):
    _, _, run = _limited(api_engine, user.tenant_id, source_limit=1)
    run(RunStatus.RUNNING)
    waiting = run()
    login(client, user)

    r = client.post(f"/runs/{waiting}/cancel")

    assert r.status_code == 200, r.text
    assert r.json()["waiting_on"] is None


def test_a_page_with_no_queued_run_asks_nothing_more_for_a_limit(client, user, api_engine):
    _seed(api_engine, user.tenant_id)
    login(client, user)
    before = _statements_for_runs_page(client, api_engine, 2)

    _, _, run = _limited(api_engine, user.tenant_id, source_limit=1)
    finished = run(RunStatus.SUCCEEDED)
    with Session(api_engine) as s:
        s.get(PipelineRun, uuid.UUID(finished)).queued_at = datetime.now(timezone.utc) - timedelta(days=1)
        s.commit()

    assert _statements_for_runs_page(client, api_engine, 2) == before


def test_a_page_of_waiting_runs_asks_the_same_however_many_wait(client, user, api_engine):
    _, _, run = _limited(api_engine, user.tenant_id, source_limit=1)
    run(RunStatus.RUNNING)
    for _ in range(40):
        run()
    login(client, user)

    assert _statements_for_runs_page(client, api_engine, 40) == _statements_for_runs_page(client, api_engine, 2)


def _releasing_until(api_engine, run_id):
    with Session(api_engine) as s:
        until = s.get(PipelineRun, run_id).releasing_until
    return until if until is None or until.tzinfo else until.replace(tzinfo=timezone.utc)


def test_canceling_a_run_a_worker_holds_keeps_its_place_for_the_stale_threshold(client, user, api_engine):
    # Its worker is only asked to stop; until it has let go, or been silent that long, the run
    # still counts against its connections' limits (#478).
    run_id = _active_run(api_engine, user, status="RUNNING", claimed=True)
    login(client, user)
    before = datetime.now(timezone.utc)

    assert client.post(f"/runs/{run_id}/cancel").status_code == 200

    until = _releasing_until(api_engine, run_id)
    assert before + timedelta(seconds=600) <= until <= datetime.now(timezone.utc) + timedelta(seconds=600)


def test_the_hold_follows_the_stale_claim_threshold_as_set(client, user, api_engine, monkeypatch):
    monkeypatch.setenv("FERRYMAN_STALE_CLAIM_THRESHOLD_SECONDS", "120")
    run_id = _active_run(api_engine, user, status="MERGING", claimed=True)
    login(client, user)
    before = datetime.now(timezone.utc)

    assert client.post(f"/runs/{run_id}/cancel").status_code == 200

    until = _releasing_until(api_engine, run_id)
    assert before + timedelta(seconds=120) <= until <= datetime.now(timezone.utc) + timedelta(seconds=120)


def test_canceling_a_queued_run_holds_no_place(client, user, api_engine):
    run_id = _active_run(api_engine, user)
    login(client, user)

    assert client.post(f"/runs/{run_id}/cancel").status_code == 200

    assert _releasing_until(api_engine, run_id) is None


def test_a_canceled_run_holds_the_next_one_back_until_it_has_let_go(client, user, api_engine):
    source_id, _, run = _limited(api_engine, user.tenant_id, source_limit=1)
    running = run(RunStatus.RUNNING)
    waiting = run()
    login(client, user)

    assert client.post(f"/runs/{running}/cancel").status_code == 200
    assert client.get(f"/runs/{waiting}").json()["waiting_on"]["connection_id"] == source_id

    with Session(api_engine) as s:
        s.get(PipelineRun, uuid.UUID(running)).releasing_until = None
        s.commit()
    assert client.get(f"/runs/{waiting}").json()["waiting_on"] is None


def test_a_cancel_records_whose_hold_it_is(client, user, api_engine):
    # The claim it ended: only that execution's teardown may give the place up.
    run_id = _active_run(api_engine, user, status="RUNNING", claimed=True)
    with Session(api_engine) as s:
        token = s.get(PipelineRun, run_id).claim_token
    login(client, user)

    assert client.post(f"/runs/{run_id}/cancel").status_code == 200

    with Session(api_engine) as s:
        run = s.get(PipelineRun, run_id)
        assert (run.releasing_token, run.claim_token) == (token, None)


def test_canceling_a_queued_run_records_no_hold_of_anyones(client, user, api_engine):
    run_id = _active_run(api_engine, user)
    login(client, user)

    assert client.post(f"/runs/{run_id}/cancel").status_code == 200

    with Session(api_engine) as s:
        assert s.get(PipelineRun, run_id).releasing_token is None


def test_run_counts_require_auth(client):
    assert client.get("/runs/counts").status_code == 401


def _at(minute):
    return datetime(2026, 12, 10, 12, minute, 30, tzinfo=timezone.utc)


def test_run_counts_are_each_bar_s_runs_by_how_they_stand_now(client, user, api_engine, mocker):
    # 12:52:30 by the database: the bars of four hours are quarters of an hour, the last 12:45.
    mocker.patch("ferryman.api.runs.database_now", return_value=_at(52))
    pid = _seed_pipeline_only(api_engine, user.tenant_id)
    _add_runs(
        api_engine,
        user.tenant_id,
        pid,
        (5, RunStatus.SUCCEEDED, 1, None),
        (6, RunStatus.RUNNING, 1, None),
        (20, RunStatus.FAILED, 1, None),
        (21, RunStatus.CONFIG_ERROR, 1, None),
        (22, RunStatus.CANCELED, 1, None),
        # 12:44:59.999999, the last instant of the 12:30 bar: its fraction never rounds it into 12:45.
        (450.000001 / 60, RunStatus.FAILED, 1, None),
        (300, RunStatus.SUCCEEDED, 1, None),
        now=_at(52),
    )
    login(client, user)
    body = client.get("/runs/counts").json()
    assert (body["window"], body["bucket_seconds"], len(body["buckets"])) == ("4h", 900, 16)
    assert body["since"] == body["buckets"][0]["at"]
    assert datetime.fromisoformat(body["since"]) == datetime(2026, 12, 10, 9, 0, tzinfo=timezone.utc)
    totals = {k: body[k] for k in ("succeeded", "failed", "canceled", "active")}
    assert totals == {"succeeded": 1, "failed": 3, "canceled": 1, "active": 1}
    assert body["buckets"][15] == {**body["buckets"][15], "succeeded": 1, "failed": 0, "canceled": 0, "active": 1}
    assert body["buckets"][14] == {**body["buckets"][14], "succeeded": 0, "failed": 3, "canceled": 1, "active": 0}
    assert all(sum(b[k] for k in totals) == 0 for b in body["buckets"][:14])
    # The run of five hours ago is in no bar. SQLite gives the newest run's time back with no zone.
    assert datetime.fromisoformat(body["latest_run_at"]).replace(tzinfo=timezone.utc) == _at(47)
    # What a list asked from `since` holds is what was counted.
    assert client.get("/runs", params={"queued_after": body["since"]}).json()["total"] == 6


def test_run_counts_take_the_three_windows_and_no_other(client, user, api_engine):
    login(client, user)
    for window, bars, seconds in (("1h", 12, 300), ("4h", 16, 900), ("24h", 24, 3600)):
        body = client.get("/runs/counts", params={"window": window}).json()
        assert (len(body["buckets"]), body["bucket_seconds"]) == (bars, seconds)
        assert body["latest_run_at"] is None
    assert client.get("/runs/counts", params={"window": "7d"}).status_code == 422


def test_run_counts_leave_out_another_organization_s_runs(client, user, api_engine):
    with Session(api_engine) as s:
        other = Tenant(id=uuid.uuid4(), name="other")
        s.add(other)
        s.commit()
        other_id = other.id
    _add_runs(api_engine, other_id, _seed_pipeline_only(api_engine, other_id), (1, RunStatus.SUCCEEDED, 1, None))
    login(client, user)
    body = client.get("/runs/counts").json()
    assert (body["succeeded"], body["latest_run_at"]) == (0, None)
