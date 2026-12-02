import uuid

from fastapi import APIRouter, Depends, Response
from sqlalchemy.orm import Session

from ferryman.api import audit
from ferryman.api import teams as svc
from ferryman.api.deps import get_session, require
from ferryman.api.principal import Principal
from ferryman.api.schemas import TeamCreate, TeamOut, TeamUpdate

router = APIRouter()


@router.get("/teams", response_model=list[TeamOut])
def list_teams(actor: Principal = Depends(require("teams:view")), db: Session = Depends(get_session)):
    return svc.list_teams(db, actor.tenant_id)


@router.post("/teams", response_model=TeamOut, status_code=201)
def create_team(
    body: TeamCreate, actor: Principal = Depends(require("teams:create")), db: Session = Depends(get_session)
):
    out = svc.create_team(db, actor, body)
    audit.record(db, actor, "team.create", "team", out["id"], out["name"], {"members": _emails(out)})
    return out


@router.get("/teams/{team_id}", response_model=TeamOut)
def get_team(team_id: uuid.UUID, actor: Principal = Depends(require("teams:view")), db: Session = Depends(get_session)):
    return svc.get_team(db, actor.tenant_id, team_id)


@router.patch("/teams/{team_id}", response_model=TeamOut)
def update_team(
    team_id: uuid.UUID,
    body: TeamUpdate,
    actor: Principal = Depends(require("teams:update")),
    db: Session = Depends(get_session),
):
    before, out = svc.update_team(db, actor, team_id, body)
    detail = audit.changed_fields(body)
    was, now = set(_emails(before)), set(_emails(out))
    if was != now:
        detail = {**detail, "added": sorted(now - was), "removed": sorted(was - now)}
    audit.record(db, actor, "team.update", "team", out["id"], out["name"], detail)
    return out


@router.delete("/teams/{team_id}", status_code=204)
def delete_team(
    team_id: uuid.UUID, actor: Principal = Depends(require("teams:delete")), db: Session = Depends(get_session)
):
    before = svc.get_team(db, actor.tenant_id, team_id)
    svc.delete_team(db, actor, team_id)
    audit.record(db, actor, "team.delete", "team", team_id, before["name"])
    return Response(status_code=204)


def _emails(team: dict) -> list[str]:
    return [m["email"] for m in team["members"]]
