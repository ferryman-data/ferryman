from fastapi import APIRouter, Depends, Response

from dataroute.api import alerts as svc, audit
from dataroute.api.deps import get_fernet, get_session, require
from dataroute.api.schemas import (
    AlertChannelCreate, AlertChannelOut, AlertChannelUpdate, AlertDeliveryPage, AlertTestOut,
)

router = APIRouter()


@router.get("/alerts/channels", response_model=list[AlertChannelOut])
def list_channels(user=Depends(require("alerts:view")), db=Depends(get_session)):
    return svc.list_channels(db, user.tenant_id)


@router.post("/alerts/channels", response_model=AlertChannelOut, status_code=201)
def create_channel(
    body: AlertChannelCreate,
    user=Depends(require("alerts:create")),
    db=Depends(get_session),
    fernet=Depends(get_fernet),
):
    channel = svc.create_channel(db, fernet, user.tenant_id, body)
    out = AlertChannelOut.model_validate(channel)
    audit.record(db, user, "alert_channel.create", "alert_channel", out.id, out.name)
    return out


@router.patch("/alerts/channels/{channel_id}", response_model=AlertChannelOut)
def update_channel(
    channel_id: str,
    body: AlertChannelUpdate,
    user=Depends(require("alerts:update")),
    db=Depends(get_session),
    fernet=Depends(get_fernet),
):
    channel = svc.update_channel(db, fernet, user.tenant_id, channel_id, body)
    out = AlertChannelOut.model_validate(channel)
    audit.record(db, user, "alert_channel.update", "alert_channel", out.id, out.name, audit.changed_fields(body))
    return out


@router.delete("/alerts/channels/{channel_id}", status_code=204)
def delete_channel(channel_id: str, user=Depends(require("alerts:delete")), db=Depends(get_session)):
    name = svc.delete_channel(db, user.tenant_id, channel_id)
    audit.record(db, user, "alert_channel.delete", "alert_channel", channel_id, name)
    return Response(status_code=204)


@router.post("/alerts/channels/{channel_id}/test", response_model=AlertTestOut)
def send_test(
    channel_id: str,
    user=Depends(require("alerts:update")),
    db=Depends(get_session),
    fernet=Depends(get_fernet),
):
    return svc.send_test(db, fernet, user.tenant_id, channel_id)


@router.get("/alerts/deliveries", response_model=AlertDeliveryPage)
def list_deliveries(
    limit: int = 50, offset: int = 0, user=Depends(require("alerts:view")), db=Depends(get_session)
):
    return svc.list_deliveries(db, user.tenant_id, limit, offset)
