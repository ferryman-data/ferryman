from typing import cast

from fastapi import HTTPException
from sqlalchemy import select, update
from sqlalchemy.orm import Session

from ferryman import VERSION
from ferryman.api import roles
from ferryman.api.schemas import LoginRequest, OwnPasswordChange
from ferryman.api.security import DUMMY_HASH, hash_password, verify_password
from ferryman.api.throttle import caller_network
from ferryman.db.models.tenant import Tenant
from ferryman.db.models.user import User
from ferryman.db.session import rows_changed
from ferryman.enums import Background, Theme


def authenticate(
    db: Session, throttle, client_host: str, payload: LoginRequest, password_emails: frozenset[str] | None = None
) -> User:
    key = (caller_network(client_host), payload.email)
    attempt = object()
    retry_after = throttle.take(key, attempt)
    if retry_after is not None:
        raise HTTPException(
            status_code=429,
            detail="Too many failed sign-in attempts. Try again later.",
            headers={"Retry-After": str(retry_after)},
        )
    try:
        user = db.scalar(select(User).where(User.email == payload.email))
    except Exception:
        throttle.give_back(key, attempt)
        raise
    # Password sign-in kept for a few accounts only (password_sign_in_emails): anyone else is
    # answered as an unknown email is, at the same cost, so the answer names no kept account.
    if password_emails is not None and payload.email not in password_emails:
        user = None
    # An unknown email still pays for a hash check, or its speed tells which emails exist.
    valid = verify_password(user.password_hash if user else DUMMY_HASH, payload.password)
    if user is None or not valid:
        raise HTTPException(status_code=401, detail="Invalid email or password")
    throttle.reset(key)
    return user


def change_password(db: Session, throttle, client_host: str, user: User, payload: OwnPasswordChange) -> None:
    # The sign-in limit's own key: a wrong current password is a password guess too.
    key = (caller_network(client_host), user.email)
    retry_after = throttle.take(key)
    if retry_after is not None:
        raise HTTPException(
            status_code=429,
            detail="Too many failed attempts. Try again later.",
            headers={"Retry-After": str(retry_after)},
        )
    # 400, not 401: the session is fine, and the SPA signs out on any 401 but sign-in's.
    if not verify_password(user.password_hash, payload.current_password):
        raise HTTPException(status_code=400, detail="Your current password is incorrect")
    throttle.reset(key)
    # Guarded on the hash and version just checked: a reset landing meanwhile (an admin locking
    # out a leaked password) must not be overwritten by whoever knew the old one.
    changed = rows_changed(
        db.execute(
            update(User)
            .where(
                User.id == user.id,
                User.password_hash == user.password_hash,
                User.session_version == user.session_version,
            )
            .values(password_hash=hash_password(payload.new_password), session_version=user.session_version + 1)
            .execution_options(synchronize_session=False)
        )
    )
    if changed != 1:
        db.rollback()
        raise HTTPException(status_code=409, detail="Your password was changed meanwhile; sign in again")
    db.commit()


def end_sessions(db: Session, user: User) -> None:
    # Cookies are signed, not stored, so clearing one would leave any copy of it valid until
    # it expires; bumping the version invalidates every session the user holds.
    user.session_version += 1
    db.commit()


def set_preferences(
    db: Session, user: User, theme: Theme | None, background: Background | None, if_unset: bool
) -> None:
    # One transaction for what one request asks: a theme and a background sent together are
    # both kept or neither, and never one request's theme beside another's background.
    if theme is not None:
        # if_unset is decided by the database, not by the row as this request read it: two
        # browsers that both read no theme must not let the later one replace what the first
        # has set since.
        wanted = [User.id == user.id]
        if if_unset:
            wanted.append(User.theme.is_(None))
        db.execute(update(User).where(*wanted).values(theme=theme.value).execution_options(synchronize_session=False))
    if background is not None:
        db.execute(
            update(User)
            .where(User.id == user.id)
            .values(background=background.value)
            .execution_options(synchronize_session=False)
        )
    db.commit()
    db.refresh(user)


def me(db: Session, user: User) -> dict:
    tenant = cast(Tenant, db.get(Tenant, user.tenant_id))
    return {
        "id": user.id,
        "email": user.email,
        "tenant_id": user.tenant_id,
        "role": str(user.role),
        "role_name": roles.role_name(db, user),
        "tenant_name": tenant.name,
        "permissions": sorted(roles.permissions_of(db, user)),
        "theme": user.theme,
        "background": user.background,
        "version": VERSION,
    }
