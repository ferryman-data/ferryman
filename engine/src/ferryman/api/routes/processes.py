from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from ferryman.api import processes as svc
from ferryman.api.deps import get_session, require
from ferryman.api.principal import Principal
from ferryman.api.schemas import ProcessesOut, QueueWaitOut

router = APIRouter()


@router.get("/processes", response_model=ProcessesOut)
def list_processes(
    actor: Principal = Depends(require("processes:view")),
    db: Session = Depends(get_session),
):
    return svc.list_processes(db, actor.tenant_id)


@router.get("/processes/queue-wait", response_model=QueueWaitOut)
def queue_wait(
    actor: Principal = Depends(require("processes:view")),
    db: Session = Depends(get_session),
):
    return svc.queue_wait(db, actor.tenant_id)
