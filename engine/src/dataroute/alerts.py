import functools
import http.client
import json
import logging
import re
import socket
import threading
import urllib.error
import urllib.request
import uuid
from datetime import datetime, timedelta, timezone
from urllib.parse import urlsplit

import sqlalchemy as sa
from prometheus_client import Counter
from sqlalchemy.orm import Session, aliased

from dataroute.connectors.endpoints import Endpoint, UnresolvedHost, check_endpoint
from dataroute.db.models.alert import AlertChannel, AlertDelivery
from dataroute.db.models.api_key import ApiKey
from dataroute.db.models.pipeline import Pipeline
from dataroute.db.models.pipeline_run import PipelineRun
from dataroute.enums import PipelineStatus, RunStatus, ScheduleType
from dataroute.errors import PipelineConfigError
from dataroute.scheduler.evaluator import sla_seconds

log = logging.getLogger(__name__)

ALERTS_SENT = Counter(
    "dataroute_alerts_sent",
    "Alert deliveries the dispatcher attempted: sent, retry (will be tried again) or failed.",
    ["outcome"],
)

RUN_FAILED = "run_failed"
RECOVERED = "recovered"
SLA_MISSED = "sla_missed"
SLA_MET = "sla_met"
TEST = "test"
API_KEY_EXPIRING = "api_key_expiring"

# The SPA's lib/apiKeys.ts:EXPIRY_WARNING_DAYS, which marks the key on its page; change one,
# change the other.
KEY_EXPIRY_WARNING = timedelta(days=14)

FORMATS = ("slack", "json")
SEND_TIMEOUT_SECONDS = 10
MAX_ATTEMPTS = 8
LEASE_SECONDS = 120
_HEADLINE_MAX = 300
_TRACEBACK = "Traceback (most recent call last):"
_EXCEPTION_LINE = re.compile(r"^(?:[A-Za-z_]\w*\.)*([A-Za-z_]\w*): (.*)$")


def _utc(value: datetime | None) -> datetime | None:
    if value is not None and value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value


def headline(message: str | None) -> str:
    # The SPA's lib/runs.ts:errorHeadline, in Python: the exception line of a stored traceback,
    # module path dropped, and the class too for PipelineConfigError, whose message is written
    # for the user. Only this line leaves DataRoute: a full traceback can hold row values.
    if not message:
        return ""
    lines = message.split("\n")
    starts = [i for i, line in enumerate(lines) if line.startswith(_TRACEBACK)]
    if starts:
        line = next((x for x in lines[starts[-1] + 1:] if x.strip() and not x[0].isspace()), None)
    else:
        line = next((x for x in lines if x.strip()), None)
    if line is None:
        text = message.strip()
    else:
        m = _EXCEPTION_LINE.match(line.strip())
        if not starts or not m:
            text = line.strip()
        else:
            text = m.group(2) if m.group(1) == "PipelineConfigError" else f"{m.group(1)}: {m.group(2)}"
    return text if len(text) <= _HEADLINE_MAX else text[: _HEADLINE_MAX - 1] + "…"


def _duration(seconds: float) -> str:
    seconds = int(seconds)
    if seconds >= 86_400 and seconds % 3600 == 0:
        return f"{seconds // 3600}h"
    hours, rest = divmod(seconds, 3600)
    minutes = rest // 60
    if hours:
        return f"{hours}h {minutes}m" if minutes else f"{hours}h"
    return f"{minutes}m" if minutes else f"{seconds}s"


def enqueue(session: Session, tenant_id, event: str, text: str, pipeline_id=None,
            pipeline_name: str | None = None, detail: dict | None = None) -> int:
    # Added to the caller's transaction, which also records what the alert reports, so the
    # alert exists exactly when that does. A tenant with no channel still gets its alert state
    # set by the caller, so adding a channel later doesn't replay old incidents.
    now = datetime.now(timezone.utc)
    channels = session.execute(
        sa.select(AlertChannel.id, AlertChannel.name).where(
            AlertChannel.tenant_id == tenant_id, AlertChannel.enabled.is_(True)
        )
    ).all()
    payload = {
        "event": event,
        "text": text,
        "pipeline": {"id": str(pipeline_id), "name": pipeline_name} if pipeline_id else None,
        "occurred_at": now.isoformat(),
        **(detail or {}),
    }
    for channel_id, channel_name in channels:
        session.add(AlertDelivery(
            tenant_id=tenant_id, channel_id=channel_id, channel_name=channel_name,
            pipeline_id=pipeline_id, pipeline_name=pipeline_name, event=event,
            payload=payload, status="pending", attempts=0, next_attempt_at=now,
        ))
    return len(channels)


def on_run_finished(session: Session, run_id: uuid.UUID) -> None:
    # Called by every writer of a terminal status (executor._set_run, the heartbeat's time
    # limit, reclaim_run) after its fenced update and before its commit. One alert per
    # incident: alert_failure_at is set with a guarded update, so a pipeline that keeps failing
    # is quiet until it succeeds, which sends one recovery and clears it.
    row = session.execute(
        sa.select(
            PipelineRun.status, PipelineRun.attempt, PipelineRun.error_message,
            Pipeline.id, Pipeline.tenant_id, Pipeline.name, Pipeline.status,
            Pipeline.max_retries, Pipeline.alert_failure_at,
        )
        .join(Pipeline, Pipeline.id == PipelineRun.pipeline_id)
        .where(PipelineRun.id == run_id)
    ).one_or_none()
    if row is None:
        return
    status, attempt, error, pipeline_id, tenant_id, name, pipeline_status, max_retries, open_at = row
    now = datetime.now(timezone.utc)

    if status == RunStatus.SUCCEEDED:
        if open_at is None:
            return
        cleared = session.execute(
            sa.update(Pipeline)
            .where(Pipeline.id == pipeline_id, Pipeline.alert_failure_at.is_not(None))
            .values(alert_failure_at=None)
            .execution_options(synchronize_session=False)
        )
        if cleared.rowcount == 1:
            enqueue(session, tenant_id, RECOVERED, f"DataRoute: {name} recovered; its latest run succeeded.",
                    pipeline_id, name, {"run": {"id": str(run_id), "status": status.value}})
        return

    # Failed for good: never retried (CONFIG_ERROR), or out of retries, or on a pipeline the
    # scheduler won't retry (paused or disabled). The scheduler's own rule, scheduler/evaluator.
    for_good = status == RunStatus.CONFIG_ERROR or (
        status == RunStatus.FAILED
        and (pipeline_status != PipelineStatus.ACTIVE or attempt > max_retries)
    )
    if not for_good or open_at is not None:
        return
    raised = session.execute(
        sa.update(Pipeline)
        .where(Pipeline.id == pipeline_id, Pipeline.alert_failure_at.is_(None))
        .values(alert_failure_at=now)
        .execution_options(synchronize_session=False)
    )
    if raised.rowcount != 1:
        return
    reason = headline(error)
    if status == RunStatus.CONFIG_ERROR:
        text = f"DataRoute: {name} stopped on a configuration error: {reason}"
    else:
        text = f"DataRoute: {name} failed after {attempt} {'attempt' if attempt == 1 else 'attempts'}: {reason}"
    enqueue(session, tenant_id, RUN_FAILED, text, pipeline_id, name, {
        "run": {"id": str(run_id), "status": status.value, "attempt": attempt, "error": reason},
    })


def record_run_finished(session: Session, run_id: uuid.UUID) -> None:
    # What the writers call: inside a savepoint, so a fault in alerting loses the alert, never
    # the run's own status in the same transaction.
    try:
        with session.begin_nested():
            on_run_finished(session, run_id)
    except Exception:
        log.exception("Run %s: could not record its alert", run_id)


def sla_grace_seconds(sla: int) -> int:
    # The scheduler aims to land each run just inside the SLA, so data reaches the line on
    # every healthy cycle; without some grace the alert would flap whenever a tick was late.
    return max(60, sla // 20)


def check_sla(session: Session, now: datetime | None = None) -> None:
    now = now or datetime.now(timezone.utc)
    # A pipeline paused, disabled or moved off SLA_DRIVEN closes its SLA alert without a word.
    session.execute(
        sa.update(Pipeline)
        .where(
            Pipeline.alert_sla_at.is_not(None),
            sa.or_(Pipeline.status != PipelineStatus.ACTIVE, Pipeline.schedule_type != ScheduleType.SLA_DRIVEN),
        )
        .values(alert_sla_at=None)
        .execution_options(synchronize_session=False)
    )
    session.commit()
    pipelines = session.execute(
        sa.select(
            Pipeline.id, Pipeline.tenant_id, Pipeline.name, Pipeline.schedule_config,
            Pipeline.created_at, Pipeline.alert_sla_at,
        ).where(Pipeline.status == PipelineStatus.ACTIVE, Pipeline.schedule_type == ScheduleType.SLA_DRIVEN)
    ).all()
    for p in pipelines:
        try:
            _check_one_sla(session, p, now)
        except Exception:
            log.exception("Could not check the SLA of pipeline %s", p.id)
            session.rollback()


def check_key_expiry(session: Session, now: datetime | None = None) -> None:
    # One alert per key, KEY_EXPIRY_WARNING before it expires. A key made to last no longer
    # than that is meant to be short, and warning about it as it is made would be noise.
    now = now or datetime.now(timezone.utc)
    keys = session.execute(
        sa.select(ApiKey.id, ApiKey.tenant_id, ApiKey.name, ApiKey.created_at, ApiKey.expires_at).where(
            ApiKey.expiry_alerted_at.is_(None),
            ApiKey.expires_at > now,
            ApiKey.expires_at <= now + KEY_EXPIRY_WARNING,
        )
    ).all()
    for key in keys:
        # Compared here: SQLite can't subtract an interval from a column.
        if _utc(key.expires_at) - _utc(key.created_at) <= KEY_EXPIRY_WARNING:
            continue
        try:
            changed = session.execute(
                sa.update(ApiKey).where(ApiKey.id == key.id, ApiKey.expiry_alerted_at.is_(None))
                .values(expiry_alerted_at=now).execution_options(synchronize_session=False)
            )
            if changed.rowcount == 1:
                expires = _utc(key.expires_at)
                days = -(-(expires - now) // timedelta(days=1))
                left = "1 day" if days == 1 else f"{days} days"
                enqueue(
                    session, key.tenant_id, API_KEY_EXPIRING,
                    f"DataRoute: API key {key.name} expires in {left} ({expires:%Y-%m-%d}). "
                    "Create a new key and revoke this one.",
                    detail={
                        "api_key": {"id": str(key.id), "name": key.name},
                        "expires_at": expires.isoformat(),
                    },
                )
            session.commit()
        except Exception:
            log.exception("Could not alert on the expiry of API key %s", key.id)
            session.rollback()


def _check_one_sla(session: Session, p, now: datetime) -> None:
    # The data is as fresh as the last successful run's read, which starts when it does.
    last = session.execute(
        sa.select(PipelineRun.started_at, PipelineRun.queued_at)
        .where(PipelineRun.pipeline_id == p.id, PipelineRun.status == RunStatus.SUCCEEDED)
        .order_by(PipelineRun.queued_at.desc(), PipelineRun.id.desc())
        .limit(1)
    ).one_or_none()
    as_of = _utc(last.started_at or last.queued_at) if last else None
    age = (now - (as_of or _utc(p.created_at))).total_seconds()
    sla = sla_seconds(p.schedule_config)
    missed = age > sla + sla_grace_seconds(sla)
    if missed and p.alert_sla_at is None:
        changed = session.execute(
            sa.update(Pipeline).where(Pipeline.id == p.id, Pipeline.alert_sla_at.is_(None))
            .values(alert_sla_at=now).execution_options(synchronize_session=False)
        )
        if changed.rowcount == 1:
            since = f"its last successful run read the source {_duration(age)} ago" if as_of else (
                "it has had no successful run yet"
            )
            enqueue(session, p.tenant_id, SLA_MISSED,
                    f"DataRoute: {p.name} missed its SLA of {_duration(sla)}: {since}.",
                    p.id, p.name, {"sla_seconds": sla, "data_age_seconds": int(age)})
    elif not missed and p.alert_sla_at is not None:
        changed = session.execute(
            sa.update(Pipeline).where(Pipeline.id == p.id, Pipeline.alert_sla_at.is_not(None))
            .values(alert_sla_at=None).execution_options(synchronize_session=False)
        )
        if changed.rowcount == 1:
            enqueue(session, p.tenant_id, SLA_MET,
                    f"DataRoute: {p.name} is within its SLA of {_duration(sla)} again.",
                    p.id, p.name, {"sla_seconds": sla, "data_age_seconds": int(age)})
    session.commit()


class SendError(Exception):
    def __init__(self, message: str, retry: bool, retry_after: int | None = None) -> None:
        super().__init__(message)
        self.retry = retry
        # The receiver's Retry-After, in seconds, when it gave one with a 429 or 503.
        self.retry_after = retry_after


class _NoRedirects(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def check_url(url: str) -> str:
    # HTTPS only: the payload names pipelines and carries their error line. Returns the host.
    # Run when a URL is saved: a name that doesn't resolve yet is stored, since what matters is
    # where a send connects, and post() checks and pins that every time.
    try:
        return _check(url)[0]
    except SendError as exc:
        if isinstance(exc.__cause__, UnresolvedHost):
            return urlsplit(url).hostname
        raise


def _check(url: str) -> tuple[str, Endpoint]:
    parts = urlsplit(url)
    if parts.scheme != "https" or not parts.hostname:
        raise SendError("Webhook URLs must start with https://", retry=False)
    # urllib refuses these only when it sends, which used to leave such a URL stored and its
    # every delivery failing outside the error handling.
    if any(c.isspace() or ord(c) < 32 or ord(c) == 127 for c in url):
        raise SendError("The webhook URL contains spaces or control characters", retry=False)
    try:
        port = parts.port or 443
    except ValueError as exc:
        raise SendError("The webhook URL has an invalid port", retry=False) from exc
    try:
        endpoint = check_endpoint(parts.hostname, port)
    except PipelineConfigError as exc:
        raise SendError(str(exc), retry=False) from exc
    except UnresolvedHost as exc:
        raise SendError(f"Could not reach the webhook: {exc}", retry=True) from exc
    return parts.hostname, endpoint


class _PinnedHTTPSConnection(http.client.HTTPSConnection):
    # Connects to the address the check passed instead of resolving the name again; the name
    # still goes into SNI and the certificate check, and the URL still sets the Host header.
    def __init__(self, host, *, address: str, **kwargs):
        super().__init__(host, **kwargs)
        self._address = address

    def connect(self):
        sock = socket.create_connection((self._address, self.port), self.timeout, self.source_address)
        self.sock = self._context.wrap_socket(sock, server_hostname=self.host)


class _PinnedHTTPS(urllib.request.HTTPSHandler):
    def __init__(self, address: str):
        super().__init__()
        self._address = address

    def https_open(self, req):
        connection = functools.partial(_PinnedHTTPSConnection, address=self._address)
        return self.do_open(connection, req, context=self._context)


def _proxied(host: str) -> bool:
    # Through an egress proxy the proxy resolves the name, so there is no address to pin.
    return bool(urllib.request.getproxies().get("https")) and not urllib.request.proxy_bypass(host)


def _retry_after(exc: urllib.error.HTTPError) -> int | None:
    # Seconds only; the HTTP-date form is rare for webhooks and falls back to the backoff.
    value = (exc.headers or {}).get("Retry-After")
    try:
        return max(0, int(value)) if value is not None else None
    except ValueError:
        return None


def post(url: str, body: dict) -> None:
    # Checked before every send, as connections are: the host is resolved and refused if it
    # is link-local (cloud metadata) or DataRoute's own database server, and the request goes
    # to the address checked. Redirects are not followed, so a receiver can't bounce the
    # request somewhere the check didn't see.
    host, endpoint = _check(url)
    request = urllib.request.Request(
        url, data=json.dumps(body).encode(), method="POST",
        headers={"Content-Type": "application/json", "User-Agent": "DataRoute-alerts"},
    )
    handlers = [_NoRedirects] if _proxied(host) else [_NoRedirects, _PinnedHTTPS(endpoint.address)]
    opener = urllib.request.build_opener(*handlers)
    try:
        with opener.open(request, timeout=SEND_TIMEOUT_SECONDS) as response:
            response.read(1024)
    except urllib.error.HTTPError as exc:
        # 408, 429 and 5xx are the receiver's trouble and may pass; any other 4xx (a revoked
        # hook answers 404 or 410) and a refused redirect will fail the same way every time.
        retry = exc.code in (408, 429) or exc.code >= 500
        raise SendError(
            f"The webhook answered HTTP {exc.code}", retry=retry,
            retry_after=_retry_after(exc) if exc.code in (429, 503) else None,
        ) from exc
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        reason = getattr(exc, "reason", exc)
        raise SendError(f"Could not reach the webhook: {reason}", retry=True) from exc
    except http.client.HTTPException as exc:
        # A malformed or cut-off answer (BadStatusLine, IncompleteRead): not an OSError.
        raise SendError(f"The webhook's answer could not be read: {exc!r}", retry=True) from exc


def render(fmt: str, payload: dict, public_url: str | None) -> dict:
    link = None
    pipeline = payload.get("pipeline")
    if public_url and pipeline:
        link = f"{public_url.rstrip('/')}/pipelines/{pipeline['id']}"
    elif public_url and payload.get("api_key"):
        link = f"{public_url.rstrip('/')}/admin/api-keys"
    text = f"{payload['text']} {link}" if link else payload["text"]
    if fmt == "slack":
        return {"text": text}
    return {**payload, "text": text, **({"url": link} if link else {})}


def backoff_seconds(attempts: int) -> int:
    # 30 s doubling: eight attempts span about an hour.
    return 30 * 2 ** (attempts - 1)


_RETRY_AFTER_MAX_SECONDS = 3600


def deliver_due(session: Session, resolver, public_url: str | None, send=post, limit: int = 20) -> int:
    now = datetime.now(timezone.utc)
    # In order per channel and pipeline: a failure alert still in its backoff holds back the
    # recovery behind it, which would otherwise arrive first and leave the incident open.
    older = aliased(AlertDelivery)
    waiting_behind = sa.exists().where(
        older.status == "pending",
        older.channel_id == AlertDelivery.channel_id,
        older.pipeline_id == AlertDelivery.pipeline_id,
        sa.or_(
            older.created_at < AlertDelivery.created_at,
            sa.and_(older.created_at == AlertDelivery.created_at, older.id < AlertDelivery.id),
        ),
    )
    due = session.scalars(
        sa.select(AlertDelivery.id)
        .where(AlertDelivery.status == "pending", AlertDelivery.next_attempt_at <= now, ~waiting_behind)
        .order_by(AlertDelivery.next_attempt_at)
        .limit(limit)
    ).all()
    session.rollback()
    done = 0
    for delivery_id in due:
        # A lease, like a run claim: another scheduler replica's dispatcher skips it, and if
        # this process dies mid-send it is due again once the lease runs out.
        leased = session.execute(
            sa.update(AlertDelivery)
            .where(
                AlertDelivery.id == delivery_id, AlertDelivery.status == "pending",
                AlertDelivery.next_attempt_at <= now,
            )
            .values(next_attempt_at=now + timedelta(seconds=LEASE_SECONDS))
            .execution_options(synchronize_session=False)
        )
        session.commit()
        if leased.rowcount != 1:
            continue
        _deliver(session, delivery_id, resolver, public_url, send)
        done += 1
    return done


def _attempt(session: Session, d: AlertDelivery, resolver, public_url, send) -> None:
    channel = session.get(AlertChannel, d.channel_id) if d.channel_id else None
    if channel is None:
        raise SendError("The channel was deleted", retry=False)
    if not channel.enabled:
        raise SendError("The channel was turned off", retry=False)
    try:
        url = resolver.resolve(channel.url_secret_id.hex, channel.tenant_id)
    except PipelineConfigError as exc:
        raise SendError(str(exc), retry=False) from exc
    send(url, render(channel.format, d.payload, public_url))


def _deliver(session: Session, delivery_id, resolver, public_url, send) -> None:
    d = session.get(AlertDelivery, delivery_id)
    if d is None:
        return
    try:
        _attempt(session, d, resolver, public_url, send)
    except SendError as exc:
        error = exc
    except Exception as exc:
        # Anything unforeseen is still an attempt, counted and finally given up on. Escaping,
        # it left the delivery leased and retried every lease without end, and held up the
        # rest of the pass.
        log.exception("Alert %s to %s: unexpected error", delivery_id, d.channel_name)
        session.rollback()
        d = session.get(AlertDelivery, delivery_id)
        error = SendError(f"Unexpected error: {type(exc).__name__}: {exc}", retry=True)
    else:
        error = None
    if error is not None:
        d.attempts += 1
        d.last_error = str(error)
        if error.retry and d.attempts < MAX_ATTEMPTS:
            wait = backoff_seconds(d.attempts)
            if error.retry_after is not None:
                wait = max(wait, min(error.retry_after, _RETRY_AFTER_MAX_SECONDS))
                _pace_channel(session, d, wait)
            d.next_attempt_at = datetime.now(timezone.utc) + timedelta(seconds=wait)
            ALERTS_SENT.labels("retry").inc()
        else:
            d.status = "failed"
            ALERTS_SENT.labels("failed").inc()
        log.warning("Alert %s to %s: %s", d.event, d.channel_name, error)
    else:
        d.attempts += 1
        d.status = "sent"
        d.sent_at = datetime.now(timezone.utc)
        d.last_error = None
        ALERTS_SENT.labels("sent").inc()
    session.commit()


def _pace_channel(session: Session, d: AlertDelivery, wait: int) -> None:
    # The receiver said when to come back (a 429 or 503 with Retry-After). Every other
    # delivery queued for that channel waits too, without spending an attempt: sent anyway,
    # each would draw its own 429 and, in an outage that alerts many pipelines at once, use up
    # its attempts within the hour.
    until = datetime.now(timezone.utc) + timedelta(seconds=wait)
    session.execute(
        sa.update(AlertDelivery)
        .where(
            AlertDelivery.channel_id == d.channel_id, AlertDelivery.id != d.id,
            AlertDelivery.status == "pending", AlertDelivery.next_attempt_at < until,
        )
        .values(next_attempt_at=until)
        .execution_options(synchronize_session=False)
    )


class _NoSecretKey:
    def resolve(self, key: str, tenant_id) -> str:
        raise PipelineConfigError(
            "The scheduler has no DATAROUTE_SECRET_KEY, so it can't read the channel's URL"
        )


def channel_url_resolver(session: Session, fernet):
    # A channel's URL is always a row of `secrets` (never an environment reference). `fernet`
    # is secrets.build_fernet's, None when the scheduler has no DATAROUTE_SECRET_KEY.
    if fernet is None:
        return _NoSecretKey()
    from dataroute.secrets import DbSecretResolver

    return DbSecretResolver(session, fernet)


class AlertDispatcher:
    # Sends the outbox from its own thread and session, so a slow webhook never holds up a
    # scheduler tick. Every failure is logged and the loop goes on.
    def __init__(self, session_factory, resolver_for, public_url: str | None, poll_seconds: float = 5) -> None:
        self._session_factory = session_factory
        self._resolver_for = resolver_for
        self._public_url = public_url
        self._poll = poll_seconds
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._loop, name="alert-dispatcher", daemon=True)

    def start(self) -> None:
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        self._thread.join(SEND_TIMEOUT_SECONDS + 5)

    def _loop(self) -> None:
        while not self._stop.is_set():
            try:
                with self._session_factory() as session:
                    deliver_due(session, self._resolver_for(session), self._public_url)
            except Exception:
                log.exception("Alert dispatch failed")
            self._stop.wait(self._poll)
