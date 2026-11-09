from typing import Literal

from fastapi import APIRouter, Depends

from dataroute.api import flow as svc
from dataroute.api.deps import get_session, require
from dataroute.api.schemas import DataFlowOut

router = APIRouter()


@router.get("/flow", response_model=DataFlowOut)
def data_flow(
    window: Literal["24h", "7d", "30d"] = "24h",
    actor=Depends(require("pipelines:view", "runs:view")),
    db=Depends(get_session),
):
    return svc.data_flow(db, actor.tenant_id, window)
