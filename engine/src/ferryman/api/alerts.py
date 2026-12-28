import uuid
from datetime import datetime, timezone
from typing import cast

from cryptography.fernet import InvalidToken
from fastapi import HTTPException
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ferryman import alerts as engine
from ferryman.api.lookup import conflict, get_in_tenant
from ferryman.api.paging import DEFAULT_LIMIT, page
from ferryman.api.schemas import AlertChannelCreate, AlertChannelUpdate
from ferryman.db.models.alert import AlertChannel, AlertDelivery
from ferryman.db.models.pipeline import Pipeline
from ferryman.db.models.secret import Secret
from ferryman.db.session import storable
from ferryman.errors import SendError
from ferryman.secrets import Keys


def _channel(db: Session, tenant_id: uuid.UUID, channel_id: uuid.UUID) -> AlertChannel:
    return get_in_tenant(db, AlertChannel, channel_id, tenant_id, "Alert channel")


def _checked_host(url: str) -> str:
    # The same rule the dispatcher applies before every send, so a URL that could never be
    # sent is refused when it is entered.
    try:
        return engine.check_url(url)
    except SendError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


def _store_url(db: Session, fernet: Keys, tenant_id: uuid.UUID, name: str, url: str) -> Secret:
    secret = Secret(tenant_id=tenant_id, name=f"alert:{name}", ciphertext=fernet.encrypt(url.encode()))
    db.add(secret)
    db.flush()
    return secret


def _commit_unique(db: Session) -> None:
    with conflict(db, "An alert channel with that name already exists"):
        db.commit()


def list_channels(db: Session, tenant_id: uuid.UUID) -> list[AlertChannel]:
    return list(db.scalars(select(AlertChannel).where(AlertChannel.tenant_id == tenant_id).order_by(AlertChannel.name)))


def create_channel(db: Session, fernet: Keys, tenant_id: uuid.UUID, body: AlertChannelCreate) -> AlertChannel:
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


def update_channel(
    db: Session, fernet: Keys, tenant_id: uuid.UUID, channel_id: uuid.UUID, body: AlertChannelUpdate
) -> AlertChannel:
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


def delete_channel(db: Session, tenant_id: uuid.UUID, channel_id: uuid.UUID) -> str:
    channel = _channel(db, tenant_id, channel_id)
    name, secret_id = channel.name, channel.url_secret_id
    db.delete(channel)
    db.flush()
    db.delete(db.get(Secret, secret_id))
    db.commit()
    return name


def send_test(db: Session, fernet: Keys, tenant_id: uuid.UUID, channel_id: uuid.UUID) -> dict:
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
        url = fernet.decrypt(cast(Secret, db.get(Secret, channel.url_secret_id)).ciphertext).decode()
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
            last_error=storable(error) if error else None,
            sent_at=None if error else now,
        )
    )
    db.commit()
    return {"ok": error is None, "error": error}


def list_deliveries(
    db: Session, tenant_id: uuid.UUID, limit: int = DEFAULT_LIMIT, offset: int = 0, status: str | None = None
) -> dict:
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
