import uuid
from typing import Literal

from fastapi import APIRouter, Depends, Response

from ferryman.api import alerts as svc
from ferryman.api import audit
from ferryman.api.deps import get_fernet, get_session, require
from ferryman.api.paging import DEFAULT_LIMIT
from ferryman.api.schemas import (
    AlertChannelCreate,
    AlertChannelOut,
    AlertChannelUpdate,
    AlertDeliveryPage,
    AlertTestOut,
)

router = APIRouter()


@router.get("/alerts/channels", response_model=list[AlertChannelOut])
def list_channels(actor=Depends(require("alerts:view")), db=Depends(get_session)):
    return svc.list_channels(db, actor.tenant_id)


@router.post("/alerts/channels", response_model=AlertChannelOut, status_code=201)
def create_channel(
    body: AlertChannelCreate,
    actor=Depends(require("alerts:create")),
    db=Depends(get_session),
    fernet=Depends(get_fernet),
):
    channel = svc.create_channel(db, fernet, actor.tenant_id, body)
    out = AlertChannelOut.model_validate(channel)
    audit.record(db, actor, "alert_channel.create", "alert_channel", out.id, out.name)
    return out


@router.patch("/alerts/channels/{channel_id}", response_model=AlertChannelOut)
def update_channel(
    channel_id: uuid.UUID,
    body: AlertChannelUpdate,
    actor=Depends(require("alerts:update")),
    db=Depends(get_session),
    fernet=Depends(get_fernet),
):
    channel = svc.update_channel(db, fernet, actor.tenant_id, channel_id, body)
    out = AlertChannelOut.model_validate(channel)
    audit.record(db, actor, "alert_channel.update", "alert_channel", out.id, out.name, audit.changed_fields(body))
    return out


@router.delete("/alerts/channels/{channel_id}", status_code=204)
def delete_channel(channel_id: uuid.UUID, actor=Depends(require("alerts:delete")), db=Depends(get_session)):
    name = svc.delete_channel(db, actor.tenant_id, channel_id)
    audit.record(db, actor, "alert_channel.delete", "alert_channel", channel_id, name)
    return Response(status_code=204)


@router.post("/alerts/channels/{channel_id}/test", response_model=AlertTestOut)
def send_test(
    channel_id: uuid.UUID,
    actor=Depends(require("alerts:update")),
    db=Depends(get_session),
    fernet=Depends(get_fernet),
):
    return svc.send_test(db, fernet, actor.tenant_id, channel_id)


@router.get("/alerts/deliveries", response_model=AlertDeliveryPage)
def list_deliveries(
    limit: int = DEFAULT_LIMIT,
    offset: int = 0,
    status: Literal["pending", "sent", "failed"] | None = None,
    actor=Depends(require("alerts:view")),
    db=Depends(get_session),
):
    return svc.list_deliveries(db, actor.tenant_id, limit, offset, status)
