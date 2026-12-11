from ferryman.enums import UserRole

# What a user may do, as "resource:action". A route asks for the permission it needs
# (deps.require); it never asks for a role. The built-in roles are only the named sets below, and
# a custom role is a row of the same strings.
PIPELINES_VIEW = "pipelines:view"
PIPELINES_CREATE = "pipelines:create"
PIPELINES_UPDATE = "pipelines:update"
# Run, pause, resume, disable, enable, cancel a run. Apart from update: editing can change the
# delete strategy or the key and destroy destination data; keeping a pipeline running cannot.
PIPELINES_OPERATE = "pipelines:operate"
PIPELINES_DELETE = "pipelines:delete"
# Accept, as a pipeline's key, columns the source can't prove unique in place of a key its table
# declares (#580). Apart from create and update: the declared key is the source's word that rows
# are told apart, and setting it aside can merge rows with nothing failing.
PIPELINES_OVERRIDE_KEY = "pipelines:override_key"
# Jobs (#213): pipelines and SQL steps run in a set order. Kept apart as the pipeline ones are.
JOBS_VIEW = "jobs:view"
JOBS_CREATE = "jobs:create"
JOBS_UPDATE = "jobs:update"
# Run, pause and resume a job, and cancel a job run.
JOBS_OPERATE = "jobs:operate"
JOBS_DELETE = "jobs:delete"
# Write or change the SQL a job's step runs on a destination connection (#431). Apart from
# create and update: free SQL does whatever that connection's login may, to any table it reaches.
JOBS_SQL = "jobs:sql"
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
USERS_CREATE = "users:create"
# Reset a user's password. Giving someone a role is its own permission below.
USERS_UPDATE = "users:update"
# Hand out a role, at sign-up or later. Holding it never lets you grant more than you hold.
USERS_SET_ROLE = "users:set_role"
USERS_DELETE = "users:delete"
ROLES_VIEW = "roles:view"
ROLES_CREATE = "roles:create"
ROLES_UPDATE = "roles:update"
ROLES_DELETE = "roles:delete"
# A team says which connections and cloud credentials its members may use (their access_teams).
TEAMS_VIEW = "teams:view"
TEAMS_CREATE = "teams:create"
# Rename a team and change who is in it. Adding someone hands them every connection restricted
# to it, so only an Admin or one of its members may (teams.update_team).
TEAMS_UPDATE = "teams:update"
TEAMS_DELETE = "teams:delete"
AUDIT_VIEW = "audit:view"
# The Processes page (#583): each scheduler and worker, what it is doing and the queue.
PROCESSES_VIEW = "processes:view"
ALERTS_VIEW = "alerts:view"
ALERTS_CREATE = "alerts:create"
# Edit a channel (its URL included) and send it a test alert.
ALERTS_UPDATE = "alerts:update"
ALERTS_DELETE = "alerts:delete"
API_KEYS_VIEW = "api_keys:view"
API_KEYS_CREATE = "api_keys:create"
# Revoking only takes access away, so it needs no comparison with what the key holds.
API_KEYS_REVOKE = "api_keys:revoke"
# Rename the organization the request is in.
ORGANIZATION_UPDATE = "organization:update"
# The organization's cloud credentials (an Entra service principal, an AWS key), which
# connections sign in with. Update includes testing one, which signs in to the cloud with it.
CLOUD_CREDENTIALS_VIEW = "cloud_credentials:view"
CLOUD_CREDENTIALS_CREATE = "cloud_credentials:create"
CLOUD_CREDENTIALS_UPDATE = "cloud_credentials:update"
CLOUD_CREDENTIALS_DELETE = "cloud_credentials:delete"
# The organization's secret stores (an Azure Key Vault), which a connection's secret can be read
# from (#636). Update includes testing one, which signs in to it and reads a secret it names.
SECRET_STORES_VIEW = "secret_stores:view"
SECRET_STORES_CREATE = "secret_stores:create"
SECRET_STORES_UPDATE = "secret_stores:update"
SECRET_STORES_DELETE = "secret_stores:delete"

ALL_PERMISSIONS = frozenset(
    {
        PIPELINES_VIEW,
        PIPELINES_CREATE,
        PIPELINES_UPDATE,
        PIPELINES_OPERATE,
        PIPELINES_DELETE,
        PIPELINES_OVERRIDE_KEY,
        JOBS_VIEW,
        JOBS_CREATE,
        JOBS_UPDATE,
        JOBS_OPERATE,
        JOBS_DELETE,
        JOBS_SQL,
        CONNECTIONS_VIEW,
        CONNECTIONS_CREATE,
        CONNECTIONS_UPDATE,
        CONNECTIONS_DELETE,
        CONNECTIONS_TEST,
        CONNECTIONS_USE,
        RUNS_VIEW,
        USERS_VIEW,
        USERS_CREATE,
        USERS_UPDATE,
        USERS_SET_ROLE,
        USERS_DELETE,
        ROLES_VIEW,
        ROLES_CREATE,
        ROLES_UPDATE,
        ROLES_DELETE,
        TEAMS_VIEW,
        TEAMS_CREATE,
        TEAMS_UPDATE,
        TEAMS_DELETE,
        AUDIT_VIEW,
        PROCESSES_VIEW,
        ALERTS_VIEW,
        ALERTS_CREATE,
        ALERTS_UPDATE,
        ALERTS_DELETE,
        API_KEYS_VIEW,
        API_KEYS_CREATE,
        API_KEYS_REVOKE,
        ORGANIZATION_UPDATE,
        CLOUD_CREDENTIALS_VIEW,
        CLOUD_CREDENTIALS_CREATE,
        CLOUD_CREDENTIALS_UPDATE,
        CLOUD_CREDENTIALS_DELETE,
        SECRET_STORES_VIEW,
        SECRET_STORES_CREATE,
        SECRET_STORES_UPDATE,
        SECRET_STORES_DELETE,
    }
)

# What an API key may be given. Never who may sign in, what a role allows, who is in a team,
# other keys or the organization's name, cloud credentials or secret stores: a leaked key that could create a user, a role or a
# key would leave access behind after it is revoked, a key that could read or replace a cloud
# credential would reach past Ferryman into the cloud, one that could widen what a secret store
# gives out would read a vault through a connection of its own, and renaming the organization is not
# automation's job. It also spares the user and role rules from comparing a key with a person.
# Nor writing a job's SQL: a leaked key that could would run any statement on a destination.
KEY_GRANTABLE = ALL_PERMISSIONS - frozenset(
    {
        JOBS_SQL,
        USERS_VIEW,
        USERS_CREATE,
        USERS_UPDATE,
        USERS_SET_ROLE,
        USERS_DELETE,
        ROLES_VIEW,
        ROLES_CREATE,
        ROLES_UPDATE,
        ROLES_DELETE,
        TEAMS_VIEW,
        TEAMS_CREATE,
        TEAMS_UPDATE,
        TEAMS_DELETE,
        API_KEYS_VIEW,
        API_KEYS_CREATE,
        API_KEYS_REVOKE,
        ORGANIZATION_UPDATE,
        CLOUD_CREDENTIALS_VIEW,
        CLOUD_CREDENTIALS_CREATE,
        CLOUD_CREDENTIALS_UPDATE,
        CLOUD_CREDENTIALS_DELETE,
        SECRET_STORES_VIEW,
        SECRET_STORES_CREATE,
        SECRET_STORES_UPDATE,
        SECRET_STORES_DELETE,
    }
)

# Holding the key requires holding the value: nobody should be able to delete what they cannot
# see. A role must be closed under this (tests/test_permissions.py checks both roles).
IMPLIES: dict[str, frozenset[str]] = {
    PIPELINES_CREATE: frozenset({PIPELINES_VIEW, CONNECTIONS_USE}),
    PIPELINES_UPDATE: frozenset({PIPELINES_VIEW}),
    PIPELINES_OPERATE: frozenset({PIPELINES_VIEW}),
    PIPELINES_DELETE: frozenset({PIPELINES_VIEW}),
    PIPELINES_OVERRIDE_KEY: frozenset({PIPELINES_VIEW}),
    PIPELINES_VIEW: frozenset({RUNS_VIEW}),
    JOBS_VIEW: frozenset({PIPELINES_VIEW, RUNS_VIEW}),
    JOBS_CREATE: frozenset({JOBS_VIEW, CONNECTIONS_USE}),
    JOBS_UPDATE: frozenset({JOBS_VIEW}),
    JOBS_OPERATE: frozenset({JOBS_VIEW}),
    JOBS_DELETE: frozenset({JOBS_VIEW}),
    JOBS_SQL: frozenset({JOBS_VIEW, CONNECTIONS_VIEW}),
    CONNECTIONS_CREATE: frozenset({CONNECTIONS_VIEW}),
    CONNECTIONS_UPDATE: frozenset({CONNECTIONS_VIEW}),
    CONNECTIONS_DELETE: frozenset({CONNECTIONS_VIEW}),
    CONNECTIONS_TEST: frozenset({CONNECTIONS_VIEW}),
    CONNECTIONS_USE: frozenset({CONNECTIONS_VIEW}),
    USERS_CREATE: frozenset({USERS_VIEW, ROLES_VIEW}),
    USERS_UPDATE: frozenset({USERS_VIEW}),
    USERS_SET_ROLE: frozenset({USERS_VIEW, ROLES_VIEW}),
    USERS_DELETE: frozenset({USERS_VIEW}),
    ROLES_CREATE: frozenset({ROLES_VIEW}),
    ROLES_UPDATE: frozenset({ROLES_VIEW}),
    ROLES_DELETE: frozenset({ROLES_VIEW}),
    TEAMS_CREATE: frozenset({TEAMS_VIEW, USERS_VIEW}),
    TEAMS_UPDATE: frozenset({TEAMS_VIEW, USERS_VIEW}),
    TEAMS_DELETE: frozenset({TEAMS_VIEW}),
    PROCESSES_VIEW: frozenset({RUNS_VIEW}),
    ALERTS_CREATE: frozenset({ALERTS_VIEW}),
    ALERTS_UPDATE: frozenset({ALERTS_VIEW}),
    ALERTS_DELETE: frozenset({ALERTS_VIEW}),
    API_KEYS_CREATE: frozenset({API_KEYS_VIEW}),
    API_KEYS_REVOKE: frozenset({API_KEYS_VIEW}),
    CLOUD_CREDENTIALS_CREATE: frozenset({CLOUD_CREDENTIALS_VIEW}),
    CLOUD_CREDENTIALS_UPDATE: frozenset({CLOUD_CREDENTIALS_VIEW}),
    CLOUD_CREDENTIALS_DELETE: frozenset({CLOUD_CREDENTIALS_VIEW}),
    SECRET_STORES_CREATE: frozenset({SECRET_STORES_VIEW}),
    SECRET_STORES_UPDATE: frozenset({SECRET_STORES_VIEW}),
    SECRET_STORES_DELETE: frozenset({SECRET_STORES_VIEW}),
}

DESCRIPTIONS: dict[str, str] = {
    PIPELINES_VIEW: "See pipelines and their configuration",
    PIPELINES_CREATE: "Create pipelines",
    PIPELINES_UPDATE: "Edit a pipeline's name, behavior and schedule",
    PIPELINES_OPERATE: "Run, pause, resume, disable and enable pipelines, and cancel runs",
    PIPELINES_DELETE: "Delete pipelines, optionally with their destination table",
    PIPELINES_OVERRIDE_KEY: "Use other columns as a pipeline's key in place of a key its source table declares",
    JOBS_VIEW: "See jobs, their steps and their runs",
    JOBS_CREATE: "Create jobs",
    JOBS_UPDATE: "Edit a job's name, steps and schedule",
    JOBS_OPERATE: "Run, pause and resume jobs, and cancel job runs",
    JOBS_DELETE: "Delete jobs",
    JOBS_SQL: "Write the SQL a job's step runs on a destination connection",
    CONNECTIONS_VIEW: "See connections",
    CONNECTIONS_CREATE: "Create connections",
    CONNECTIONS_UPDATE: "Edit connections and their credentials",
    CONNECTIONS_DELETE: "Delete connections",
    CONNECTIONS_TEST: "Test a connection",
    CONNECTIONS_USE: "Browse tables and schemas through a connection's credentials, and create schemas",
    RUNS_VIEW: "See run history",
    USERS_VIEW: "See users",
    USERS_CREATE: "Create users",
    USERS_UPDATE: "Reset a user's password",
    USERS_SET_ROLE: "Change which role a user has",
    USERS_DELETE: "Delete users",
    ROLES_VIEW: "See roles and what they allow",
    ROLES_CREATE: "Create roles",
    ROLES_UPDATE: "Change what a role allows",
    ROLES_DELETE: "Delete roles",
    TEAMS_VIEW: "See teams and who is in them",
    TEAMS_CREATE: "Create teams",
    TEAMS_UPDATE: "Rename a team and change who is in it",
    TEAMS_DELETE: "Delete teams",
    AUDIT_VIEW: "Read the audit log",
    PROCESSES_VIEW: "See the scheduler and the workers, what each is running and the queue",
    ALERTS_VIEW: "See alert channels and the alerts sent",
    ALERTS_CREATE: "Add alert channels",
    ALERTS_UPDATE: "Edit alert channels and send a test alert",
    ALERTS_DELETE: "Delete alert channels",
    API_KEYS_VIEW: "See the organization's API keys",
    API_KEYS_CREATE: "Create API keys, with permissions you hold",
    API_KEYS_REVOKE: "Revoke any API key",
    ORGANIZATION_UPDATE: "Rename the organization",
    CLOUD_CREDENTIALS_VIEW: "See the organization's cloud credentials (never their secrets)",
    CLOUD_CREDENTIALS_CREATE: "Add cloud credentials",
    CLOUD_CREDENTIALS_UPDATE: "Edit and test cloud credentials, and choose who may use them",
    CLOUD_CREDENTIALS_DELETE: "Delete cloud credentials",
    SECRET_STORES_VIEW: "See the organization's secret stores (never a secret's value)",
    SECRET_STORES_CREATE: "Add secret stores",
    SECRET_STORES_UPDATE: "Edit and test secret stores, and choose which secrets they give out and to whom",
    SECRET_STORES_DELETE: "Delete secret stores",
}

ROLE_PERMISSIONS: dict[UserRole, frozenset[str]] = {
    UserRole.ADMIN: ALL_PERMISSIONS,
    UserRole.MEMBER: frozenset(
        {
            PIPELINES_VIEW,
            PIPELINES_CREATE,
            PIPELINES_UPDATE,
            PIPELINES_OPERATE,
            JOBS_VIEW,
            JOBS_CREATE,
            JOBS_UPDATE,
            JOBS_OPERATE,
            CONNECTIONS_VIEW,
            CONNECTIONS_USE,
            RUNS_VIEW,
        }
    ),
}


def missing_implied(held) -> dict[str, set[str]]:
    held = set(held)
    gaps = {p: set(IMPLIES.get(p, ())) - held for p in held}
    return {p: needed for p, needed in gaps.items() if needed}


def check_permission_set(permissions) -> list[str]:
    # What a custom role may hold: only known permissions, and every one with what it needs.
    held = set(permissions)
    problems = [f"Unknown permission: {p}" for p in sorted(held - ALL_PERMISSIONS)]
    for permission, needed in sorted(missing_implied(held - (held - ALL_PERMISSIONS)).items()):
        problems.append(f"{permission} requires {', '.join(sorted(needed))}")
    return problems
