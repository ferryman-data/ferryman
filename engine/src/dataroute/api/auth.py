from fastapi import HTTPException
from sqlalchemy import select

from dataroute.api import roles
from dataroute.api.security import DUMMY_HASH, verify_password
from dataroute.db.models.tenant import Tenant
from dataroute.db.models.user import User


def authenticate(session, throttle, client_host: str, payload) -> User:
    key = (client_host, payload.email.lower())
    retry_after = throttle.retry_after(key)
    if retry_after is not None:
        raise HTTPException(
            status_code=429,
            detail="Too many failed sign-in attempts. Try again later.",
            headers={"Retry-After": str(retry_after)},
        )
    user = session.scalar(select(User).where(User.email == payload.email))
    # An unknown email still pays for a hash check, or its speed tells which emails exist.
    valid = verify_password(user.password_hash if user else DUMMY_HASH, payload.password)
    if user is None or not valid:
        throttle.record_failure(key)
        raise HTTPException(status_code=401, detail="Invalid email or password")
    throttle.reset(key)
    return user


def end_sessions(session, user: User) -> None:
    # Cookies are signed, not stored, so clearing one would leave any copy of it valid until
    # it expires; bumping the version invalidates every session the user holds.
    user.session_version += 1
    session.commit()


def me(session, user: User) -> dict:
    tenant = session.get(Tenant, user.tenant_id)
    return {
        "id": user.id,
        "email": user.email,
        "tenant_id": user.tenant_id,
        "role": str(user.role),
        "role_name": roles.role_name(session, user),
        "tenant_name": tenant.name,
        "permissions": sorted(roles.permissions_of(session, user)),
    }
