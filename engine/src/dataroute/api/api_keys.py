import hashlib
import secrets
import uuid
from datetime import datetime, timedelta, timezone

from fastapi import HTTPException
from prometheus_client import Counter
from sqlalchemy import or_, select, update
from sqlalchemy.exc import IntegrityError

from dataroute.api import roles
from dataroute.api.principal import API_KEY, Principal
from dataroute.api.throttle import KeyRateLimit
from dataroute.db.models.api_key import ApiKey
from dataroute.permissions import KEY_GRANTABLE, check_permission_set

# Recognisable to secret scanners (GitHub custom patterns, gitleaks) wherever a key leaks.
TOKEN_PREFIX = "drk_"
PREFIX_LENGTH = len(TOKEN_PREFIX) + 8
DEFAULT_DAYS = 90
MAX_DAYS = 365
# A busy key writes last_used_at at most this often.
LAST_USED_RESOLUTION = timedelta(minutes=1)

API_KEY_AUTH = Counter(
    "dataroute_api_key_auth",
    "Requests that presented an API key, by outcome (ok, unknown, expired, throttled).",
    ["outcome"],
)


def generate() -> str:
    return TOKEN_PREFIX + secrets.token_urlsafe(32)


def hash_token(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def _aware(when: datetime) -> datetime:
    return when if when.tzinfo else when.replace(tzinfo=timezone.utc)


def _refused(detail: str) -> HTTPException:
    return HTTPException(status_code=401, detail=detail, headers={"WWW-Authenticate": "Bearer"})


def presented_key(header: str | None) -> str | None:
    # The one test of whether a request presents an API key, for both the auth dependency and
    # the CSRF check. Only "Bearer drk_…" counts: any other Authorization header (Basic from a
    # login proxy, which browsers re-send on their own, even cross-site; an SSO proxy's Bearer
    # JWT) is not ours, so the session decides and the CSRF check applies to it.
    if header is None:
        return None
    scheme, _, token = header.strip().partition(" ")
    token = token.strip()
    if scheme.lower() != "bearer" or not token.startswith(TOKEN_PREFIX):
        return None
    return token


def authenticate(db, token: str, limit: KeyRateLimit | None = None, now: datetime | None = None) -> Principal:
    now = now or datetime.now(timezone.utc)
    key = db.scalar(select(ApiKey).where(ApiKey.secret_hash == hash_token(token)))
    if key is None:
        API_KEY_AUTH.labels("unknown").inc()
        raise _refused("Invalid API key")
    if _aware(key.expires_at) <= now:
        API_KEY_AUTH.labels("expired").inc()
        raise _refused("This API key has expired")
    wait = limit.take(key.id) if limit is not None else None
    if wait is not None:
        API_KEY_AUTH.labels("throttled").inc()
        raise HTTPException(
            status_code=429,
            detail=f"Too many requests for this API key. Try again in {wait} s.",
            headers={"Retry-After": str(wait)},
        )
    API_KEY_AUTH.labels("ok").inc()
    if key.last_used_at is None or _aware(key.last_used_at) < now - LAST_USED_RESOLUTION:
        db.execute(
            update(ApiKey)
            .where(
                ApiKey.id == key.id,
                or_(ApiKey.last_used_at.is_(None), ApiKey.last_used_at < now - LAST_USED_RESOLUTION),
            )
            .values(last_used_at=now)
            .execution_options(synchronize_session=False)
        )
        db.commit()
    return Principal(
        kind=API_KEY, id=key.id, tenant_id=key.tenant_id, name=key.name,
        permissions=frozenset(key.permissions) & KEY_GRANTABLE,
    )


def _serialize(key: ApiKey, now: datetime) -> dict:
    return {
        "id": key.id,
        "name": key.name,
        "prefix": key.prefix,
        "permissions": sorted(key.permissions),
        "created_by": key.created_by_email,
        "created_at": key.created_at,
        "expires_at": key.expires_at,
        "last_used_at": key.last_used_at,
        "expired": _aware(key.expires_at) <= now,
    }


def list_keys(db, tenant_id) -> list[dict]:
    now = datetime.now(timezone.utc)
    rows = db.scalars(select(ApiKey).where(ApiKey.tenant_id == tenant_id).order_by(ApiKey.name))
    return [_serialize(k, now) for k in rows]


def grantable_permissions() -> list[dict]:
    return [p for p in roles.permission_catalog() if p["permission"] in KEY_GRANTABLE]


def _clean_permissions(actor: Principal, permissions) -> list[str]:
    held = set(permissions)
    if not held:
        raise HTTPException(status_code=400, detail="Give the key at least one permission")
    never = sorted(held - KEY_GRANTABLE)
    if never:
        raise HTTPException(
            status_code=400,
            detail=f"An API key can't hold: {', '.join(never)}",
        )
    problems = check_permission_set(held)
    if problems:
        raise HTTPException(status_code=400, detail="; ".join(problems))
    beyond = held - actor.permissions
    if beyond:
        raise HTTPException(
            status_code=403,
            detail=f"You can't grant what you don't hold: {', '.join(sorted(beyond))}",
        )
    return sorted(held)


def create_key(db, actor: Principal, payload) -> dict:
    name = payload.name.strip()
    if not name:
        raise HTTPException(status_code=400, detail="Name the key")
    permissions = _clean_permissions(actor, payload.permissions)
    now = datetime.now(timezone.utc)
    token = generate()
    key = ApiKey(
        id=uuid.uuid4(), tenant_id=actor.tenant_id, name=name, prefix=token[:PREFIX_LENGTH],
        secret_hash=hash_token(token), permissions=permissions,
        created_by_id=actor.id, created_by_email=actor.name, created_at=now,
        expires_at=now + timedelta(days=payload.expires_in_days),
    )
    db.add(key)
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        raise HTTPException(status_code=409, detail=f"An API key named {name} already exists")
    return {**_serialize(key, now), "token": token}


def revoke_key(db, tenant_id, key_id) -> str:
    key = db.get(ApiKey, key_id)
    if key is None or key.tenant_id != tenant_id:
        raise HTTPException(status_code=404, detail="API key not found")
    name = key.name
    db.delete(key)
    db.commit()
    return name
