import uuid

from fastapi import Depends, HTTPException, Request
from sqlalchemy.orm import Session

from dataroute.db.models.user import User
from dataroute.api.roles import permissions_of
from dataroute.permissions import ALL_PERMISSIONS


def get_fernet(request: Request):
    fernet = request.app.state.fernet
    if fernet is None:
        raise HTTPException(
            status_code=500, detail="Secret store not configured (set DATAROUTE_SECRET_KEY)"
        )
    return fernet


def get_session(request: Request) -> Session:
    factory = request.app.state.session_factory
    db = factory()
    try:
        yield db
    finally:
        db.close()


def current_user(request: Request, db: Session = Depends(get_session)) -> User:
    # Mechanism-agnostic: reads the session set by whatever login route ran (local now,
    # OAuth/SSO later). tenant_id is taken from the user, never the client.
    user_id = request.session.get("user_id")
    if not user_id:
        raise HTTPException(status_code=401, detail="Not authenticated")
    user = db.get(User, uuid.UUID(user_id))
    if user is None or request.session.get("session_version") != user.session_version:
        request.session.clear()
        raise HTTPException(status_code=401, detail="Not authenticated")
    return user


def require(*permissions: str):
    # Gating is explicit per route, never inferred from the URL path or a role name. The
    # permissions are kept on the dependency so tests/api/test_route_permissions.py can read
    # them back off every route.
    needed = frozenset(permissions)
    unknown = needed - ALL_PERMISSIONS
    if unknown or not needed:
        raise ValueError(f"unknown or empty permission set: {sorted(unknown)}")

    def dependency(user: User = Depends(current_user), db: Session = Depends(get_session)) -> User:
        missing = needed - permissions_of(db, user)
        if missing:
            raise HTTPException(
                status_code=403, detail=f"Missing permission: {', '.join(sorted(missing))}"
            )
        return user

    dependency.permissions = needed
    return dependency
