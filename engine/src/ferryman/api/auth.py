from fastapi import HTTPException
from sqlalchemy import select, update

from ferryman import VERSION
from ferryman.api import roles
from ferryman.api.membership import Member, organizations_of
from ferryman.api.security import DUMMY_HASH, hash_password, verify_password
from ferryman.db.models.tenant import Tenant
from ferryman.db.models.user import User
from ferryman.enums import Theme


def authenticate(session, throttle, client_host: str, payload, password_emails: frozenset[str] | None = None) -> User:
    key = (client_host, payload.email)
    retry_after = throttle.take(key)
    if retry_after is not None:
        raise HTTPException(
            status_code=429,
            detail="Too many failed sign-in attempts. Try again later.",
            headers={"Retry-After": str(retry_after)},
        )
    user = session.scalar(select(User).where(User.email == payload.email))
    # Password sign-in kept for a few accounts only (password_sign_in_emails): anyone else is
    # answered as an unknown email is, at the same cost, so the answer names no kept account.
    if password_emails is not None and payload.email not in password_emails:
        user = None
    # An account in no organization has nowhere to sign in to, and is answered the same way.
    if user is not None and not organizations_of(session, user.id):
        user = None
    # An unknown email still pays for a hash check, or its speed tells which emails exist.
    valid = verify_password(user.password_hash if user else DUMMY_HASH, payload.password)
    if user is None or not valid:
        raise HTTPException(status_code=401, detail="Invalid email or password")
    throttle.reset(key)
    return user


def change_password(session, throttle, client_host: str, user: User, payload) -> None:
    # The sign-in limit's own key: a wrong current password is a password guess too.
    key = (client_host, user.email)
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
    changed = session.execute(
        update(User)
        .where(
            User.id == user.id, User.password_hash == user.password_hash, User.session_version == user.session_version
        )
        .values(password_hash=hash_password(payload.new_password), session_version=user.session_version + 1)
        .execution_options(synchronize_session=False)
    ).rowcount
    if changed != 1:
        session.rollback()
        raise HTTPException(status_code=409, detail="Your password was changed meanwhile; sign in again")
    session.commit()


def end_sessions(session, user: User) -> None:
    # Cookies are signed, not stored, so clearing one would leave any copy of it valid until
    # it expires; bumping the version invalidates every session the user holds.
    user.session_version += 1
    session.commit()


def set_theme(session, user: User, theme: Theme, if_unset: bool) -> None:
    # if_unset is decided by the database, not by the row as this request read it: two browsers
    # that both read no theme must not let the later one replace what the first has set since.
    wanted = [User.id == user.id]
    if if_unset:
        wanted.append(User.theme.is_(None))
    session.execute(update(User).where(*wanted).values(theme=theme.value).execution_options(synchronize_session=False))
    session.commit()
    session.refresh(user)


def me(session, user: User, member: Member | None) -> dict:
    # member is None for someone signed in who has yet to choose among their organizations:
    # they hold nothing until they do.
    tenant = session.get(Tenant, member.tenant_id) if member is not None else None
    return {
        "id": user.id,
        "email": user.email,
        "tenant_id": member.tenant_id if member is not None else None,
        "role": member.role if member is not None else None,
        "role_name": roles.role_name(session, member) if member is not None else None,
        "tenant_name": tenant.name if tenant is not None else None,
        "permissions": sorted(roles.permissions_of(session, member)) if member is not None else [],
        "organizations": organizations_of(session, user.id),
        "theme": user.theme,
        "version": VERSION,
    }
