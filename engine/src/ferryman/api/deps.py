import uuid
from collections.abc import Iterator

from fastapi import Depends, HTTPException, Request
from sqlalchemy.orm import Session

from ferryman.api import api_keys, principal
from ferryman.api.principal import Principal
from ferryman.db.models.user import User
from ferryman.permissions import ALL_PERMISSIONS
from ferryman.secrets import Keys


def get_fernet(request: Request) -> Keys:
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


def _session_user(request: Request, db: Session) -> User:
    # Mechanism-agnostic: reads the session set by whatever login route ran (password or single
    # sign-on). The tenant is the user's own, never the client's word.
    user_id = request.session.get("user_id")
    if not user_id:
        raise HTTPException(status_code=401, detail="Not authenticated")
    user = db.get(User, uuid.UUID(user_id))
    if user is None or request.session.get("session_version") != user.session_version:
        request.session.clear()
        raise HTTPException(status_code=401, detail="Not authenticated")
    return user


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
    return principal.of_user(db, _session_user(request, db))


def current_user(request: Request, db: Session = Depends(get_session)) -> User:
    # Routes about the signed-in person's own account (/me, their password). An API key has no
    # profile.
    if api_keys.presented_key(request.headers.get("authorization")) is not None:
        raise HTTPException(status_code=403, detail="API keys have no profile; this needs a signed-in user")
    return _session_user(request, db)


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
