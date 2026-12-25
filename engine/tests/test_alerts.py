import io
import urllib.error
import uuid
from datetime import datetime, timedelta, timezone
from unittest.mock import MagicMock

import pytest
import sqlalchemy as sa
from cryptography.fernet import Fernet

from ferryman import alerts
from ferryman.alerts import (
    RECOVERED,
    RUN_FAILED,
    SLA_MET,
    SLA_MISSED,
    channel_url_resolver,
    check_sla,
    deliver_due,
    headline,
    on_run_finished,
    record_run_finished,
    render,
)
from ferryman.connectors import endpoints
from ferryman.connectors.endpoints import Endpoint
from ferryman.db.models.alert import AlertChannel, AlertDelivery
from ferryman.db.models.connection import Connection
from ferryman.db.models.pipeline import Pipeline
from ferryman.db.models.pipeline_run import PipelineRun
from ferryman.db.models.run_claim import RunClaim
from ferryman.db.models.secret import Secret
from ferryman.enums import (
    DeleteStrategy,
    PipelineStatus,
    ReadStrategy,
    RunStatus,
    ScheduleType,
    WriteMode,
)
from ferryman.errors import SendError
from ferryman.secrets import build_fernet
from ferryman.utc import aware
from ferryman.worker.cleanup import reclaim_run
from tests.worker.conftest import fake_registry

KEY = Fernet.generate_key().decode()
NOW = datetime.now(timezone.utc)
TRACEBACK = (
    "Traceback (most recent call last):\n"
    '  File "x.py", line 1, in <module>\n'
    "    boom()\n"
    'psycopg2.errors.UndefinedTable: relation "orders" does not exist\n'
)


def _pipeline(
    session,
    tenant,
    *,
    status=PipelineStatus.ACTIVE,
    max_retries=2,
    name="orders",
    schedule_type=ScheduleType.MANUAL,
    schedule_config=None,
    created_at=None,
    sla_since=None,
):
    sc = Connection(is_source=True, id=uuid.uuid4(), tenant_id=tenant.id, name=f"s-{name}", connector="f", config={})
    dc = Connection(
        is_destination=True, id=uuid.uuid4(), tenant_id=tenant.id, name=f"d-{name}", connector="f", config={}
    )
    session.add_all([sc, dc])
    session.flush()
    p = Pipeline(
        id=uuid.uuid4(),
        tenant_id=tenant.id,
        name=name,
        source_config_id=sc.id,
        destination_config_id=dc.id,
        stream="t",
        read_strategy=ReadStrategy.FULL_LOAD,
        primary_key_columns=["id"],
        write_mode=WriteMode.MERGE,
        delete_strategy=DeleteStrategy.IGNORE,
        schedule_type=schedule_type,
        schedule_config=schedule_config,
        status=status,
        max_retries=max_retries,
        sla_since=sla_since,
        **({"created_at": created_at} if created_at else {}),
    )
    session.add(p)
    session.flush()
    return p


def _channel(session, tenant, name="ops", enabled=True, url="https://hooks.example.com/abc", fmt="slack"):
    secret = Secret(tenant_id=tenant.id, name=f"alert:{name}", ciphertext=Fernet(KEY).encrypt(url.encode()))
    session.add(secret)
    session.flush()
    c = AlertChannel(
        tenant_id=tenant.id,
        name=name,
        url_secret_id=secret.id,
        url_host="hooks.example.com",
        format=fmt,
        enabled=enabled,
    )
    session.add(c)
    session.flush()
    return c


def _finish(session, pipeline, status, attempt=1, error=TRACEBACK, queued_at=None):
    run = PipelineRun(
        id=uuid.uuid4(),
        tenant_id=pipeline.tenant_id,
        pipeline_id=pipeline.id,
        status=status,
        attempt=attempt,
        error_message=error,
        queued_at=queued_at or datetime.now(timezone.utc),
        started_at=queued_at,
        completed_at=datetime.now(timezone.utc),
    )
    session.add(run)
    session.flush()
    on_run_finished(session, run.id)
    session.commit()
    return run


def _deliveries(session, event=None):
    q = sa.select(AlertDelivery)
    if event:
        q = q.where(AlertDelivery.event == event)
    return session.scalars(q.order_by(AlertDelivery.created_at)).all()


def _alert_state(session, pipeline):
    session.expire_all()
    return session.get(Pipeline, pipeline.id).alert_failure_at


# headline ---------------------------------------------------------------------------------


def test_headline_is_the_exception_line_without_its_module():
    assert headline(TRACEBACK) == 'UndefinedTable: relation "orders" does not exist'


def test_headline_of_a_config_error_is_its_message_alone():
    tb = TRACEBACK.replace(
        'psycopg2.errors.UndefinedTable: relation "orders" does not exist',
        "ferryman.errors.PipelineConfigError: Stream 'orders' was not found",
    )
    assert headline(tb) == "Stream 'orders' was not found"


def test_headline_of_a_plain_message_and_of_a_long_one():
    assert headline("The run exceeded its time limit of 1m and was stopped.") == (
        "The run exceeded its time limit of 1m and was stopped."
    )
    long = headline("x" * 1000)
    assert len(long) == 300 and long.endswith("…")


# raising and clearing ---------------------------------------------------------------------


def test_a_failure_with_retries_left_does_not_alert(session, tenant):
    p = _pipeline(session, tenant, max_retries=2)
    _channel(session, tenant)
    _finish(session, p, RunStatus.FAILED, attempt=2)
    assert _deliveries(session) == []
    assert _alert_state(session, p) is None


def test_a_failure_out_of_retries_alerts_every_enabled_channel_once(session, tenant):
    p = _pipeline(session, tenant, max_retries=2)
    _channel(session, tenant, "ops")
    _channel(session, tenant, "data")
    _channel(session, tenant, "muted", enabled=False)
    run = _finish(session, p, RunStatus.FAILED, attempt=3)

    sent = _deliveries(session, RUN_FAILED)
    assert sorted(d.channel_name for d in sent) == ["data", "ops"]
    assert sent[0].payload["text"] == (
        'Ferryman: orders failed after 3 attempts: UndefinedTable: relation "orders" does not exist'
    )
    assert sent[0].payload["run"] == {
        "id": str(run.id),
        "status": "FAILED",
        "attempt": 3,
        "error": 'UndefinedTable: relation "orders" does not exist',
    }
    assert sent[0].payload["pipeline"] == {"id": str(p.id), "name": "orders"}
    assert _alert_state(session, p) is not None


def test_a_pipeline_that_keeps_failing_alerts_once(session, tenant):
    p = _pipeline(session, tenant, max_retries=0)
    _channel(session, tenant)
    for _ in range(3):
        _finish(session, p, RunStatus.FAILED, attempt=1)
    assert len(_deliveries(session, RUN_FAILED)) == 1


def test_recovery_alerts_once_and_reopens_the_next_incident(session, tenant):
    p = _pipeline(session, tenant, max_retries=0)
    _channel(session, tenant)
    _finish(session, p, RunStatus.FAILED)
    _finish(session, p, RunStatus.SUCCEEDED, error=None)
    _finish(session, p, RunStatus.SUCCEEDED, error=None)
    assert [d.event for d in _deliveries(session)] == [RUN_FAILED, RECOVERED]
    assert _deliveries(session, RECOVERED)[0].payload["text"] == (
        "Ferryman: orders recovered; its latest run succeeded."
    )
    assert _alert_state(session, p) is None
    _finish(session, p, RunStatus.FAILED)
    assert len(_deliveries(session, RUN_FAILED)) == 2


def test_a_config_error_alerts_at_once(session, tenant):
    p = _pipeline(session, tenant, max_retries=5)
    _channel(session, tenant)
    _finish(session, p, RunStatus.CONFIG_ERROR, attempt=1, error="Stream 'orders' was not found")
    assert _deliveries(session, RUN_FAILED)[0].payload["text"] == (
        "Ferryman: orders stopped on a configuration error: Stream 'orders' was not found"
    )


def test_a_failure_on_a_paused_pipeline_alerts_because_nothing_will_retry_it(session, tenant):
    p = _pipeline(session, tenant, status=PipelineStatus.PAUSED, max_retries=3)
    _channel(session, tenant)
    _finish(session, p, RunStatus.FAILED, attempt=1)
    assert len(_deliveries(session, RUN_FAILED)) == 1


def test_a_canceled_run_does_not_alert(session, tenant):
    p = _pipeline(session, tenant, max_retries=0)
    _channel(session, tenant)
    _finish(session, p, RunStatus.CANCELED)
    assert _deliveries(session) == []


def test_without_a_channel_the_incident_is_still_opened(session, tenant):
    # A channel added later must not receive old incidents, nor miss the recovery.
    p = _pipeline(session, tenant, max_retries=0)
    _finish(session, p, RunStatus.FAILED)
    assert _deliveries(session) == []
    assert _alert_state(session, p) is not None
    _channel(session, tenant)
    _finish(session, p, RunStatus.SUCCEEDED, error=None)
    assert [d.event for d in _deliveries(session)] == [RECOVERED]


def test_a_fault_in_alerting_never_loses_the_run_s_own_status(session, tenant, mocker):
    p = _pipeline(session, tenant)
    run = PipelineRun(
        id=uuid.uuid4(),
        tenant_id=tenant.id,
        pipeline_id=p.id,
        status=RunStatus.RUNNING,
        queued_at=NOW,
    )
    session.add(run)
    session.commit()
    mocker.patch("ferryman.alerts.on_run_finished", side_effect=RuntimeError("bug"))
    log = mocker.patch("ferryman.alerts.log")

    session.execute(sa.update(PipelineRun).where(PipelineRun.id == run.id).values(status=RunStatus.FAILED))
    record_run_finished(session, run.id)
    session.commit()

    session.expire_all()
    assert session.get(PipelineRun, run.id).status == RunStatus.FAILED
    log.exception.assert_called_once()


# the writers ------------------------------------------------------------------------------


def test_the_executor_raises_the_alert_with_the_failed_status(session, tenant, mocker):
    from ferryman.worker.executor import RunExecutor
    from tests.worker.conftest import fake_destination
    from tests.worker.test_executor import _make_fake_source, _make_full_pipeline

    pipeline, run, _, _ = _make_full_pipeline(session, tenant)
    session.execute(sa.update(Pipeline).where(Pipeline.id == pipeline.id).values(max_retries=0))
    session.commit()
    _channel(session, tenant)
    session.commit()
    fake_dst = fake_destination()
    fake_dst.merge_to_final.side_effect = RuntimeError("merge blew up")
    registry = fake_registry(_make_fake_source(), fake_dst)
    mocker.patch("ferryman.worker.executor.log")

    RunExecutor(session=session, registry=registry, worker_id="batch-worker-0").execute(run.id)

    (alert,) = _deliveries(session, RUN_FAILED)
    assert alert.payload["run"]["error"] == "RuntimeError: merge blew up"


def test_a_reclaim_out_of_retries_raises_the_alert(session, tenant):
    p = _pipeline(session, tenant, max_retries=0)
    _channel(session, tenant)
    run = PipelineRun(
        id=uuid.uuid4(),
        tenant_id=tenant.id,
        pipeline_id=p.id,
        status=RunStatus.RUNNING,
        attempt=1,
        queued_at=NOW,
        claim_token=uuid.uuid4(),
        worker_id="w",
    )
    session.add(run)
    session.flush()
    session.add(RunClaim(run_id=run.id, worker_id="w"))
    session.commit()

    reclaim_run(session, run)
    session.commit()

    (alert,) = _deliveries(session, RUN_FAILED)
    assert "worker stopped responding" in alert.payload["text"]


def test_a_reclaim_that_requeues_does_not_alert(session, tenant):
    p = _pipeline(session, tenant, max_retries=3)
    _channel(session, tenant)
    run = PipelineRun(
        id=uuid.uuid4(),
        tenant_id=tenant.id,
        pipeline_id=p.id,
        status=RunStatus.RUNNING,
        attempt=1,
        queued_at=NOW,
        claim_token=uuid.uuid4(),
        worker_id="w",
    )
    session.add(run)
    session.commit()

    reclaim_run(session, run)
    session.commit()

    assert _deliveries(session) == []


# SLA --------------------------------------------------------------------------------------


def _sla_pipeline(session, tenant, sla=3600, **kw):
    return _pipeline(
        session,
        tenant,
        schedule_type=ScheduleType.SLA_DRIVEN,
        schedule_config={"sla_seconds": sla, "min_interval_seconds": 60},
        **kw,
    )


def _success(session, p, minutes_ago):
    at = datetime.now(timezone.utc) - timedelta(minutes=minutes_ago)
    session.add(
        PipelineRun(
            id=uuid.uuid4(),
            tenant_id=p.tenant_id,
            pipeline_id=p.id,
            status=RunStatus.SUCCEEDED,
            queued_at=at,
            started_at=at,
            completed_at=at,
        )
    )
    session.commit()


def test_sla_missed_alerts_once_then_met_again(session, tenant):
    p = _sla_pipeline(session, tenant, sla=3600)
    _channel(session, tenant)
    _success(session, p, minutes_ago=90)

    check_sla(session)
    check_sla(session)
    (missed,) = _deliveries(session, SLA_MISSED)
    assert missed.payload["text"] == (
        "Ferryman: orders missed its SLA of 1h: its last successful run read the source 1h 30m ago."
    )

    _success(session, p, minutes_ago=1)
    check_sla(session)
    check_sla(session)
    (met,) = _deliveries(session, SLA_MET)
    assert met.payload["text"] == "Ferryman: orders is within its SLA of 1h again."


def test_sla_allows_a_grace_before_alerting(session, tenant):
    # A healthy SLA pipeline lands each run just inside the SLA; a late tick must not alert.
    p = _sla_pipeline(session, tenant, sla=3600)
    _channel(session, tenant)
    _success(session, p, minutes_ago=62)  # past 60m, inside the 3m grace
    check_sla(session)
    assert _deliveries(session) == []


def test_sla_of_a_pipeline_that_never_succeeded_counts_from_its_creation(session, tenant):
    _sla_pipeline(session, tenant, sla=3600, created_at=NOW - timedelta(hours=3))
    _channel(session, tenant)
    check_sla(session)
    assert _deliveries(session, SLA_MISSED)[0].payload["text"].endswith("it has had no successful run yet.")


def test_pausing_closes_an_sla_alert_without_a_word(session, tenant):
    p = _sla_pipeline(session, tenant, sla=3600)
    _channel(session, tenant)
    _success(session, p, minutes_ago=200)
    check_sla(session)
    session.execute(sa.update(Pipeline).where(Pipeline.id == p.id).values(status=PipelineStatus.PAUSED))
    session.commit()
    check_sla(session)
    session.expire_all()
    assert session.get(Pipeline, p.id).alert_sla_at is None
    assert [d.event for d in _deliveries(session)] == [SLA_MISSED]


def _hold_connection(session, p, end, status):
    from ferryman.db.models.connection import Connection
    from ferryman.enums import ConnectionStatus

    connection_id = p.source_config_id if end == "source" else p.destination_config_id
    session.get(Connection, connection_id).status = ConnectionStatus(status)
    session.commit()


@pytest.mark.parametrize("end", ["source", "destination"])
@pytest.mark.parametrize("status", ["PAUSED", "DISABLED"])
def test_no_sla_alert_is_raised_while_a_connection_holds_the_pipeline(end, status, session, tenant):
    # Someone paused or disabled the connection, and knows: a maintenance window is not lateness (#484).
    p = _sla_pipeline(session, tenant, sla=3600)
    _channel(session, tenant)
    _success(session, p, minutes_ago=200)
    _hold_connection(session, p, end, status)

    check_sla(session)

    assert _deliveries(session) == []
    session.expire_all()
    assert session.get(Pipeline, p.id).alert_sla_at is None


def test_holding_a_connection_closes_an_open_sla_alert_without_a_word(session, tenant):
    p = _sla_pipeline(session, tenant, sla=3600)
    _channel(session, tenant)
    _success(session, p, minutes_ago=200)
    check_sla(session)
    _hold_connection(session, p, "destination", "PAUSED")

    check_sla(session)

    session.expire_all()
    assert session.get(Pipeline, p.id).alert_sla_at is None
    assert [d.event for d in _deliveries(session)] == [SLA_MISSED]


def test_a_pipeline_back_from_a_held_connection_is_not_late_until_its_sla_has_passed_again(session, tenant):
    # What resuming the connection does to it (api/connections.set_status): its SLA counts from then.
    p = _sla_pipeline(session, tenant, sla=3600)
    _channel(session, tenant)
    _success(session, p, minutes_ago=600)
    _hold_connection(session, p, "source", "PAUSED")
    check_sla(session)
    _hold_connection(session, p, "source", "ACTIVE")
    session.execute(sa.update(Pipeline).where(Pipeline.id == p.id).values(sla_since=datetime.now(timezone.utc)))
    session.commit()

    check_sla(session)

    assert _deliveries(session) == []


def test_the_alert_is_not_raised_if_the_connection_is_held_as_the_check_writes_it(session, tenant, mocker):
    # The check read the pipeline as late, and the connection was paused before it wrote.
    from ferryman import alerts

    p = _sla_pipeline(session, tenant, sla=3600)
    _channel(session, tenant)
    _success(session, p, minutes_ago=200)
    real = alerts._check_one_sla

    def paused_meanwhile(session_, row, now):
        _hold_connection(session, p, "source", "PAUSED")
        return real(session_, row, now)

    mocker.patch.object(alerts, "_check_one_sla", paused_meanwhile)

    check_sla(session)

    assert _deliveries(session) == []
    session.expire_all()
    assert session.get(Pipeline, p.id).alert_sla_at is None


def test_a_pipeline_back_from_a_long_pause_is_not_late_until_its_sla_has_passed_again(session, tenant):
    # #252: measured from its last success alone, a pipeline resumed after a day sent "missed its
    # SLA" within a minute, then "within its SLA again" when its first run finished.
    now = datetime.now(timezone.utc)
    p = _sla_pipeline(session, tenant, sla=3600, sla_since=now - timedelta(minutes=5))
    _channel(session, tenant)
    _success(session, p, minutes_ago=24 * 60)
    check_sla(session)
    assert _deliveries(session) == []

    check_sla(session, now=now + timedelta(minutes=90))
    (missed,) = _deliveries(session, SLA_MISSED)
    assert missed.payload["text"] == (
        "Ferryman: orders missed its SLA of 1h: it has had no successful run since it was resumed or put on "
        "its SLA 1h 35m ago."
    )


def test_an_sla_alert_from_before_a_resume_closes_without_a_word(session, tenant):
    # Paused and resumed between two checks: the pause never showed, and the SLA counting afresh
    # would have sent "within its SLA again" with no new run.
    p = _sla_pipeline(session, tenant, sla=3600)
    _channel(session, tenant)
    _success(session, p, minutes_ago=200)
    check_sla(session)
    assert [d.event for d in _deliveries(session)] == [SLA_MISSED]
    session.execute(
        sa.update(Pipeline)
        .where(Pipeline.id == p.id)
        .values(sla_since=datetime.now(timezone.utc) + timedelta(seconds=1))
    )
    session.commit()
    check_sla(session)
    session.expire_all()
    assert session.get(Pipeline, p.id).alert_sla_at is None
    assert [d.event for d in _deliveries(session)] == [SLA_MISSED]


def test_a_resume_committed_after_the_check_read_its_pipelines_raises_no_alert(session, tenant):
    # Review of #438: the check reads its pipelines once, then checks each; a resume committed in
    # between left it measuring from before the pause, and it alerted just after the resume.
    from ferryman.alerts import _check_one_sla

    p = _sla_pipeline(session, tenant, sla=3600)
    _channel(session, tenant)
    _success(session, p, minutes_ago=24 * 60)
    read = session.execute(
        sa.select(
            Pipeline.id,
            Pipeline.tenant_id,
            Pipeline.name,
            Pipeline.schedule_config,
            Pipeline.created_at,
            Pipeline.sla_since,
            Pipeline.alert_sla_at,
        ).where(Pipeline.id == p.id)
    ).one()
    session.execute(sa.update(Pipeline).where(Pipeline.id == p.id).values(sla_since=datetime.now(timezone.utc)))
    session.commit()
    _check_one_sla(session, read, datetime.now(timezone.utc))
    session.expire_all()
    assert session.get(Pipeline, p.id).alert_sla_at is None
    assert _deliveries(session) == []


def test_a_success_after_the_resume_is_what_the_sla_counts_from(session, tenant):
    now = datetime.now(timezone.utc)
    p = _sla_pipeline(session, tenant, sla=3600, sla_since=now - timedelta(hours=5))
    _channel(session, tenant)
    _success(session, p, minutes_ago=90)
    check_sla(session)
    assert _deliveries(session, SLA_MISSED)[0].payload["text"].endswith("read the source 1h 30m ago.")


# delivery ---------------------------------------------------------------------------------


def _pending(session, tenant, channel, event=RUN_FAILED):
    d = AlertDelivery(
        tenant_id=tenant.id,
        channel_id=channel.id if channel else None,
        channel_name=channel.name if channel else "gone",
        event=event,
        payload={"event": event, "text": "Ferryman: orders failed", "pipeline": {"id": "p1", "name": "orders"}},
        status="pending",
        attempts=0,
        next_attempt_at=datetime.now(timezone.utc) - timedelta(seconds=1),
    )
    session.add(d)
    session.commit()
    return d.id


def _deliver(session, send, public_url=None):
    return deliver_due(session, channel_url_resolver(session, build_fernet(KEY)), public_url, send=send)


def test_delivery_posts_the_decrypted_url_and_marks_it_sent(session, tenant):
    c = _channel(session, tenant, url="https://hooks.example.com/T1/B2/secret")
    d = _pending(session, tenant, c)
    send = MagicMock()

    assert _deliver(session, send, public_url="https://dr.example.com/") == 1

    send.assert_called_once_with(
        "https://hooks.example.com/T1/B2/secret",
        {"text": "Ferryman: orders failed https://dr.example.com/pipelines/p1"},
    )
    row = session.get(AlertDelivery, d)
    assert (row.status, row.attempts, row.last_error) == ("sent", 1, None)
    assert _deliver(session, send) == 0


def test_a_transient_failure_is_retried_with_backoff_then_gives_up(session, tenant):
    c = _channel(session, tenant)
    d = _pending(session, tenant, c)
    send = MagicMock(side_effect=SendError("The webhook answered HTTP 503", retry=True))

    _deliver(session, send)
    row = session.get(AlertDelivery, d)
    assert (row.status, row.attempts, row.last_error) == ("pending", 1, "The webhook answered HTTP 503")
    wait = (aware(row.next_attempt_at) - datetime.now(timezone.utc)).total_seconds()
    assert 25 < wait <= 30

    for _ in range(alerts.MAX_ATTEMPTS - 1):
        session.execute(
            sa.update(AlertDelivery).values(next_attempt_at=datetime.now(timezone.utc) - timedelta(seconds=1))
        )
        session.commit()
        _deliver(session, send)
    session.expire_all()
    row = session.get(AlertDelivery, d)
    assert (row.status, row.attempts) == ("failed", alerts.MAX_ATTEMPTS)


def test_a_permanent_failure_is_not_retried(session, tenant):
    c = _channel(session, tenant)
    d = _pending(session, tenant, c)
    _deliver(session, MagicMock(side_effect=SendError("The webhook answered HTTP 404", retry=False)))
    row = session.get(AlertDelivery, d)
    assert (row.status, row.attempts) == ("failed", 1)


def test_a_deleted_or_turned_off_channel_fails_its_delivery(session, tenant):
    off = _channel(session, tenant, "off", enabled=False)
    gone = _pending(session, tenant, None)
    muted = _pending(session, tenant, off)
    send = MagicMock()
    _deliver(session, send)
    send.assert_not_called()
    assert session.get(AlertDelivery, gone).last_error == "The channel was deleted"
    assert session.get(AlertDelivery, muted).last_error == "The channel was turned off"


def test_without_a_secret_key_the_delivery_says_so(session, tenant):
    c = _channel(session, tenant)
    d = _pending(session, tenant, c)
    deliver_due(session, channel_url_resolver(session, None), None, send=MagicMock())
    assert "FERRYMAN_SECRET_KEY" in session.get(AlertDelivery, d).last_error


def test_a_leased_delivery_is_not_sent_twice(session, tenant):
    # A second scheduler's dispatcher finds the lease and skips the row.
    c = _channel(session, tenant)
    _pending(session, tenant, c)
    send = MagicMock(side_effect=lambda *a: _deliver(session, second))
    second = MagicMock()
    _deliver(session, send)
    second.assert_not_called()


def test_json_format_sends_the_whole_event():
    payload = {"event": RUN_FAILED, "text": "t", "pipeline": {"id": "p1", "name": "orders"}}
    assert render("json", payload, None) == payload
    assert render("json", payload, "https://dr.example.com")["url"] == "https://dr.example.com/pipelines/p1"


# the HTTP rules ---------------------------------------------------------------------------


def test_only_https_urls_are_sent():
    with pytest.raises(SendError, match="https://") as exc:
        alerts.post("http://hooks.example.com/x", {})
    assert exc.value.retry is False


def test_a_link_local_host_is_refused():
    with pytest.raises(SendError, match="link-local") as exc:
        alerts.post("https://169.254.169.254/latest/meta-data", {})
    assert exc.value.retry is False


@pytest.mark.parametrize(
    "code, retry", [(404, False), (410, False), (301, False), (429, True), (500, True), (503, True)]
)
def test_http_errors_are_sorted_into_retry_or_give_up(mocker, code, retry):
    mocker.patch("ferryman.alerts._check", return_value=("h", Endpoint("192.0.2.1", False)))
    opener = mocker.patch("urllib.request.build_opener").return_value
    opener.open.side_effect = urllib.error.HTTPError("https://h/x", code, "x", {}, io.BytesIO())
    with pytest.raises(SendError) as exc:
        alerts.post("https://h/x", {"text": "t"})
    assert exc.value.retry is retry


def test_a_send_goes_to_the_address_checked(mocker):
    # The receiver's name is not resolved again: it could answer a second lookup with the
    # metadata address. The name still drives SNI and the certificate check.
    mocker.patch("ferryman.alerts._check", return_value=("hooks.example.com", Endpoint("192.0.2.7", False)))
    mocker.patch.dict("os.environ", {}, clear=True)
    build = mocker.patch("urllib.request.build_opener")
    alerts.post("https://hooks.example.com/x", {"text": "t"})
    (pinned,) = [h for h in build.call_args.args if isinstance(h, endpoints.PinnedHTTPS)]
    assert pinned._address == "192.0.2.7"

    connection = endpoints.PinnedHTTPSConnection("hooks.example.com", address="192.0.2.7", timeout=3)
    create = mocker.patch("ferryman.connectors.endpoints.socket.create_connection")
    wrap = mocker.patch.object(connection._context, "wrap_socket")
    connection.connect()
    assert create.call_args.args[0] == ("192.0.2.7", 443)
    assert wrap.call_args.kwargs["server_hostname"] == "hooks.example.com"


def test_through_an_egress_proxy_the_send_is_not_pinned(mocker):
    mocker.patch("ferryman.alerts._check", return_value=("hooks.example.com", Endpoint("192.0.2.7", False)))
    mocker.patch.dict("os.environ", {"HTTPS_PROXY": "http://proxy.internal:3128"}, clear=True)
    build = mocker.patch("urllib.request.build_opener")
    alerts.post("https://hooks.example.com/x", {"text": "t"})
    assert not [h for h in build.call_args.args if isinstance(h, endpoints.PinnedHTTPS)]


def test_an_unresolvable_receiver_is_retried_but_its_url_can_be_saved(mocker):
    with pytest.raises(SendError, match="could not resolve") as exc:
        alerts.post("https://no-such-host.invalid/x", {})
    assert exc.value.retry is True
    assert alerts.check_url("https://no-such-host.invalid/x") == "no-such-host.invalid"


def test_redirects_are_not_followed():
    handler = endpoints.NoRedirects()
    assert handler.redirect_request(None, None, 302, "Found", {}, "https://elsewhere/") is None


# what a gap review found ------------------------------------------------------------------


def test_an_unexpected_error_is_a_counted_attempt_and_does_not_hold_up_the_rest(session, tenant, mocker):
    # Raised outside SendError (urllib's ValueError for a malformed URL, http.client's
    # BadStatusLine), it escaped the pass: the delivery was retried every lease without end
    # and those after it waited.
    c = _channel(session, tenant)
    stuck = _pending(session, tenant, c)
    other = _channel(session, tenant, "other")
    fine = _pending(session, tenant, other)
    log = mocker.patch("ferryman.alerts.log")

    def send(url, body):
        if url == "https://hooks.example.com/abc" and send.calls == 0:
            send.calls += 1
            raise ValueError("URL can't contain control characters")

    send.calls = 0
    _deliver(session, send)

    row = session.get(AlertDelivery, stuck)
    assert (row.status, row.attempts) == ("pending", 1)
    assert row.last_error == "Unexpected error: ValueError: URL can't contain control characters"
    assert session.get(AlertDelivery, fine).status == "sent"
    log.exception.assert_called_once()


def test_a_delivery_deleted_while_its_send_fails_does_not_hold_up_the_rest(session, tenant, mocker):
    # After an unexpected error the pass rolls back and reads the delivery again. One deleted
    # meanwhile read as None and raised AttributeError out of the pass, leaving those after it
    # unsent.
    c = _channel(session, tenant)
    gone = _pending(session, tenant, c)
    other = _channel(session, tenant, "other")
    fine = _pending(session, tenant, other)
    mocker.patch("ferryman.alerts.log")

    def send(url, body):
        if send.calls == 0:
            send.calls += 1
            session.execute(sa.delete(AlertDelivery).where(AlertDelivery.id == gone))
            session.commit()
            raise ValueError("URL can't contain control characters")

    send.calls = 0
    _deliver(session, send)

    assert session.get(AlertDelivery, gone) is None
    assert session.get(AlertDelivery, fine).status == "sent"


def test_a_url_with_spaces_or_a_bad_port_is_refused_before_it_is_stored():
    for url in ("https://exa mple.com/x", "https://example.com/a\nb", "https://example.com:abc/x"):
        with pytest.raises(SendError) as exc:
            alerts.check_url(url)
        assert exc.value.retry is False


def test_an_unreadable_answer_is_retried(mocker):
    import http.client

    mocker.patch("ferryman.alerts._check", return_value=("h", Endpoint("192.0.2.1", False)))
    opener = mocker.patch("urllib.request.build_opener").return_value
    opener.open.side_effect = http.client.BadStatusLine("garbage")
    with pytest.raises(SendError) as exc:
        alerts.post("https://h/x", {"text": "t"})
    assert exc.value.retry is True


def test_a_429_brings_its_retry_after(mocker):
    from email.message import Message

    headers = Message()
    headers["Retry-After"] = "120"
    mocker.patch("ferryman.alerts._check", return_value=("h", Endpoint("192.0.2.1", False)))
    opener = mocker.patch("urllib.request.build_opener").return_value
    opener.open.side_effect = urllib.error.HTTPError("https://h/x", 429, "slow down", headers, io.BytesIO())
    with pytest.raises(SendError) as exc:
        alerts.post("https://h/x", {"text": "t"})
    assert (exc.value.retry, exc.value.retry_after) == (True, 120)


def _pending_for(session, tenant, channel, pipeline_id, event, created_at, job_id=None):
    d = AlertDelivery(
        tenant_id=tenant.id,
        channel_id=channel.id,
        channel_name=channel.name,
        pipeline_id=pipeline_id,
        pipeline_name="orders",
        event=event,
        payload={"event": event, "text": event, "pipeline": None, **({"job": {"id": job_id}} if job_id else {})},
        status="pending",
        attempts=0,
        next_attempt_at=datetime.now(timezone.utc) - timedelta(seconds=1),
        created_at=created_at,
    )
    session.add(d)
    session.commit()
    return d.id


@pytest.mark.parametrize("of_a_job", [False, True])
def test_a_recovery_waits_for_the_failure_still_in_its_backoff(session, tenant, of_a_job):
    # A job's alerts name no pipeline, only the job in their payload.
    c = _channel(session, tenant)
    p, job_id = (None, "a-job") if of_a_job else (uuid.uuid4(), None)
    failed = _pending_for(session, tenant, c, p, RUN_FAILED, NOW - timedelta(minutes=2), job_id)
    session.execute(
        sa.update(AlertDelivery)
        .where(AlertDelivery.id == failed)
        .values(attempts=1, next_attempt_at=datetime.now(timezone.utc) + timedelta(minutes=5))
    )
    session.commit()
    recovered = _pending_for(session, tenant, c, p, RECOVERED, NOW - timedelta(minutes=1), job_id)
    elsewhere = _pending_for(
        session, tenant, c, None if of_a_job else uuid.uuid4(), RUN_FAILED, NOW, "another" if of_a_job else None
    )
    # One about neither (an API key) waits behind nothing.
    neither = _pending_for(session, tenant, c, None, "api_key_expiring", NOW)
    send = MagicMock()

    _deliver(session, send)

    assert session.get(AlertDelivery, recovered).status == "pending"
    assert session.get(AlertDelivery, elsewhere).status == "sent"
    assert session.get(AlertDelivery, neither).status == "sent"

    session.execute(
        sa.update(AlertDelivery)
        .where(AlertDelivery.id == failed)
        .values(next_attempt_at=datetime.now(timezone.utc) - timedelta(seconds=1))
    )
    session.commit()
    _deliver(session, send)
    session.expire_all()
    # The failure goes first; the recovery is still held while it was pending.
    assert session.get(AlertDelivery, failed).status == "sent"
    assert session.get(AlertDelivery, recovered).status == "pending"
    _deliver(session, send)
    session.expire_all()
    assert session.get(AlertDelivery, recovered).status == "sent"


def test_a_lease_lasts_from_when_it_is_taken_however_long_the_sends_before_it_took(session, tenant, monkeypatch):
    # Counted from the pass's start, the last of a slow pass was leased for a time already past,
    # and a second scheduler sent it too.
    c = _channel(session, tenant)
    for minutes in (3, 2):
        _pending_for(session, tenant, c, uuid.uuid4(), RUN_FAILED, NOW - timedelta(minutes=minutes))
    clock = [datetime.now(timezone.utc)]

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return clock[0]

    monkeypatch.setattr(alerts, "datetime", Clock)
    leases = []

    def send(url, body):
        current = sa.select(sa.func.max(AlertDelivery.next_attempt_at)).where(AlertDelivery.status == "pending")
        leases.append((aware(session.scalar(current)) - clock[0]).total_seconds())
        clock[0] += timedelta(seconds=alerts.LEASE_SECONDS + 30)

    _deliver(session, send)

    assert leases == [alerts.LEASE_SECONDS] * 2


def test_retry_after_paces_the_whole_channel_without_spending_attempts(session, tenant):
    c = _channel(session, tenant)
    other = _channel(session, tenant, "other")
    first = _pending_for(session, tenant, c, uuid.uuid4(), RUN_FAILED, NOW - timedelta(minutes=3))
    queued = _pending_for(session, tenant, c, uuid.uuid4(), RUN_FAILED, NOW - timedelta(minutes=2))
    unaffected = _pending_for(session, tenant, other, uuid.uuid4(), RUN_FAILED, NOW - timedelta(minutes=1))

    def send(url, body):
        if url == "https://hooks.example.com/abc":
            raise SendError("The webhook answered HTTP 429", retry=True, retry_after=600)

    deliver_due(session, channel_url_resolver(session, build_fernet(KEY)), None, send=send, limit=1)

    session.expire_all()

    def wait(i):
        return (aware(session.get(AlertDelivery, i).next_attempt_at) - datetime.now(timezone.utc)).total_seconds()

    assert session.get(AlertDelivery, first).attempts == 1 and 590 < wait(first) <= 600
    assert session.get(AlertDelivery, queued).attempts == 0 and 590 < wait(queued) <= 600
    assert wait(unaffected) < 0


# API key expiry ---------------------------------------------------------------------------

NOW = datetime(2026, 10, 24, 12, 0, tzinfo=timezone.utc)


def _key(session, tenant, name="ci-deploy", lifetime_days=90, left=timedelta(days=13)):
    from ferryman.db.models.api_key import ApiKey

    expires = NOW + left
    key = ApiKey(
        id=uuid.uuid4(),
        tenant_id=tenant.id,
        name=name,
        prefix="drk_abcdefgh",
        secret_hash=uuid.uuid4().hex * 2,
        permissions=["runs:view"],
        created_by_email="a@b.c",
        created_at=expires - timedelta(days=lifetime_days),
        expires_at=expires,
    )
    session.add(key)
    session.commit()
    return key


def test_a_key_two_weeks_from_expiry_alerts_every_channel_once(session, tenant):
    _channel(session, tenant, "ops")
    _channel(session, tenant, "sec")
    _key(session, tenant, left=timedelta(days=13, hours=2))
    alerts.check_key_expiry(session, now=NOW)
    alerts.check_key_expiry(session, now=NOW + timedelta(hours=1))
    sent = _deliveries(session, alerts.API_KEY_EXPIRING)
    assert sorted(d.channel_name for d in sent) == ["ops", "sec"]
    assert sent[0].payload["text"] == (
        "Ferryman: API key ci-deploy expires in 14 days (2026-11-06). Create a new key and revoke this one."
    )
    assert sent[0].payload["api_key"]["name"] == "ci-deploy"
    assert sent[0].pipeline_id is None


def test_a_key_further_out_or_already_expired_does_not_alert(session, tenant):
    _channel(session, tenant)
    _key(session, tenant, "later", left=timedelta(days=15))
    _key(session, tenant, "gone", left=-timedelta(hours=1))
    alerts.check_key_expiry(session, now=NOW)
    assert _deliveries(session) == []


def test_a_key_made_to_be_short_never_warns(session, tenant):
    _channel(session, tenant)
    _key(session, tenant, lifetime_days=14, left=timedelta(days=3))
    alerts.check_key_expiry(session, now=NOW)
    assert _deliveries(session) == []


def test_a_tenant_without_a_channel_still_marks_the_key_so_a_later_channel_hears_nothing_old(session, tenant):
    from ferryman.db.models.api_key import ApiKey

    key = _key(session, tenant)
    alerts.check_key_expiry(session, now=NOW)
    _channel(session, tenant)
    session.commit()
    alerts.check_key_expiry(session, now=NOW + timedelta(hours=1))
    assert _deliveries(session) == []
    session.expire_all()
    assert session.get(ApiKey, key.id).expiry_alerted_at is not None


def test_a_key_alert_links_to_the_keys_page():
    payload = {"event": "api_key_expiring", "text": "t", "pipeline": None, "api_key": {"id": "k", "name": "ci"}}
    assert render("slack", payload, "https://dr.example.com/") == {"text": "t https://dr.example.com/admin/api-keys"}


def test_a_job_alert_links_to_the_job_run_it_is_about():
    payload = {"text": "t", "job": {"id": "j1"}, "job_run": {"id": "r1", "status": "FAILED"}}
    assert render("slack", payload, "https://dr.example.com/") == {"text": "t https://dr.example.com/jobs/j1/runs/r1"}
    assert render("slack", {"text": "t", "job": {"id": "j1"}}, "https://dr.example.com") == {
        "text": "t https://dr.example.com/jobs/j1"
    }


def test_slack_reads_no_mention_or_link_out_of_a_name():
    text = "Pipeline <!channel> <https://evil.example|orders> & co failed"
    assert render("slack", {"text": text}, None) == {
        "text": "Pipeline &lt;!channel&gt; &lt;https://evil.example|orders&gt; &amp; co failed"
    }
    assert render("json", {"text": text}, None)["text"] == text
