from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from fastapi.responses import RedirectResponse
from sqlalchemy.orm import Session

from ferryman.api import audit, principal, sso
from ferryman.api import auth as svc
from ferryman.api.deps import current_user, get_session
from ferryman.api.schemas import LoginRequest, MeOut, MeUpdate, OwnPasswordChange, SignInMethods
from ferryman.errors import SsoRefused

router = APIRouter()


@router.post("/auth/login", response_model=MeOut)
def login(body: LoginRequest, request: Request, db: Session = Depends(get_session)):
    client_host = request.client.host if request.client else ""
    user = svc.authenticate(db, request.app.state.login_throttle, client_host, body, request.app.state.password_emails)
    _sign_in(request, db, user, "password")
    return svc.me(db, user)


def _sign_in(request: Request, db: Session, user, method: str) -> None:
    request.session.clear()
    request.session["user_id"] = str(user.id)
    request.session["session_version"] = user.session_version
    audit.record(db, principal.of_user(db, user), "auth.login", "user", user.id, user.email, {"method": method})


@router.get("/auth/methods", response_model=SignInMethods)
def sign_in_methods(request: Request):
    return sso.methods(request.app.state.sso, request.app.state.password_emails)


def _provider(request: Request) -> sso.Provider:
    provider = request.app.state.sso
    if provider is None:
        raise HTTPException(status_code=404, detail="Single sign-on is not set up")
    return provider


# Both are plain navigations, so both answer with a redirect, a refusal included: the browser
# is sent on to the provider, or back to the web app with a code its sign-in page explains.
@router.get("/auth/sso/start")
def sso_start(request: Request, next: Annotated[str | None, Query(max_length=2048)] = None) -> Response:
    provider = _provider(request)
    try:
        return RedirectResponse(sso.begin(provider, request.session, next), status_code=303)
    except SsoRefused as exc:
        return RedirectResponse(sso.refused(provider, exc), status_code=303)


@router.get("/auth/sso/callback")
def sso_callback(
    request: Request,
    code: Annotated[str | None, Query(max_length=4096)] = None,
    state: Annotated[str | None, Query(max_length=512)] = None,
    error: Annotated[str | None, Query(max_length=512)] = None,
    db: Session = Depends(get_session),
) -> Response:
    provider = _provider(request)
    try:
        user, path = sso.finish(db, provider, request.session, code=code, state=state, error=error)
    except SsoRefused as exc:
        return RedirectResponse(sso.refused(provider, exc), status_code=303)
    _sign_in(request, db, user, "sso")
    return RedirectResponse(sso.landing(provider, path), status_code=303)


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


@router.patch("/me", response_model=MeOut)
def update_me(body: MeUpdate, user=Depends(current_user), db: Session = Depends(get_session)):
    # A display preference of the account's own: not audited.
    if body.account_id is not None and body.account_id != user.id:
        raise HTTPException(status_code=409, detail="This session is now another account's. Reload the page.")
    if body.theme is not None:
        svc.set_theme(db, user, body.theme, body.if_unset)
    if body.background is not None:
        svc.set_background(db, user, body.background)
    return svc.me(db, user)


@router.put("/me/password", status_code=204)
def change_password(
    body: OwnPasswordChange, request: Request, user=Depends(current_user), db: Session = Depends(get_session)
) -> Response:
    client_host = request.client.host if request.client else ""
    svc.change_password(db, request.app.state.login_throttle, client_host, user, body)
    # Every session ends, this one too: a new cookie for it would race the requests still
    # carrying the old one, whose late answers could put the old cookie back.
    request.session.clear()
    audit.record(db, principal.of_user(db, user), "user.update", "user", user.id, user.email, {"fields": ["password"]})
    return Response(status_code=204)
