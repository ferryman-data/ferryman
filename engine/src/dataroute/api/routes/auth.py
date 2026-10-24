from fastapi import APIRouter, Depends, HTTPException, Request, Response
from sqlalchemy.orm import Session

from dataroute.api import audit, auth as svc, principal
from dataroute.api.deps import current_user, get_session
from dataroute.api.schemas import LoginRequest, MeOut

router = APIRouter()


@router.post("/auth/login", response_model=MeOut)
def login(body: LoginRequest, request: Request, db: Session = Depends(get_session)):
    client_host = request.client.host if request.client else ""
    user = svc.authenticate(db, request.app.state.login_throttle, client_host, body)
    request.session.clear()
    request.session["user_id"] = str(user.id)
    request.session["session_version"] = user.session_version
    audit.record(db, principal.of_user(db, user), "auth.login", "user", user.id, user.email)
    return svc.me(db, user)


@router.post("/auth/logout", status_code=204)
def logout(request: Request, db: Session = Depends(get_session)) -> Response:
    try:
        user = current_user(request, db)
    except HTTPException:
        user = None
    if user is not None:
        svc.end_sessions(db, user)
    request.session.clear()
    return Response(status_code=204)


@router.get("/me", response_model=MeOut)
def me(user=Depends(current_user), db: Session = Depends(get_session)):
    return svc.me(db, user)
