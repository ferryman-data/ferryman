from typing import Literal

from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from ferryman.api import flow as svc
from ferryman.api.deps import get_session, require
from ferryman.api.principal import Principal
from ferryman.api.schemas import DataFlowOut

router = APIRouter()


@router.get("/flow", response_model=DataFlowOut)
def data_flow(
    window: Literal["24h", "7d", "30d"] = "24h",
    actor: Principal = Depends(require("pipelines:view", "runs:view")),
    db: Session = Depends(get_session),
):
    return svc.data_flow(db, actor.tenant_id, window)
