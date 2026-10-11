import uuid

from fastapi import Depends, HTTPException, Request
from sqlalchemy.orm import Session

from dataroute.db.models.user import User
from dataroute.enums import UserRole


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


def require_admin(user: User = Depends(current_user)) -> User:
    # Gating is explicit per route, never inferred from the URL path.
    if user.role != UserRole.ADMIN:
        raise HTTPException(status_code=403, detail="Admin role required")
    return user
