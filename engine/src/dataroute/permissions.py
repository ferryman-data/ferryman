from dataroute.enums import UserRole

# What a user may do, as "resource:action". A route asks for the permission it needs
# (deps.require); it never asks for a role. Roles are only the named sets below, so a custom
# role later is a table of the same strings.
PIPELINES_VIEW = "pipelines:view"
PIPELINES_CREATE = "pipelines:create"
PIPELINES_UPDATE = "pipelines:update"
# Run, pause, resume, disable, enable, cancel a run. Apart from update: editing can change the
# delete strategy or the key and destroy destination data; keeping a pipeline running cannot.
PIPELINES_OPERATE = "pipelines:operate"
PIPELINES_DELETE = "pipelines:delete"
CONNECTIONS_VIEW = "connections:view"
CONNECTIONS_CREATE = "connections:create"
CONNECTIONS_UPDATE = "connections:update"
CONNECTIONS_DELETE = "connections:delete"
CONNECTIONS_TEST = "connections:test"
# Read through a connection's stored credentials (tables, schemas, creating a schema). Tenant
# wide: anyone holding it can reach whatever any connection's credentials can.
CONNECTIONS_USE = "connections:use"
RUNS_VIEW = "runs:view"
USERS_VIEW = "users:view"
USERS_MANAGE = "users:manage"
AUDIT_VIEW = "audit:view"

ALL_PERMISSIONS = frozenset({
    PIPELINES_VIEW, PIPELINES_CREATE, PIPELINES_UPDATE, PIPELINES_OPERATE, PIPELINES_DELETE,
    CONNECTIONS_VIEW, CONNECTIONS_CREATE, CONNECTIONS_UPDATE, CONNECTIONS_DELETE,
    CONNECTIONS_TEST, CONNECTIONS_USE,
    RUNS_VIEW,
    USERS_VIEW, USERS_MANAGE,
    AUDIT_VIEW,
})

# Holding the key requires holding the value: nobody should be able to delete what they cannot
# see. A role must be closed under this (tests/test_permissions.py checks both roles).
IMPLIES: dict[str, frozenset[str]] = {
    PIPELINES_CREATE: frozenset({PIPELINES_VIEW, CONNECTIONS_USE}),
    PIPELINES_UPDATE: frozenset({PIPELINES_VIEW}),
    PIPELINES_OPERATE: frozenset({PIPELINES_VIEW}),
    PIPELINES_DELETE: frozenset({PIPELINES_VIEW}),
    PIPELINES_VIEW: frozenset({RUNS_VIEW}),
    CONNECTIONS_CREATE: frozenset({CONNECTIONS_VIEW}),
    CONNECTIONS_UPDATE: frozenset({CONNECTIONS_VIEW}),
    CONNECTIONS_DELETE: frozenset({CONNECTIONS_VIEW}),
    CONNECTIONS_TEST: frozenset({CONNECTIONS_VIEW}),
    CONNECTIONS_USE: frozenset({CONNECTIONS_VIEW}),
    USERS_MANAGE: frozenset({USERS_VIEW}),
}

ROLE_PERMISSIONS: dict[UserRole, frozenset[str]] = {
    UserRole.ADMIN: ALL_PERMISSIONS,
    UserRole.MEMBER: frozenset({
        PIPELINES_VIEW, PIPELINES_CREATE, PIPELINES_UPDATE, PIPELINES_OPERATE,
        CONNECTIONS_VIEW, CONNECTIONS_USE,
        RUNS_VIEW,
    }),
}


def permissions_for(role) -> frozenset[str]:
    # A role nobody defined holds nothing: the default is deny.
    return ROLE_PERMISSIONS.get(role, frozenset())


def missing_implied(held) -> dict[str, set[str]]:
    held = set(held)
    gaps = {p: set(IMPLIES.get(p, ())) - held for p in held}
    return {p: needed for p, needed in gaps.items() if needed}
