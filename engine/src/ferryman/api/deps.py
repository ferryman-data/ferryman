import uuid
from collections.abc import Iterator

from fastapi import Depends, HTTPException, Request
from sqlalchemy.orm import Session

from ferryman.api import api_keys, principal
from ferryman.api.membership import Member, member_of
from ferryman.api.principal import Principal
from ferryman.db.models.user import User
from ferryman.permissions import ALL_PERMISSIONS


def get_fernet(request: Request):
    fernet = request.app.state.fernet
    if fernet is None:
        raise HTTPException(status_code=500, detail="Secret store not configured (set FERRYMAN_SECRET_KEY)")
    return fernet


def get_session(request: Request) -> Iterator[Session]:
    factory = request.app.state.session_factory
    db = factory()
    try:
        yield db
    finally:
        db.close()


TENANT_KEY = "tenant_id"
ORGANIZATION_HEADER = "X-Ferryman-Organization"


def _session_account(request: Request, db: Session) -> User:
    # Mechanism-agnostic: reads the session set by whatever login route ran (password or single
    # sign-on).
    user_id = request.session.get("user_id")
    if not user_id:
        raise HTTPException(status_code=401, detail="Not authenticated")
    user = db.get(User, uuid.UUID(user_id))
    if user is None or request.session.get("session_version") != user.session_version:
        request.session.clear()
        raise HTTPException(status_code=401, detail="Not authenticated")
    return user


def session_member(request: Request, db: Session, user: User) -> Member | None:
    # The organization a request is in is the one its session chose (POST /auth/organization, or
    # sign-in itself for someone with only one), and counts only while the user is a member of
    # it, read here on every request. Never a tenant id from a body, a path or a header.
    chosen = request.session.get(TENANT_KEY)
    if not chosen:
        return None
    return member_of(db, user, uuid.UUID(chosen))


def _session_member(request: Request, db: Session) -> Member:
    user = _session_account(request, db)
    member = session_member(request, db, user)
    if member is None:
        # Removed from the organization mid-session, or none chosen yet: nothing to act in.
        if request.session.get(TENANT_KEY):
            request.session.clear()
        raise HTTPException(status_code=401, detail="Not authenticated")
    return member


def current_principal(request: Request, db: Session = Depends(get_session)) -> Principal:
    # A request that presents a key is judged by the key alone: the cookie is ignored, so a
    # bad key never falls back to whoever is signed in in that browser.
    token = api_keys.presented_key(request.headers.get("authorization"))
    if token is not None:
        return api_keys.authenticate(
            db,
            token,
            request.app.state.key_rate_limit,
            client_host=request.client.host if request.client else None,
        )
    member = _session_member(request, db)
    # The web app says which organization its page shows. A browser has one session: another tab
    # that switched, or an answer from before a switch that put the old cookie back, leaves a
    # page showing one organization while its requests act in another. The header never chooses
    # the organization; one that differs from the session's only refuses the request.
    expected = request.headers.get(ORGANIZATION_HEADER)
    if expected is not None and expected != str(member.tenant_id):
        raise HTTPException(
            status_code=409,
            detail="This browser is now in another organization. The page is catching up; try again.",
            headers={ORGANIZATION_HEADER: str(member.tenant_id)},
        )
    return principal.of_user(db, member)


def current_user(request: Request, db: Session = Depends(get_session)) -> User:
    # Routes about the signed-in person's own account (/me, their password, which organization
    # they are in), whether or not they have chosen one. An API key has no profile.
    if api_keys.presented_key(request.headers.get("authorization")) is not None:
        raise HTTPException(status_code=403, detail="API keys have no profile; this needs a signed-in user")
    return _session_account(request, db)


def require(*permissions: str):
    # Gating is explicit per route, never inferred from the URL path or a role name. The
    # permissions are kept on the dependency so tests/api/test_route_permissions.py can read
    # them back off every route.
    needed = frozenset(permissions)
    unknown = needed - ALL_PERMISSIONS
    if unknown or not needed:
        raise ValueError(f"unknown or empty permission set: {sorted(unknown)}")

    def dependency(actor: Principal = Depends(current_principal)) -> Principal:
        missing = needed - actor.permissions
        if missing:
            raise HTTPException(status_code=403, detail=f"Missing permission: {', '.join(sorted(missing))}")
        return actor

    dependency.permissions = needed  # type: ignore[attr-defined]
    return dependency
