from datetime import datetime, timezone

from cryptography.fernet import InvalidToken
from fastapi import HTTPException
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError

from ferryman import alerts as engine
from ferryman.api.paging import DEFAULT_LIMIT, page
from ferryman.db.models.alert import AlertChannel, AlertDelivery
from ferryman.db.models.pipeline import Pipeline
from ferryman.db.models.secret import Secret
from ferryman.errors import SendError


def _channel(db, tenant_id, channel_id) -> AlertChannel:
    channel = db.get(AlertChannel, channel_id)
    if channel is None or channel.tenant_id != tenant_id:
        raise HTTPException(status_code=404, detail="Alert channel not found")
    return channel


def _checked_host(url: str) -> str:
    # The same rule the dispatcher applies before every send, so a URL that could never be
    # sent is refused when it is entered.
    try:
        return engine.check_url(url)
    except SendError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


def _store_url(db, fernet, tenant_id, name: str, url: str) -> Secret:
    secret = Secret(tenant_id=tenant_id, name=f"alert:{name}", ciphertext=fernet.encrypt(url.encode()))
    db.add(secret)
    db.flush()
    return secret


def _commit_unique(db) -> None:
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        raise HTTPException(status_code=409, detail="An alert channel with that name already exists")


def list_channels(db, tenant_id) -> list[AlertChannel]:
    return db.scalars(select(AlertChannel).where(AlertChannel.tenant_id == tenant_id).order_by(AlertChannel.name)).all()


def create_channel(db, fernet, tenant_id, body) -> AlertChannel:
    host = _checked_host(body.url)
    secret = _store_url(db, fernet, tenant_id, body.name, body.url)
    channel = AlertChannel(
        tenant_id=tenant_id,
        name=body.name,
        url_secret_id=secret.id,
        url_host=host,
        format=body.format,
        enabled=body.enabled,
    )
    db.add(channel)
    _commit_unique(db)
    return channel


def update_channel(db, fernet, tenant_id, channel_id, body) -> AlertChannel:
    channel = _channel(db, tenant_id, channel_id)
    patch = body.model_dump(exclude_unset=True)
    if patch.get("url") is not None:
        host = _checked_host(patch["url"])
        old = channel.url_secret_id
        channel.url_secret_id = _store_url(db, fernet, tenant_id, channel.name, patch["url"]).id
        channel.url_host = host
        db.flush()
        db.delete(db.get(Secret, old))
    if patch.get("name") is not None:
        channel.name = patch["name"]
    if patch.get("format") is not None:
        channel.format = patch["format"]
    if patch.get("enabled") is not None:
        channel.enabled = patch["enabled"]
    _commit_unique(db)
    return channel


def delete_channel(db, tenant_id, channel_id) -> str:
    channel = _channel(db, tenant_id, channel_id)
    name, secret_id = channel.name, channel.url_secret_id
    db.delete(channel)
    db.flush()
    db.delete(db.get(Secret, secret_id))
    db.commit()
    return name


def send_test(db, fernet, tenant_id, channel_id) -> dict:
    # Sent now, from the API, so the answer is on screen; recorded with the other alerts.
    channel = _channel(db, tenant_id, channel_id)
    if not channel.enabled:
        # A turned-off channel sends nothing, a test included: the SPA disables its test button.
        raise HTTPException(status_code=409, detail="This channel is turned off; turn it on to send a test alert")
    payload = {
        "event": engine.TEST,
        "text": f"Ferryman: test alert for the channel {channel.name}.",
        "pipeline": None,
        "occurred_at": datetime.now(timezone.utc).isoformat(),
    }
    error = None
    try:
        url = fernet.decrypt(db.get(Secret, channel.url_secret_id).ciphertext).decode()
        engine.post(url, engine.render(channel.format, payload, None))
    except InvalidToken:
        # FERRYMAN_SECRET_KEY changed since the URL was stored: it has to be entered again.
        error = "The stored URL can't be decrypted with any key in FERRYMAN_SECRET_KEY; change the URL"
    except SendError as exc:
        error = str(exc)
    now = datetime.now(timezone.utc)
    db.add(
        AlertDelivery(
            tenant_id=tenant_id,
            channel_id=channel.id,
            channel_name=channel.name,
            event=engine.TEST,
            payload=payload,
            status="failed" if error else "sent",
            attempts=1,
            next_attempt_at=now,
            last_error=error,
            sent_at=None if error else now,
        )
    )
    db.commit()
    return {"ok": error is None, "error": error}


def list_deliveries(db, tenant_id, limit=DEFAULT_LIMIT, offset=0, status=None) -> dict:
    limit, offset = page(limit, offset)
    scope = [AlertDelivery.tenant_id == tenant_id]
    if status is not None:
        scope.append(AlertDelivery.status == status)
    total = db.scalar(select(func.count()).select_from(AlertDelivery).where(*scope))
    rows = db.scalars(
        select(AlertDelivery)
        .where(*scope)
        .order_by(AlertDelivery.created_at.desc(), AlertDelivery.id.desc())
        .limit(limit)
        .offset(offset)
    ).all()
    named = {d.pipeline_id for d in rows if d.pipeline_id is not None}
    existing = (
        set(db.scalars(select(Pipeline.id).where(Pipeline.tenant_id == tenant_id, Pipeline.id.in_(named))))
        if named
        else set()
    )
    return {
        "items": [
            {
                "id": d.id,
                "channel_id": d.channel_id,
                "channel_name": d.channel_name,
                "pipeline_id": d.pipeline_id,
                "pipeline_name": d.pipeline_name,
                "pipeline_exists": d.pipeline_id in existing,
                "event": d.event,
                "text": d.payload.get("text", ""),
                "status": d.status,
                "attempts": d.attempts,
                "last_error": d.last_error,
                "created_at": d.created_at,
                "sent_at": d.sent_at,
            }
            for d in rows
        ],
        "total": total,
    }
