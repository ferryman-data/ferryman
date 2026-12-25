import hashlib
import ipaddress
import secrets
import uuid
from collections.abc import Iterable
from datetime import datetime, timedelta, timezone

from fastapi import HTTPException
from prometheus_client import Counter
from sqlalchemy import or_, select, update
from sqlalchemy.orm import Session

from ferryman.api import roles
from ferryman.api.connection_access import can_use, connection_exists, require_use
from ferryman.api.lookup import conflict, get_in_tenant
from ferryman.api.principal import API_KEY, Principal
from ferryman.api.schemas import ApiKeyCreate, ApiKeyRotate, ApiKeyUpdate
from ferryman.api.throttle import KeyRateLimit
from ferryman.db.models.api_key import ApiKey
from ferryman.db.models.connection import Connection
from ferryman.permissions import KEY_GRANTABLE, check_permission_set
from ferryman.utc import aware

# Recognisable to secret scanners (GitHub custom patterns, gitleaks) wherever a key leaks.
TOKEN_PREFIX = "drk_"
PREFIX_LENGTH = len(TOKEN_PREFIX) + 8
# A busy key writes last_used_at at most this often.
LAST_USED_RESOLUTION = timedelta(minutes=1)

API_KEY_AUTH = Counter(
    "ferryman_api_key_auth",
    "Requests that presented an API key, by outcome (ok, unknown, expired, address, throttled).",
    ["outcome"],
)


def generate() -> str:
    return TOKEN_PREFIX + secrets.token_urlsafe(32)


def hash_token(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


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


def _allowed_from(client_host: str | None, allowed_ips) -> bool:
    if not allowed_ips:
        return True
    try:
        address = ipaddress.ip_address(client_host or "")
    except ValueError:
        return False
    # An IPv4 client reached over an IPv6 socket arrives as ::ffff:a.b.c.d.
    if address.version == 6 and address.ipv4_mapped is not None:
        address = address.ipv4_mapped
    return any(address in ipaddress.ip_network(n) for n in allowed_ips)


def authenticate(
    db: Session,
    token: str,
    limit: KeyRateLimit | None = None,
    now: datetime | None = None,
    client_host: str | None = None,
) -> Principal:
    now = now or datetime.now(timezone.utc)
    key = db.scalar(select(ApiKey).where(ApiKey.secret_hash == hash_token(token)))
    if key is None:
        API_KEY_AUTH.labels("unknown").inc()
        raise _refused("Invalid API key")
    if aware(key.expires_at) <= now:
        API_KEY_AUTH.labels("expired").inc()
        raise _refused("This API key has expired")
    # Before the rate limit, so requests from a refused address don't spend the key's budget.
    # client_host is what uvicorn derived through FERRYMAN_TRUSTED_PROXIES.
    if not _allowed_from(client_host, key.allowed_ips):
        API_KEY_AUTH.labels("address").inc()
        raise HTTPException(
            status_code=403, detail=f"This API key can't be used from {client_host or 'an unknown address'}"
        )
    wait = limit.take(key.id) if limit is not None else None
    if wait is not None:
        API_KEY_AUTH.labels("throttled").inc()
        raise HTTPException(
            status_code=429,
            detail=f"Too many requests for this API key. Try again in {wait} s.",
            headers={"Retry-After": str(wait)},
        )
    API_KEY_AUTH.labels("ok").inc()
    if key.last_used_at is None or aware(key.last_used_at) < now - LAST_USED_RESOLUTION:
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
        kind=API_KEY,
        id=key.id,
        tenant_id=key.tenant_id,
        name=key.name,
        permissions=frozenset(key.permissions) & KEY_GRANTABLE,
        connection_ids=frozenset(key.connection_ids or ()),
    )


def _serialize(key: ApiKey, now: datetime) -> dict:
    return {
        "id": key.id,
        "name": key.name,
        "prefix": key.prefix,
        "permissions": sorted(key.permissions),
        "connection_ids": key.connection_ids or [],
        "allowed_ips": key.allowed_ips or [],
        "created_by": key.created_by_email,
        "created_by_id": key.created_by_id,
        "created_at": key.created_at,
        "expires_at": key.expires_at,
        "last_used_at": key.last_used_at,
        "expired": aware(key.expires_at) <= now,
    }


def list_keys(db: Session, tenant_id: uuid.UUID) -> list[dict]:
    now = datetime.now(timezone.utc)
    rows = db.scalars(select(ApiKey).where(ApiKey.tenant_id == tenant_id).order_by(ApiKey.name))
    return [_serialize(k, now) for k in rows]


def grantable_permissions() -> list[dict]:
    return [p for p in roles.permission_catalog() if p["permission"] in KEY_GRANTABLE]


def _clean_permissions(actor: Principal, permissions: Iterable[str]) -> list[str]:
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


def _clean_connections(db: Session, actor: Principal, connection_ids) -> list[str]:
    # Like permissions: a key may list only the connections whoever makes it may use.
    for conn_id in connection_ids:
        if not connection_exists(db, actor.tenant_id, conn_id):
            raise HTTPException(status_code=400, detail=f"Unknown connection: {conn_id}")
        require_use(db, actor, uuid.UUID(str(conn_id)))
    return sorted({str(conn_id) for conn_id in connection_ids})


def _usable(db: Session, actor: Principal, conn_id: uuid.UUID) -> bool:
    row = db.get(Connection, uuid.UUID(str(conn_id)))
    return row is not None and row.tenant_id == actor.tenant_id and can_use(actor, row.id, row.access_teams)


def _clean_ips(entries) -> list[str]:
    out = []
    for entry in (e.strip() for e in entries):
        try:
            network = ipaddress.ip_network(entry, strict=False)
        except ValueError:
            raise HTTPException(status_code=400, detail=f"Not an address or range: {entry or '(empty)'}") from None
        # A single address is kept as one, not as a /32.
        single = network.prefixlen == network.max_prefixlen
        text = str(network.network_address) if single else str(network)
        if text not in out:
            out.append(text)
    return out


def create_key(db: Session, actor: Principal, payload: ApiKeyCreate) -> dict:
    name = payload.name
    permissions = _clean_permissions(actor, payload.permissions)
    connection_ids = _clean_connections(db, actor, payload.connection_ids)
    allowed_ips = _clean_ips(payload.allowed_ips)
    now = datetime.now(timezone.utc)
    token = generate()
    key = ApiKey(
        id=uuid.uuid4(),
        tenant_id=actor.tenant_id,
        name=name,
        prefix=token[:PREFIX_LENGTH],
        secret_hash=hash_token(token),
        permissions=permissions,
        connection_ids=connection_ids,
        allowed_ips=allowed_ips,
        created_by_id=actor.id,
        created_by_email=actor.name,
        created_at=now,
        expires_at=now + timedelta(days=payload.expires_in_days),
    )
    db.add(key)
    with conflict(db, f"An API key named {name} already exists. Rotate it for a new secret under the same name."):
        db.commit()
    return {**_serialize(key, now), "token": token}


def _key_in_tenant(db: Session, tenant_id: uuid.UUID, key_id: uuid.UUID, lock: bool = False) -> ApiKey:
    # lock: read afresh under its row lock, by whoever rewrites its list of connections, which a
    # connection's save or delete may be changing at that moment.
    return get_in_tenant(db, ApiKey, key_id, tenant_id, "API key", lock=lock)


def rotate_key(db: Session, actor: Principal, key_id: uuid.UUID, payload: ApiKeyRotate) -> dict:
    # The same key (name, permissions, id) with a new secret and a new expiry; the old secret
    # stops working at once. It hands out a secret carrying the key's permissions, so it takes
    # what creating that key would: api_keys:create and every permission the key holds. Whoever
    # rotates becomes the key's creator, since they now hold the only copy of its secret.
    key = _key_in_tenant(db, actor.tenant_id, key_id, lock=True)
    _clean_permissions(actor, key.permissions)
    # A connection deleted since is dropped from the list rather than failing the rotation. So is
    # one whoever rotates may not use: a key keeps what it restricts (connections._keep_for_its_key),
    # which its maker may then not have, and the list is theirs from here on.
    key.connection_ids = _clean_connections(db, actor, [c for c in key.connection_ids or [] if _usable(db, actor, c)])
    now = datetime.now(timezone.utc)
    token = generate()
    key.prefix = token[:PREFIX_LENGTH]
    key.secret_hash = hash_token(token)
    key.created_by_id = actor.id
    key.created_by_email = actor.name
    key.created_at = now
    key.expires_at = now + timedelta(days=payload.expires_in_days)
    key.last_used_at = None
    key.expiry_alerted_at = None
    db.commit()
    return {**_serialize(key, now), "token": token}


def update_key(db: Session, actor: Principal, key_id: uuid.UUID, payload: ApiKeyUpdate) -> dict:
    # Widening where a key works is acting on it, so it takes what rotating does: nobody
    # opens up a key that holds more than they do, or lists a connection they may not use. A
    # connection deleted since stands in nobody's way.
    key = _key_in_tenant(db, actor.tenant_id, key_id, lock=True)
    _clean_permissions(actor, key.permissions)
    for conn_id in key.connection_ids or []:
        if connection_exists(db, actor.tenant_id, conn_id):
            require_use(db, actor, uuid.UUID(str(conn_id)))
    key.allowed_ips = _clean_ips(payload.allowed_ips)
    db.commit()
    return _serialize(key, datetime.now(timezone.utc))


def revoke_key(db: Session, tenant_id: uuid.UUID, key_id: uuid.UUID) -> str:
    key = _key_in_tenant(db, tenant_id, key_id)
    name = key.name
    db.delete(key)
    db.commit()
    return name
