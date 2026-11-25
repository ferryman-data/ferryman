# API: auth, permissions, roles, audit, API keys, conventions

Moved verbatim from CLAUDE.md on 2026-10-24. This is the record of why things are the way they are: measurements, incidents, review findings (`review M-14`, `UX review UX-08`) and the history behind each rule. Sessions don't load it and it is not kept current: the rules are in `CLAUDE.md`, `engine/CLAUDE.md` and `web/CLAUDE.md`, and the code has the final word. Record a new decision as a dated section at the end of the file it belongs to, rather than rewriting an old one.

Auth = **app login + tenant isolation** plus **permissions**.
A route asks for what it needs, never for a role: `deps.require("pipelines:delete")` (several allowed; all must be held) replaces `require_admin`, and refuses with 403 `Missing permission: …`.
The catalog, `DESCRIPTIONS` (the role editor's text), `IMPLIES` and the two built-in roles (`UserRole.ADMIN` holds everything, `MEMBER` is view/create/update/operate pipelines plus view/use connections and view runs) live in code in `dataroute/permissions.py`; a role nobody defined holds nothing.
**Custom roles** are per-tenant rows of `roles` (migration `0014`: name unique per tenant, description, `permissions` JSON); the built-ins are never rows. `users.role` is a plain string holding `ADMIN`, `MEMBER` or a custom role's id (`api/roles.py:find_role`/`permissions_of` resolve it; `deps.require` goes through them on every request, so editing a role takes effect at once). A user whose role was deleted holds nothing; a role in use cannot be deleted.
- `resource:action`: pipelines `view/create/update/operate/delete`, connections `view/create/update/delete/test/use`, `runs:view`, users `view/create/update/set_role/delete` (`update` is a password reset; role changes are `PUT /users/{id}/role` so each route asks for one permission), roles `view/create/update/delete`, `audit:view`.
  **`pipelines:operate`** (run, pause, resume, disable, enable, cancel a run) is deliberately apart from `update`: an edit can change the delete strategy or the key and destroy destination data, keeping a pipeline running cannot.
  **`connections:use`** (tables, schemas, schema creation) is tenant-wide: whoever holds it reaches whatever any connection's stored credentials reach, and `pipelines:create` implies it. Per-connection access was a known gap until 2026-10-25 (the dated section at the end).
  There is no "navigate" permission: the SPA's menu is derived from the `view` permissions.
- `IMPLIES` says holding the key requires the value (nobody deletes what they cannot see); `tests/test_permissions.py` checks both built-in roles are closed under it, and `permissions.check_permission_set` refuses a custom role that is not (the editor ticks what a permission needs and unticks what needs it, `lib/roles.ts`).
- **Default deny, enforced by a test:** `tests/api/test_route_permissions.py` holds one table of every route and the permissions it asks for, reads them back off the real app, and fails on a route missing from the table, a table entry with no route, or any difference. It also calls every route as signed-out, admin and member. A new route must be added there; routes needing only a login (`/me`, the catalog) are listed apart.
- `/me` and login return `permissions`; the SPA hides what it can't use, the API is the boundary.
  The SPA reads them through `auth/permissions.ts` (`canDo`, `useCan`): `App.tsx` names the permission each route needs (`RequirePermission`, which explains instead of showing the page), `navItemsFor(permissions)` offers a section to whoever may view it, and a button or link that would only 403 is not rendered (pipeline actions by `operate`/`delete`, New pipeline, Edit, connection create/test/delete/open, cancelling a run, the first-run links).
  The role editor (`pages/AdminRoles.tsx`) is a wide card (`.roles-editor`, 960px, name and description side by side, the permission groups in an auto-fill grid that stacks to one column at phone width) and shows each permission by its description and a checkbox only, never its `resource:action` key; actions within a group are ordered view, create, update, operate, delete (`lib/roles.ts`). It inherited the 460px single-column form width at first and was thin and cramped.
  `web/src/auth/permissions.contract.json` is generated from `permissions.py` (`DATAROUTE_UPDATE_CONTRACT=1 uv run pytest tests/test_permissions.py`) and the web tests sign in from it (`test/signIn.ts:signInAs`), so the roles they exercise are the ones the server enforces. Any page that calls `useCan` needs `signInAs` in its test.
  Permissions are read from the database role on every request, never from the cookie, so a change takes effect at once.
- **Who may grant and act on what** (`api/roles.py`, `api/users.py`; the reason a non-admin can hold user and role permissions at all):
  nobody puts in a role, or gives a user, a permission they do not hold (`You can't grant what you don't hold`); nobody resets the password of, demotes or deletes a user whose role allows more than theirs, which is what stops a limited user taking an administrator's account; nobody edits or deletes a role more powerful than their own, or the role they hold; you cannot change your own role or delete yourself; built-in roles cannot be edited or deleted.
  These make a separate "last admin" check unnecessary: whoever acts holds everything the target holds and is not the target, so someone with that power remains.
  `connections:use` was tenant-wide here too until per-connection access (2026-10-25).
- **Audit log** (`audit_events`, migration `0013`; role changes are `role.create/update/delete` and a user's role change `user.set_role`; `GET /audit`, `audit:view`, admin only, newest first, a `{items, total}` page clamped like `/runs`, `action` prefix filter; the SPA's `/admin/audit`): who, what and to what for sign-in, connection create/update/delete/create_namespace, pipeline create/update/pause/resume/disable/enable/delete, run trigger/cancel and user create/update/delete.
  Recorded by the **route** after the action succeeded (`audit.record`), so a refused or failed request records nothing. The service commits on its own, so the event cannot share its transaction: a crash between the two loses the event, and a failed audit write is logged and swallowed rather than failing a request that already happened. **Known limit, not exactly-once.**
  The actor (`actor_kind` `user` or `api_key`, `actor_name` the email or the key's name; migration `0019` renamed `actor_email`) and the target name are copied in and nothing references them, so history outlives both. The SPA shows a key as "API key <name>" (`lib/audit.ts:actorText`). Updates record **field names only, never values** (a connection update carries passwords). Not recorded: reads, failed sign-ins, failed key authentications, and what the worker and scheduler do.
- **Routes act on a `Principal`, never a `User`** (`api/principal.py`: `kind`, `id`, `tenant_id`, `name`, `permissions` resolved once per request, `user` only for a person, `label` for messages such as "Cancelled by …").
  `deps.current_principal` builds it and `deps.require` returns it; route parameters are named `actor`. The user and role services still take a `User` (`actor.user`), since only a person can reach them (below).
  `current_user` is left for `/me` and logout: a person's own profile, 403 "API keys have no profile" with a key.
  A later credential acting for a user (an MCP server's OAuth token, with scopes) is a new way to build a `kind="user"` principal with fewer permissions, not a change to the routes.
- **API keys** (2026-10-24, `api/api_keys.py`, `db/models/api_key.py`, migration `0020`; `GET/POST /api-keys`, `POST /api-keys/{id}/rotate`, `DELETE /api-keys/{id}`, `GET /api-keys/permissions`; `api_keys:view/create/revoke`, admins only by default; the SPA's `/admin/api-keys`, `pages/ApiKeys.tsx`).
  A key belongs to the **tenant**, not a user (decided 2026-10-24: automation must outlive the person who set it up, and a shared login account was the alternative), holds its own `permissions` list fixed at creation (not a role, so editing a role never widens keys; change by making a new key), and records `created_by_*` copied in with no FK.
  Grantable: `permissions.KEY_GRANTABLE`, everything but `users:*`, `roles:*` and `api_keys:*` (a leaked key that could make a user, role or key would leave access behind after it was revoked; it also keeps the user and role rules from comparing a key with a person), closed under `IMPLIES` and within what the creator holds. `authenticate` intersects with `KEY_GRANTABLE` again, so a tampered row can't use them.
  `drk_` + `secrets.token_urlsafe(32)`, returned once by create; only `sha256` is stored (`secret_hash`, unique; 256 random bits need no slow hash) and the first 12 characters as `prefix`. Expiry is required, 1–365 days, 90 by default. Revoke deletes the row (the audit log keeps the history).
  **A request presenting a key is judged by the key alone**: the cookie is ignored, and an unknown or expired key is 401 with `WWW-Authenticate: Bearer`, never a fall back to the session.
  Presenting a key means exactly `Authorization: Bearer drk_…` (`api_keys.presented_key`), and **the same function decides the CSRF exemption**: a browser can't add that header cross-site without a preflight the API never grants.
  Any other `Authorization` header is not ours and is ignored, so the session decides and the CSRF check applies: a Basic-auth proxy (browsers re-send Basic credentials on their own, cross-site form posts included) or an SSO proxy forwarding its JWT puts one on every SPA request, and when any header was read as a key every one was refused (the app was unusable behind such a proxy; found in review, never released).
  Never widen the exemption past the key path: a Basic header that skipped the CSRF check would now reach the session. `test_a_cross_site_post_carrying_basic_credentials_still_needs_the_csrf_header`, `test_a_login_proxy_s_authorization_header_leaves_the_session_in_charge` and `test_the_key_alone_decides_even_with_a_session_cookie` hold the three cases.
  `last_used_at` is a guarded update at most once a minute (`LAST_USED_RESOLUTION`). `dataroute_api_key_auth_total{outcome}` counts `ok`/`unknown`/`expired`/`throttled`.
  **Rate limit** (`api/throttle.py:KeyRateLimit`, on `app.state.key_rate_limit`): `Settings.api_key_rate_limit` (`DATAROUTE_API_KEY_RATE_LIMIT`, 600 a minute, 0 = none, at most 10,000 because the limiter keeps a timestamp per request in the window) per key in a sliding minute, checked in `authenticate` after the key is known good (an unknown key spends nothing) and before `last_used_at`; over it, 429 with `Retry-After`, and a refused request doesn't use up the window.
  In-process like `LoginThrottle`, decided over a database counter (2026-10-24): a write per keyed request and a lock hotspot on a busy key, for a limit meant only to stop a runaway script; N replicas allow N times it.
  **Expiry alert** (`alerts.check_key_expiry`, `SchedulerService.check_key_expiry` hourly): one `api_key_expiring` alert to every enabled channel when a key is within `alerts.KEY_EXPIRY_WARNING` (14 days, the SPA's `EXPIRY_WARNING_DAYS`; change one, change the other) of expiring, marked by a guarded update of `api_keys.expiry_alerted_at` like the pipelines' alert columns (a tenant with no channel is marked too). A key whose whole lifetime is 14 days or less never warns; that comparison is done in Python because SQLite can't subtract an interval from a column. The alert has no pipeline and links to `/admin/api-keys`.
  `tests/api/test_route_permissions.py` also calls every route with a key holding all of `KEY_GRANTABLE` and expects 403 on exactly the user, role and key routes.
  **Rotation** (`POST /api-keys/{id}/rotate`, `api_keys:create`, audited `api_key.rotate`): the same key (id, name, permissions) with a new secret and a new expiry (`expires_in_days`, 90 by default); the old secret stops working at once, with no overlap. It takes what creating the key would (every permission it holds, `_clean_permissions`), resets `last_used_at` and `expiry_alerted_at`, and makes whoever rotated it the creator (`created_by_*`, `created_at`), since they hold the only copy of the secret. A name is unique per tenant, so the 409 on create points at rotation.
  **Keys outlive their creator** (the point of tenant keys), so incident response has to find them: `ApiKeyOut.created_by_id`, the API keys page's Created by filter (`?created_by=<user id>`), and `components/KeysMadeBy` in the delete-user and reset-password dialogs, which names the user's working keys and links to that filter (or, for someone without `api_keys:view`, says in general terms that their keys keep working). Nothing revokes them automatically.
  The SPA shows a new or rotated key in a `ConfirmDialog` with `dismissible={false}` (no Cancel; Escape and the backdrop do nothing), since closing it loses the key; it is never put in a draft, the URL or storage.
  Known limits (README): the rate limit is per process and one number for every key, no IP allowlist, and (until 2026-10-25) `connections:use` was tenant-wide for keys as for users.
**OAuth/SSO is a later add** (`deps._session_user` is mechanism-agnostic, so new login routes slot in without touching the rest). Secrets = **encrypted DB table** (Fernet).


**API conventions:**
- Package `dataroute.api`: `app.py` `create_app(engine=None, session_secret=None, secret_key=None)` (pass an
  engine for tests); `routes/` (one router per resource, included in `create_app`);
  `deps.py` (`get_session` yields from `app.state.session_factory`; `current_principal` reads
  an API key from `Authorization`, else `request.session["user_id"]`, 401 otherwise, **tenant_id comes from the user or key, never the
  client**; `/me` and login return `MeOut` — the user plus `tenant_name`, which the sidebar footer
  shows above the email, UX review UX-35); `security.py` (argon2 hash/verify); `schemas.py` (Pydantic, `from_attributes`);
  `catalog.py` (tooltip copy + matrix constraints — **the single source of truth** for the
  wizard; mirror `connectors/validation.py`). The three are tied by
  `web/src/wizard/matrix.contract.json` (published constraints + the enforced verdict for every
  read × write × delete combination): `tests/api/test_catalog.py` asserts it equals what `catalog.py`
  and `validate_capabilities` produce, and `matrix.test.ts` runs `matrix.ts` over it (review L-21).
  After an intended matrix change regenerate it with
  `DATAROUTE_UPDATE_CONTRACT=1 uv run pytest tests/api/test_catalog.py`. Entry point `dataroute-api`.
- **Route/service split** (one rule, review L-32): `routes/<resource>.py` does dependency injection, request/session/cookie handling and response status, and declares a Pydantic `response_model` on every route (`tests/api/test_route_conventions.py` enforces both: a model, not a bare `dict`, and no SQLAlchemy/model imports in routes).
  Everything else — queries, checks, writes — lives in `api/<resource>.py`, which raises `HTTPException` directly (the service layer is deliberately HTTP-aware; there is no separate domain-error mapping).
  Auth follows it too (`api/auth.py`).
  The only body-less routes are 204 deletes, logout, and pipeline delete (204, or 200 with `warnings`).
- **Sessions:** Starlette `SessionMiddleware`, signed cookie, key `Settings.api_session_secret`
  (`DATAROUTE_API_SESSION_SECRET`). It has **no default**: `create_app` raises if it is unset or the
  old published default `dev-insecure-change-me`, since anyone holding the key can forge a session for
  any user (review H-13). Tests pass `session_secret=` explicitly; compose sets a dev value.
  Cookies are signed, not stored, so revocation is **`users.session_version`** (migration
  `0009`): login copies it into the cookie, `current_user` rejects a mismatch, and logout or
  any password change bumps it — ending **every** session that user holds, on all devices
  (review M-01). Cookies are `Secure` by default (`api_session_https_only`; compose sets it
  false for plain-http dev) and live `api_session_max_age_seconds` (12h). API tests use
  `base_url="https://testserver"` because a client won't return a Secure cookie over http.
  `Settings.secret_key` is the Fernet key for secrets.
- **CSRF** (review L-11): every non-GET/HEAD/OPTIONS request must carry `X-Requested-With` (`app.CSRF_HEADER`, checked by middleware in `create_app`; 403 otherwise).
  A cross-site form can't set a custom header and a cross-origin fetch that does needs a CORS preflight the API never grants.
  Before this the body-less POSTs (trigger, pause, `/test`, logout) accepted form posts from any same-site origin, with SameSite=Lax as the only defence.
  The SPA's `request()` sends it on every call; API tests get it from the `new_client` factory fixture (`client` is `new_client()`) — build extra clients with it, not `TestClient(...)` by hand.
- **The docs pages use relative URLs** (`app.py`): `/docs` and `/redoc` are added with `add_route` (not FastAPI's defaults, which ask for an absolute `/openapi.json`) and load `openapi.json`, and the spec declares `servers: [{"url": "."}]` (OpenAPI's default is `/`, the host's root). Behind the web image the API is under `/api` with the prefix stripped, so the absolute URLs reached the SPA and `/api/docs` was a blank page; relative, the same pages work at `/docs` on port 8000 and at `/api/docs`. Checked in a browser both ways, Try it out included. They are Starlette routes, so the route-permission and route-convention tests don't list them.
- **422s don't echo the request** (review L-12): `create_app` replaces FastAPI's `RequestValidationError` handler with one that returns only `loc`/`msg`/`type` per error.
  The default included `input`, so a malformed connection create sent the plaintext password back, where proxy and APM logs captured it.
- **Login hardening** (review M-02): an unknown email is verified against `security.DUMMY_HASH`, so a miss costs the
  same argon2 work as a wrong password (it was ~1ms vs ~30ms, enumerating accounts). `api/throttle.py:LoginThrottle`
  (on `app.state.login_throttle`) allows 5 failures per (client address, lower-cased email) per 15 minutes, then
  429 + `Retry-After`; a success resets the key. Keyed on both so nobody can lock a victim out from elsewhere.
  It is **in-process**: each API replica has its own budget, a restart clears it, and behind a reverse proxy the
  client address is the proxy's unless uvicorn trusts it (`--forwarded-allow-ips`).
- **User input** (review L-10): `UserCreate`/`UserUpdate` require an email of shape `local@domain` (a pattern, not full validation — that needs `email-validator`) and a password of at least 8 characters (`schemas.NewPassword`, mirrored by `AdminUsers.tsx`'s `MIN_PASSWORD`); `""` was accepted on create and silently ignored on reset.
  **Known limit:** emails are unique across tenants because login is by email alone, so a 409 on `POST /users` tells an admin that address exists in *some* tenant.
  No message wording hides that; fixing it needs tenant-scoped logins.
- **Deps:** `fastapi`, `uvicorn[standard]`, `argon2-cffi`, `itsdangerous` are the **`[api]`
  optional extra** (prod / API image) **and** the dev group (so `uv run pytest` has them);
  `httpx` (dev) for `TestClient`.
- **API tests** (`tests/api/`): `conftest.py` builds a SQLite **StaticPool** engine
  (`check_same_thread=False`) + `create_app(engine=...)` + `TestClient`; fixtures `tenant`,
  `user` (argon2-hashed), `client`. Auth-required endpoints assert 401 without login.
- **New models** `User`, `Secret` — add every new model to **`db/models/__init__.py`** (it
  imports all models so any DB-touching process — API/worker/scheduler — gets the full mapper
  registry and FKs resolve; missing this 500s with `NoReferencedTableError`), and to
  `alembic/env.py` + `tests/conftest.py` (for `create_all`). Migrations are hand-written,
  sequential (`0003`, `0004`).
  **2026-11-16:** the two extra lists are gone (codebase audit). Importing any model module runs the package, which imports them all, so `alembic/env.py` imports `ferryman.db.models` and `tests/conftest.py` only the models it uses. `tests/test_models_registry.py` now fails on a module in `db/models/` the package doesn't import.
- **Secret resolution is end-to-end:** the API connection-create write path encrypts
  `x-secret` fields into the `secrets` table (`kv:<uuid-hex>` ref); the **worker** builds a
  `ChainedSecretResolver(DbSecretResolver, EnvSecretResolver)` when `Settings.secret_key` is
  set (`build_secret_resolver`), so uuid refs resolve from the DB and legacy `kv:<name>` refs
  fall back to env. The API's `/test`, `/streams`, `/schema` and pipeline delete use the same chain
  (`secrets.db_then_env_resolver`) — a DB-only API resolver failed `/test` for a legacy connection that
  runs fine — and `/test` resolves inside its try, so an unresolvable ref is `ok:false`, not a 500 (review L-06).
- **The API image needs the connector drivers** (psycopg2, pyodbc/msodbcsql18) because
  `test`/`streams`/`schema` run real `connect()`/`discover()` (`Dockerfile.api` installs them).

## Per-connection access (2026-10-25)

`connections:use` reached every connection of the tenant through its stored credentials: a member holding it could browse a finance database's tables, or build a pipeline copying them, as easily as a scratch one. A connection now carries an optional `access_roles` list (migration `0022`, on `source_configs` and `destination_configs`).

- **Shape.** Null means everyone with `connections:use`, which keeps every existing connection as it was. A list means Admin plus those roles (`MEMBER` or a custom role's id); `[]` is admins only. Listing `ADMIN` is a 400, since Admin always has access. It is a list of roles, not users, so access follows a role change and there is no second per-user grant to audit.
- **What it gates** is every use of the credentials: test, streams, namespaces (list and create), schema, connection update and delete, pipeline create and validate, behaviour edits (they re-read the source) and delete with `drop_destination_table`. All go through `api/connection_access.py:require_use`, which answers 403 "You don't have access to the connection '<name>'".
- **What it doesn't gate**, deliberately: seeing the connection (it is listed with `usable: false`, so nobody wonders why a pipeline's source is missing) and operating existing pipelines (run, pause, restart). Running does only what someone who could use the connection configured; gating it would let restricting a connection silently stop pipelines a member operates.
- **Pipeline bodies.** An unknown connection id in a pipeline body stays the service's 400, not a 404 (`require_use(..., referenced=True)`), so existing clients see the same error.
- **Update.** An omitted `access_roles` keeps the stored list; an explicit null opens the connection again (`model_fields_set`). The audit event names the field, never the roles.
- **API keys.** A key isn't a role, so it carries `connection_ids`: the restricted connections it may use, fixed at creation like its permissions, each one its maker must be able to use (403) and must exist (400). An unrestricted connection needs no listing. Rotation keeps the list less connections deleted since, re-checked against whoever rotates.
- **Null in SQL.** Both columns are `sa.JSON(none_as_null=True)`: a cleared list must be SQL NULL, not JSON `null`, or `IS NULL` would miss it.
- **SPA.** The connection form has an Access section; the list tags restricted connections and hides Test, Delete and Edit when `usable` is false; the wizard lists unusable connections disabled with "No access"; the key form offers the restricted connections its maker can use. `e2e/access.spec.ts` drives the whole path and checks the API's 403.

## The client address, and keys limited to addresses (2026-10-25)

**The API never saw a client's address.** nginx (the web image) sends `X-Forwarded-For`, but uvicorn believes it only from `forwarded_allow_ips`, `127.0.0.1` by default, and nothing set it. In the compose stack nginx is another container, so `request.client.host` was nginx's address for every request: the sign-in limit counted failures per email across everyone behind the proxy, and an address allow list would have judged the proxy.

- **`DATAROUTE_TRUSTED_PROXIES`** (default `127.0.0.1`) is passed to `uvicorn.run(forwarded_allow_ips=...)`. Uvicorn 0.48 accepts ranges and walks `X-Forwarded-For` from the right to the first address it doesn't trust, so a client prepending a forged address gets its real one (nginx appends it with `$proxy_add_x_forwarded_for`). Entries must parse as addresses or ranges; `*` is refused because it believes any client's header, and whoever means it writes `0.0.0.0/0`. The compose stack pins the web container to `10.211.88.10` on `10.211.88.0/24` and trusts that one address, so a request straight to the API's published port keeps its own address. The Vite dev proxy now sends `X-Forwarded-For` too (`xfwd`).
- **`api_keys.allowed_ips`** (migration `0023`): addresses and ranges, empty or NULL for any. Checked in `authenticate` after expiry and before the rate limit, so a refused address spends nothing; a refusal is 403 naming the address seen (which is what an operator needs to fix a proxy setting) and counts as `dataroute_api_key_auth_total{outcome="address"}`. An IPv4 client on an IPv6 socket (`::ffff:a.b.c.d`) is matched as IPv4. Entries are normalised (a lone address stays bare, host bits are cleared, repeats dropped), at most 100.
- **Editable, unlike permissions** (decided 2026-10-25): networks change, and making a new key means replacing its secret everywhere it is used. `PATCH /api-keys/{id}` changes only `allowed_ips`, takes `api_keys:create` and every permission the key holds (as rotation does: nobody opens up a key more powerful than they are), and is audited `api_key.update` with field names only.
- **What it does not cover:** an allow list is only as good as the proxy list. A proxy left out hides every client behind it, and a range clients can send from, once trusted, lets them claim any address. `e2e/api-keys.spec.ts` checks, through the real web image in CI, that the address the API judges is not the proxy's.

## One organisation per deployment (2026-10-25)

Tenancy was built as an isolation boundary (a `tenant_id` on users, roles, connections, secrets, pipelines, runs, alerts, keys and the audit log, every query scoped by the principal's) but never as a feature: the seed script created `default`, nothing could rename it or make another, and the only trace in the UI was the name in the sidebar. The 2026-06-01 spec's "team/tenant isolation" predates roles; custom roles and restricted connections now do the separating inside one tenant.

Three readings were weighed: one organisation per deployment; teams or workspaces inside one company (memberships, a switcher, roles per workspace); a hosted service for separate companies (a platform operator, provisioning, tenant-scoped sign-in, per-tenant limits, and shared workers reaching customers' databases). The user chose the first: DataRoute is open source and self-hosted, and isolating separate companies is a SaaS product it is not trying to be. Separate companies or teams that must not see each other run separate deployments.

- The isolation plumbing stays: it costs little, is tested, and is what a later workspace model would build on.
- The product calls the tenant **organisation**: `PATCH /organisation` renames it (`organisation:update`, Admin only by default, never grantable to a key, audited `organisation.update` by field name), and `/admin/organisation` is its page. Nothing creates, switches or deletes one.
- Emails stay unique across the deployment, since sign-in is by email alone. With one organisation that reveals nothing; the earlier known limit ("a 409 tells an admin the address exists in some tenant") is moot. Hosting several organisations would need tenant-scoped sign-in, designed with whatever creates them.
- Audit wording added for `organisation.update`, and for `api_key.rotate` and `api_key.update`, which had none and showed as raw action names.

## The key permission catalog is readable by key viewers (2026-10-26)

`GET /api-keys/permissions` lists what any key may hold, with each permission's description. It asked for `api_keys:create`, because only the new-key form used it. The keys page's details dialog shows a key's permissions in words to anyone with `api_keys:view`, so the route now asks for `api_keys:view`. It lists the grantable catalog, nothing tenant-specific or secret.

## Organisation cloud credentials (2026-10-26)

The first part of letting connections sign in with a cloud identity instead of a database password: the credentials themselves, managed at the organisation level. Postgres sign-in through Azure Entra and AWS RDS IAM, then Azure SQL through an Entra service principal, are the next two changes.

Decided with the user:

- **No organisation id.** The tenant's id is the organisation's id; renaming `tenant_id` across every table would change nothing (see "One organisation per deployment"). `cloud_credentials` is keyed by `tenant_id` like everything else.
- **What they are for:** database sign-in through today's connectors. Secret stores (Key Vault, Secrets Manager) and cloud storage connectors were left for later.
- **What is stored:** secrets, not the host's identity: Azure's directory and client ids with a client secret; an AWS access key with a region and optionally a role to assume. A managed identity or instance role was left out: it works only where DataRoute runs in that cloud.
- **Who may use one:** roles per credential, like a restricted connection, and a new one is for admins only. A credential reaches whatever its cloud identity can: anyone who could attach it to a connection could point that connection at any database the identity may sign in to.
- **AWS signing** uses botocore (the `aws` extra, in the API image now and the worker's when connections use it) rather than hand-written SigV4.
- **Proof:** no Azure or AWS account is available to the build, so tests mock the clouds and the user checks real sign-ins before the connector changes merge.

Notes:

- `cloud_credentials:view/create/update/delete`; update also tests, as `alerts:update` sends a test alert. They are never key-grantable: a key that could read or replace a cloud credential would reach past DataRoute into the cloud.
- The secret is in `secrets`, like a connection's password and an alert channel's URL, and never returned. A connection's secret is kept only while every setting is unchanged, because it goes to whatever host is set. A credential's secret goes only to `login.microsoftonline.com` or to AWS, so only a changed client or access key id, whose secret it is, needs it again; a region or a role does not.
- The Azure test asks for an Azure Resource Manager token, which any service principal can get, so it proves the secret without a database or a role assignment. Entra's error descriptions carry trace and correlation ids, on new lines or, as a real answer showed, on the same one; only the reason is kept.
- Checked against the real services with made-up secrets: Entra answered `AADSTS700026` and STS "The security token included in the request is invalid", for a key and for a role assumption, each shown as one readable line.
- Public clouds only: the sovereign clouds have their own sign-in hosts.

## Postgres connections sign in with a cloud credential (2026-10-26)

The second part: a Postgres source or destination signs in with one of the organisation's cloud credentials in place of a password. Azure SQL is the third.

Decided with the user:

- **An Azure token goes only to Azure's Postgres hosts.** A token for `https://ossrdbms-aad.database.windows.net` signs in to any Azure Database for PostgreSQL server the app has a role on, so a connection pointed at someone else's host would hand them a reusable token. The host must end in `.postgres.database.azure.com`; a custom DNS alias for the server is refused. An RDS token needs no such rule: it is a request signed for one host, port and user.
- **SSL mode `require` or stricter**, as the token is the password. Certificate checking (`verify-full`) would need the clouds' CA bundles in the images and a setting for the file; left for later.

Notes:

- **Where the reference lives:** a `cloud_credential_id` column on `source_configs` and `destination_configs` with a foreign key (migration 0025), not a field in the connector's config. The database then refuses deleting a credential in use, as it refuses deleting a connection a pipeline uses; the API's 409 names the connections first.
- **When the token is made:** in `secrets.resolve_connection`, the one step every connect goes through (runs, test, tables, schema, namespaces, pipeline validate and delete), just before connecting, because tokens expire (Entra's within the hour, RDS's in 15 minutes). A session already open stays open after its token expires; the CDC replication connection is opened from the same config moments later, at the start of the extract, well inside a token's life. Nothing is cached.
- **Which connectors:** a connector declares `cloud_database` (`cloud.DATABASES` names the clouds for each); the catalog sends the clouds as `cloud_sign_in`, which the form reads.
- **Who may attach one:** giving a connection a credential, or changing any setting of a connection that has one, is refused (403) unless the actor may use the credential (`cloud_credentials.can_attach`): repointing the host sends the token elsewhere, as repointing sends a stored password, which is why a password must be re-entered then. A rename, or a change of the connection's own access roles, sends nothing anywhere new. An API key may use only a credential open to every role.
- **Password or credential, not both.** With a credential, a stored password the SPA sends back unchanged is dropped and its secret deleted; a typed one is refused.
- **Failures:** a cloud that refuses the sign-in, or can't be reached, is a FAILED run, retried, not `CONFIG_ERROR`: renewing the secret in the cloud, or the cloud answering again, fixes it without touching the pipeline. A config the credential may not sign in to (weak SSL, a non-Azure host) is `CONFIG_ERROR`, as are a deleted credential and another tenant's.
- **AWS region:** an RDS token is signed for the database's region, which an RDS endpoint names (`….us-east-2.rds.amazonaws.com`); any other host is taken to be in the credential's region. With a role set, the role is assumed first and the token signed with its session.
- **Images:** the worker image now has the `aws` extra (botocore), like the API image.
- **Proof:** tests replace Entra and STS, and check the RDS token's host, port, user, region and session token as botocore signs it. No real database sign-in was possible here; `docs/cloud-sign-in.md` is the user's end-to-end check.

## Azure SQL signs in with a cloud credential (2026-10-26)

The third part: an Azure SQL source signs in with an Azure cloud credential.

Decided with the user:

- **DataRoute gets the token**, for `https://database.windows.net/.default`, and hands the driver only that, through `SQL_COPT_SS_ACCESS_TOKEN` (1256: a 4-byte length, then the token as UTF-16-LE, per Microsoft's ODBC docs and sample). The driver's own `Authentication=ActiveDirectoryServicePrincipal` was rejected: it takes the client secret, and the server tells the driver where to sign in, which Microsoft's docs don't say the driver checks. With a token, the secret goes only to `login.microsoftonline.com`, as for Postgres.
- **No User with a credential.** The token names who signs in, so Azure SQL's `user` is hidden and left out; it is still required with a password. The connector declares what a credential replaces (`cloud_replaces`: `user` and `password` here, `password` for Postgres); `secrets.check_sign_in` enforces both directions on save and on every connect, since the schema's `required` can't depend on the sign-in.

Notes:

- **The same rules as Postgres, where the driver allows more.** The server must end in `.database.windows.net` (an Azure SQL token works on any Azure SQL server the app has a user on; a managed instance's host qualifies). Encryption is `Encrypt=yes` with `TrustServerCertificate=no`: Azure SQL's certificates chain to public roots, so checking them needs no CA bundle of ours, unlike Postgres's `verify-full`.
- **ODBC pooling off.** Microsoft's docs warn that unixODBC's pool doesn't tell access tokens apart, so a pooled connection signed in as one identity could be handed to a connect with another's token. `pyodbc.pooling = False` is set before every connect, which takes effect at the process's first; every run opens its own connection anyway.
- **The token never sits in a config.** `resolve_connection` sets it on the connector instance (`connector.cloud_token`) just before `connect()`; the registry makes a fresh instance per use. Postgres moved to the same hand-off, so there is one way: its token was in `password` in the resolved config, which is also what the executor validates and what a driver error could quote back.
- **What the form shows** for each cloud (the host suffix, the database user to create, the encryption setting) is the connector's `cloud_needs`, sent in the catalog, so it lives with the connector rather than in the SPA.
- **Proof:** unit tests check the connection string has no `UID`/`PWD` with a token, the token's packing, that pooling is off at connect, and the API's rules. In CI's `azure-sql` job, which runs the real driver, a made-up token is sent to SQL Server 2022: it has no Entra to check it, so the sign-in must fail at the server (`[SQL Server]` in the message), not in the driver. No real Azure SQL sign-in was possible here; `docs/cloud-sign-in.md` has the user's check.

## An email is one user whatever its case (2026-10-29)

- **What happened:** issue #132, from the 2026-10-28 review. Sign-in looked a user up with `User.email == payload.email`, while its throttle keyed on the lowercased email; create stored the email as typed, and `users.email` is unique only exactly. A user created as `Bob@Example.com` couldn't sign in as `bob@example.com`, and the two could be separate accounts with different roles.
- **The fix:** `schemas.Email` (create) and `SignInEmail` (sign-in) trim and lowercase with pydantic's `StringConstraints`, before the shape check; the seed script validates through `Email` too, so there is one normalization. Migration `0031` lowercases the stored emails and stops, naming them, when two would become one: which account to keep is the operator's call. It strips every surrounding whitespace character with `regexp_replace`, as `str.strip()` does, not `trim()`, which takes only spaces (Copilot's review of #153).
- **Not done:** a unique index on `lower(email)`. Every write goes through the normalization and the migration cleans what was stored, so the plain unique index holds the rule; an expression index would be a second place to keep in step with the model.

## A user changes their own password (2026-10-29)

- **What happened:** issue #136, from the 2026-10-28 review. The only password route was the admin reset, `PATCH /users/{id}` (`users:update`): a Member, or any role without it, could never change their own password, not even one an admin chose at creation; and an admin could reset their own without being asked for the current one.
- **The route:** `PUT /me/password` (`OwnPasswordChange`: `current_password`, and `new_password` as a `NewPassword`), on `current_user`, so an API key gets 403 as on `/me`. It answers 204.
  - A wrong current password is 400, not 401: the session is fine, and the SPA treats any 401 but sign-in's as a lost session and signs out.
  - It shares the sign-in limit's key, `(client address, email)`: a wrong current password is a password guess, and five of them lock sign-in too.
  - It bumps `session_version` and clears this session too: every session ends, and the person signs in again with the new password (below).
  - The write is guarded on the hash and version it checked (409 when either moved): an admin reset landing between the check and the write, made to lock out a leaked password, would otherwise be overwritten by whoever knew the old one. The admin reset counts `session_version` up in the database for the same race the other way, so a change committed meanwhile can't share its version and keep its session. Both found by Copilot's review of #153.
  - The audit log records `user.update` with `{"fields": ["password"]}`, as the admin reset does.
- **The admin reset refuses your own account** (409, naming Change password), as role changes and deletes already do. An API key never reaches it: `users:update` isn't in `KEY_GRANTABLE`.
- **Every session ends, this one included.** #136 asked to keep the current session, and the first version did, by writing the new `session_version` into its cookie. Copilot's reviews of #153 then found that rotation racing the requests still carrying the old cookie: a poll answered after the change got a 401 and signed the SPA out; its response, clearing the refused session, deleted the new cookie; and since Starlette's `SessionMiddleware` re-sends the cookie on every response, one authenticated just before the commit and answered after the change put the old cookie back, from any tab. Each patch left another order. The user chose to end every session instead: no cookie rotates, so nothing can race it, at the cost of signing in again with the password just chosen. Keeping the session by a per-session id kept in the database was the alternative, rejected for a new column and more code.
- **The SPA:** Change password at the foot of the sidebar (an icon with its name beside it in the rail) opens a three-field `ConfirmDialog` (current, new, confirm); success calls `AuthContext.passwordChanged`, which shows sign-in with the reason, and a poll's 401 arriving after it doesn't replace that reason. `MIN_PASSWORD` moved to `web/src/lib/password.ts`, with the note and readiness check both password dialogs share; the Users page offers no Reset password on your own row.

## Names are trimmed, fit their column, and a connection's is its own (2026-10-30)

- **What happened:** issue #131, from the 2026-10-28 review. Pipeline and connection names were plain `str`: a blank name, or one of only spaces, was stored, and one past its `String(255)` column was a 500 on Postgres and stored whole on SQLite, under the tests. A pipeline's `stream` and a role's `description` had the same hole. Alert channels and cloud credentials trimmed in the route and checked blankness there, each with its own type.
- **The fix:** one set of types in `schemas.py`: `Name` (trimmed, 1 to 255) for pipelines and connections, `ShortName` (trimmed, 1 to 100) for alert channels and cloud credentials, replacing their own aliases and the routes' `.strip()`; `Stream` and `RoleDescription` cap at their columns. A refusal is a 422 naming the field. The SPA's name inputs take the same `maxLength`.
- **Connection names are unique per organization** (`uix_connection_tenant_name`): the wizard's pickers and the pipeline page tell connections apart by name alone. A clash is a 409 naming it, on create and on rename. Migration `0032` renames the connections that already share a name before adding the constraint: in each organization the oldest keeps it and each later one takes the next free `name (n)`. Renaming, not stopping as `0031` does for emails, because which connection keeps a name loses nothing: both still work, and an admin can rename them after.
- **Organization, API key and role names** moved onto the same types (`Name`, `ShortName`, and `RoleName`, 1 to 60), from a strip-and-check in each service that answered 400 with its own message ("Name the organization", "Name the key", "A role name is 1 to 60 characters"): one rule, so a bad name is a 422 everywhere. `roles._clean_name` keeps only what a type can't check, a clash with another role or a built-in one, ignoring case.
- **Not done:** names already stored blank or padded stay as they are; a wizard's suggested name (`source → destination`) longer than 255 isn't cut, and Create answers the 422.

## A pipeline's retries can be set (2026-11-04)

- **Was:** issue #128, from the 2026-10-28 review. `Pipeline.max_retries` (3) and `retry_delay_seconds` (60) drive the scheduler's retry rule, the failure alert, the reclaim rule and the runs table's "attempt x of 4", but neither was in `PipelineCreate` or `PipelineUpdate`, so every pipeline retried three times from a minute.
- **Now:** both are on create, update and `/pipelines/validate`, returned on `PipelineOut`, and set on the wizard's Schedule step, in the edit form and shown on the pipeline page. The bounds, chosen with the user:
  - `max_retries` 0 to 10 and `retry_delay_seconds` 1 to 3600, strict integers (`MaxRetries`, `RetryDelay`; 422);
  - the wait doubles with each attempt, so the last retry waits `delay × 2^(retries − 1)`, which may be at most 24 hours (`_check_retries`; 400, checked against the saved other half on an update). Past a day a failure would sit unretried and unreported: the failure alert fires only once retries run out. Ten retries then start at most 168 s apart; five can start an hour apart.
- **Not a behavior change:** like the schedule and the time limit, an edit is allowed while a run is in progress. The scheduler reads both when a run fails, and a retry already queued keeps the `scheduled_for` it was given.
- **The SPA's copy:** the defaults and bounds are constants in `web/src/lib/schedule.ts`, paired in the root CLAUDE.md, so the form refuses what the server would before Create or Save.

## A turned-off alert channel sends no test (2026-11-07)

- **Was:** the SPA disabled **Send a test alert** while a channel was turned off, but `POST /alerts/channels/{id}/test` sent one anyway, so an API key or a script could post to a channel its owner had turned off. Found by Copilot on #188, whose guide wording ("a turned-off channel sends none") the API didn't bear out; the wording was narrowed then.
- **Now:** `api/alerts.send_test` refuses it, 409, before decrypting the URL, sending or recording anything, as the UI-hides, API-enforces rule has it. Testing a channel before it goes live means turning it on to test it; the SPA already required that.

## A run's checkpoint shows a summary of its discovery (2026-11-08)

- **Why:** #207, found reviewing #201. Every run the API returns carries its `checkpoint_data`, the list endpoints included (50 runs a page by default), and the SPA prints it in a run's expanded row. A Blob Storage folder's `discovery.seen` lists every file read in the last 10 minutes, about 117 bytes a file: about 1.2 MB for a folder taking 1,000 files a minute, fetched again on every poll of the Runs page and the pipeline's run history while a run is in flight, and thousands of lines of file names in the row. #206 left one copy a pipeline (the latest checkpoint's); this is about that one.
- **Now:** run responses pass a checkpoint's `discovery` through its source's `discovery_summary` (`api/runs._checkpoint_view`). Blob Storage's replaces `seen` with `seen_files`, how many files it holds, and keeps `newest` and the change feed's `from` and `columns`. Every other source shows its `discovery` whole (the default), and a connector no longer installed shows none rather than all. The watermark, `resume` and a change read's position are shown as before.
- **The source says, not the API:** `discovery` is the source's opaque part of the checkpoint (the executor never reads inside it), so the source summarizes it, beside `stream_place`. A rule in the API such as "lists become counts" would read a shape it doesn't own.
- **Considered:** leaving `discovery` out of run responses, the smallest change. Kept as a summary because `newest`, the newest file read, is the one fact an operator checks when a folder seems behind.
- **Cost:** one more query a page of runs, for the source connectors of its pipelines.
- **API change:** a client that read `discovery.seen` from a run gets `discovery.seen_files` instead. Nothing in the SPA read it, and the edit form takes the saved columns from its own route (`_saved_discovery`), which is unchanged.

## A role is a grant of what is restricted to it (2026-11-11)

- **Found in** the project review (#265), reproduced: the two rules "nobody grants what they don't hold" and "a connection's `access_roles` gate its credentials" were each sound and never met. The first compared permission sets only; the second is a grant by role id, which no permission shows.
- **The path:** a Helpdesk role (use connections, manage users) was refused on a connection restricted to Finance, then created a Finance user, whose permissions are a subset of its own, signed in as them and used the connection. Resetting an existing Finance user's password, or moving a third user into Finance, did the same. A cloud credential restricted to a role was reached the same way.
- **The rule now** (`roles.reaches_no_further`, called by `role_for_grant` and `users._not_more_powerful`): a user who isn't an administrator can't put anyone in, or reset, re-role or delete an account of, a role that is listed in the `access_roles` of a connection or cloud credential their own role isn't listed in. Their own role is always allowed. Granting Admin counts as reaching every restricted one.
- **The refusal names nothing:** the actor may not hold `connections:view`, so the 403 says only that the role can use connections or cloud credentials theirs can't.
- **Cost:** one query per model on each of those four actions, reading only the restricted rows' `access_roles`.
- **Not covered:** an API key's `connection_ids`, which lists only connections its maker can use and is checked when the key is made.

## The sign-in limit counts an attempt before it checks it (2026-11-11)

- **Found in** the project review (#268), reproduced: `authenticate` read the limit, ran the password check (argon2, tens of milliseconds), then recorded the failure. Forty wrong passwords sent at once all read "no failures yet": 40 answers of 401 and none of 429, where the limit means five. `PUT /me/password` had the same shape.
- **Now** `LoginThrottle.take` counts the attempt under its lock before anything is checked, as `KeyRateLimit.take` already did, and a correct password takes the count back (`reset`). A correct password offered while five wrong ones are still counted is refused, as before.
- **Bounds:** sign-in took an email and a password of any length, and the limit kept each email whole as a dictionary key for fifteen minutes (a 2 MB email was reproduced as a 2 MB key). `SignInEmail` is capped at 320 as `Email` is, and an offered password at 1,024 as `NewPassword` is; neither longer one could match an account. Both limits now keep at most 10,000 keys, the oldest going first: a flood of new emails costs its sender bounded memory, and each guess it frees on another key costs it thousands of requests.
- **Review of #338 (Copilot):** two faults in that cap. Once the expired keys were pruned the table could be under the cap, and the slice that drops the overflow then had a negative end, which deleted live counters instead of none; the overflow is clamped at zero. And the key rate limit only pruned expired keys, so more than 10,000 live keys in a minute still grew it; it now drops the oldest too, as the sign-in limit does.
- **Still true:** the limits are in-process, so each API replica keeps its own count.

## A role named in an access list can't be deleted (2026-11-12)

- **Found in** the project review (#266), reproduced for connections on SQLite, by trace for cloud credentials. `delete_role` refused only a role users hold. Deleted while a connection or cloud credential was restricted to it, its id stayed in `access_roles`; `check_access_roles` refused any id it didn't know, and both forms send the stored list back with a box only for roles that still exist. Every save failed with "Unknown roles" until the connection was opened to everyone.
- **Now** the delete is refused (409) naming each connection and cloud credential restricted to the role, as a role users hold is. Chosen over removing the id in the delete's transaction: that would change who can use a connection without anyone asking for it.
- **And `check_access_roles` drops** an id that is in the stored list and no longer a role, when it is sent back, for lists left by earlier deletes and for a delete that lands between a save's check and its commit (nothing locks the two against each other). An id that was never stored is still refused.
- **The SPA is unchanged:** it still sends the stale id; the server drops it. Not tested in the forms themselves.

## Create and pre-flight take one request model (2026-11-12)

- **Found in** the project review (#271), reproduced for `type_change`, by trace for the rest. The same class as #134, in fields added since: `PipelineValidateRequest` had no `type_change` or `run_timeout_seconds`, so pre-flight ignored a value create refused, and its `if payload.stream:` took a blank stream as one and went on to connect, where create answers "stream is required".
- **Now** both models extend `schemas._PipelineSpec`, which holds every field they share; only `name` and `description` are create's alone, and a test fails when a third appears. `validate_pipeline` runs create's `type_change` and blank-stream checks.

## User-set names and paging are bounded where they arrive (2026-11-12)

- **Found in** the project review (#269), each case accepted in a TestClient run on SQLite; the 500s on Postgres are reasoned (psycopg2 refuses a NUL in a string parameter, and an offset past bigint is out of range), not seen.
- **Paging:** `offset` was clamped only from below. `api/paging.page` is now the one rule for `/runs`, `/pipelines/{id}/runs`, `/audit` and `/alerts/deliveries`, clamping both ends of both values. The issue suggested a 422; clamping was already the tested rule for `limit` and a negative `offset` (`test_out_of_range_paging_is_clamped_like_the_runs_list`), so the upper end follows it.
- **Names of ours** (`Name`, `ShortName`, `RoleName`) refuse control characters, a NUL among them.
- **Names of the source's and the destination's** (`Stream`, `ColumnName` for `primary_key_columns` and `read_config.cursor_column`, `Namespace` for a new namespace) are bounded at 255, never blank, and refuse control characters. They are not trimmed, although the issue suggested it: `" id"` is a legal column name and trimming would name another column. A `cursor_column` that isn't one is a 400 from `_check_read_config`, since `read_config` is a dict.
- **A pipeline's description** is at most 2,000 characters and holds no NUL: every pipeline list returns it. The limit is ours; nothing was measured.
- **Query parameters:** `namespace` is at most 255 characters and the Catalog's `name` 1,024, as `under` and `search` beside them, since a Delta table's name is a folder path.
- **A blank new namespace** is now a 422 from the model, before the connect; it was the connector's 400 after it.
- **Not done:** `read_config.columns`, `target_config` and connection settings are dicts checked by their own validators and were not in the issue.

## A run is read by its id, and run lists filter by time (2026-11-12)

- **Found in** the project review (#272), from the route table. `POST /pipelines/{id}/runs` returns a run's id and `POST /runs/{id}/cancel` takes one, but the only reads were the two paged lists: a script that queued a run had to page a list and search for it.
- **Now** `GET /runs/{run_id}` (`runs:view`) returns the run exactly as a list item (`_serialize_page`), so `retry` and the checkpoint view match. The run lists take `queued_after` (inclusive) and `queued_before` (exclusive), so windows laid end to end neither miss nor repeat a run, and `status` may be repeated. A time with no offset is UTC.
- **Not added:** single reads of users, roles, API keys and alert channels, which the issue left as a question. Nobody has asked for them.

## A pipeline list reads each latest run by one index probe (2026-11-12)

- **Found in** the project review (#273), by reading. `_latest_runs`, behind `GET /pipelines`, `GET /pipelines/{id}` and `GET /flow`, ranked every run of every pipeline listed with `row_number()` and kept rank 1, so each call read all the run history retention keeps, and the Pipelines page polls it while a run is active.
- **Measured** on PostgreSQL 16 with 200 pipelines of 2,500 runs each (500,000 runs, rows about 950 bytes wide), best of three: 1,058 ms and 504,826 buffers before; 2.4 ms and 2,805 buffers after. Both return the same 200 runs.
- **Now** a correlated `ORDER BY queued_at DESC, id DESC LIMIT 1` per pipeline, the shape retention's `_protected_runs` and the scheduler's `_latest_run` already use, read through `ix_pipeline_runs_pipeline_queued`.
- **Left open in #273:** `limit`/`offset` and filters on `GET /pipelines`, and one list shape and one id and timestamp form across the API. Each changes what integrators get back, and needs deciding first.

## stream-folders refuses a slash in `search`, and asks the connector before it connects (2026-11-12)

- **Found in** the project review (#270), reproduced against `list_stream_level` with a fake service and through the route. The folder picker's two rules, no hidden folder and no folders inside a Delta table, were checked on `under`, while the listing's prefix is `under + search`: `search=sales/` listed a Delta table's partition folders as streams and `search=_tmp/` a hidden folder's. Not a leak (the caller had passed `require_use`), and the SPA never sends a slash there.
- **Now** `list_stream_level` refuses a `search` holding `/` (400, through the route's "Could not list folders").
- **And** the route answers "This connection lists its tables whole" from the registry's connector, before resolving secrets or connecting: for an unreachable Postgres database it had answered the connect's error.

## A refusal no longer says to repoint a pipeline (2026-11-14)

- **Found** while clearing the same wording from the SPA (#282). Two refusals told the user to "delete or repoint" pipelines: deleting a connection pipelines use, and dropping a table other pipelines write. A pipeline's stream, connections and target can't change after it is made, so there is nothing to repoint.
- **Now** both say to delete them.

## A connection names the pipelines that use it (2026-11-14)

- **Asked for in** the project review (#287). Deleting a connection in use is refused and editing one can restart pipelines, and which pipelines were involved was learned only from the refusal or the dry run.
- **Now** every connection answer carries `pipelines`: the id and name of each pipeline reading or writing through it, in name order.
- **Only for someone who may see pipelines.** Without `pipelines:view` the field is null, as the Catalog's `pipelines_shown` is false: an empty list would say "no pipeline uses it", which they can't check and which may be untrue.
- **One query for a list** (`connections.pipelines_using`), grouped in Python, never one per connection.
- **In the SPA** the connections list has a Pipelines count, linked to the pipelines list filtered to that connection, and the delete dialog names the pipelines and offers no Delete while there are any. The server still decides: the refusal stands for a pipeline made in between.

## Filters on the pipelines, audit and sent-alerts lists (2026-11-14)

- **Asked for in** the project review (#290), with the pipelines filters carried over from #273.
- **`GET /pipelines`** takes `status` (`ACTIVE`, `PAUSED`, `DISABLED`) and `name` (part of a name, any case). The answer stays a bare array, whole: #273 decided the list is bounded and its shape never changes. The filters are for a caller that wants part of it; the SPA has every pipeline already and filters them itself.
- **`GET /audit`** takes `who` (part of the name of whoever acted, an email or an API key's name), `since` (inclusive) and `until` (exclusive), beside `action`. `who`, not `actor`: `actor` is the caller in every route.
- **An audit event says whether its target is still there** (`target_exists`), for a pipeline, a connection and a role, the kinds with a page of their own; null for the rest. The SPA links a target only on true: it may never list another resource to find out, and a link to a deleted pipeline opens "not found". One query per kind for the page of events.
- **`GET /alerts/deliveries`** takes `status` (`pending`, `sent`, `failed`), and `total` counts what matches.
- **Typed text is matched literally** (`autoescape=True`): a `%` or `_` in a name is itself, never a pattern. An unknown status is a 422, as an unknown enum is everywhere.
- **No export route.** The audit log's CSV is built in the browser from the paged list. A route that streams a file has no response model, which every route here declares, and the paged list already serves a script.

## Review of #364 (Copilot): a prefix matches table names, never their files (2026-11-14)

- `list_tables(namespace, prefix)` on the Delta destination narrowed the blob listing and took every table found in it, so `raw/plain/_delta_log/` returned the table `raw/plain`, whose name doesn't start with that. The tables found are filtered by their own path too, as Postgres and SQL Server filter their names.

## Review of #364 (Copilot), fourth pass: an audit event says whether the caller may use its connection (2026-11-14)

- **Raised as** a mismatch between a link's visibility and connection-specific access: the audit log linked a connection to its edit page for anyone holding `connections:update`, but a connection restricted to other roles has no edit page for them.
- **Decided** by the owner: links the viewer has no access to are shown as plain text; the event stays in the log. An audit log that hides rows is no longer the record of what happened.
- **Now** a connection's event carries `target_usable`, the caller's own `connection_access.can_use` for it, in one query for the page; null for every other target. The SPA links a connection only when it exists, the viewer may edit connections, and it is not marked unusable. Pipelines and roles were already linked only on their own permission.

## Single sign-on through OpenID Connect (2026-11-19)

- **Asked for by** the adoption review (#422): sign-in was email and password only, and a tool that holds production database credentials fails most security reviews on that alone. The entry above from the first design ("OAuth/SSO is a later add") held: `deps._session_user` reads the session whatever route set it, so nothing past the sign-in routes changed.
- **Decided by the maintainer**, each the recommended choice of those put to them:
  - **Existing users only.** A sign-on signs in the user whose email the provider gives. Nothing creates a user or sets a role from a claim: access stays an admin's act in Ferryman, and being in the directory grants nothing. Created-on-first-sign-in and roles from a group claim were the alternatives; each moves control of access to the provider.
  - **A setting turns passwords off, except for named accounts** (`FERRYMAN_PASSWORD_SIGN_IN_EMAILS`). SSO-only with no way back locks every admin out when the provider is down or its settings are wrong; always-both fails the reviews that ask for SSO only.
  - **The provider is `FERRYMAN_*` settings**, not a page in the web app: one organization per deployment, the client secret from the operator's secret manager like the others, and no form through which a wrong entry locks people out.
- **OpenID Connect, not SAML:** one implementation covers Microsoft Entra ID, Okta, Google and Keycloak. Authorization code flow with PKCE, a state and a nonce, as a confidential client.
- **The flow's state lives in the session cookie**, which is signed, not encrypted: the browser can read its own state, nonce and PKCE verifier, and can't forge them. The verifier guards against a code stolen from another browser, which never holds this cookie. Nothing is stored server-side, so any API replica can answer the callback.
- **PyJWT checks the ID token.** `cryptography` was already a dependency, and the check could have been written on it, but a hand-written JWT verifier is where algorithm-confusion faults come from. Only asymmetric algorithms are allowed; a token signed `HS256` with the client secret, and an unsigned one, are tests.
- **`email_verified`:** `false` is refused; absent is accepted. Microsoft Entra ID sends no such claim, and refusing its absence would rule Entra out. The risk that leaves, an account at the provider carrying someone else's email, is the provider's and the operator's to close: the guide says to use the issuer of one's own tenant, never one shared by every customer.
- **A password refused by the limit is answered as an unknown email is**, at the same argon2 cost: a different answer would tell a guesser which emails are the kept accounts. The sign-in page says, beside the form, that a password works only for those accounts.
- **Requests to the provider** go as alert webhooks do: HTTPS only, the host through `check_endpoint`, the connection to the address checked, no redirects, the answer bounded at 1 MiB. The issuer is the operator's, not a user's, so this is consistency more than defense; it also keeps a discovery document from pointing the API at the metadata address. The issuer must be `https://`, which rules out a local Keycloak over plain http.
- **`FERRYMAN_PUBLIC_URL` is now the API's too.** The redirect URI is that URL plus `/api/auth/sso/callback`: the API is reached under `/api` behind the web image, and can't know its public address otherwise. The API refuses to start with an issuer and no public URL.
- **Both routes answer with redirects, refusals included.** They are browser navigations, so a JSON error would be a dead page. The sign-in page gets a code (`no_account`, `unverified`, `denied`, `failed`), never the provider's words or the email; the reason is logged.
- **The sign-in's audit event carries its method**, for password sign-ins too, so the log shows who used a kept password.
- **Left out:**
  - A user without a password. Adding a user still requires one, unused where passwords are limited (in the guide's limits).
  - Back-channel logout and sign-out at the provider. A user removed at the provider keeps their Ferryman session until it expires.
  - `client_secret_jwt`, `private_key_jwt` and a public client: `client_secret_basic`, or `client_secret_post` when that is all the provider lists.
- **Checked:** the engine's tests run the whole flow against a stand-in provider that signs tokens with its own RSA key (`tests/api/test_sso.py`). **Not checked:** any real provider, the release compose file's new variables (no Docker here), and the page in a browser.

## Review of #436 (Copilot): four faults in single sign-on (2026-11-19)

- **An `azp` naming another client was accepted with one audience.** The check ran only for several audiences. Core 3.1.3.7 asks for both: with several audiences an `azp` must be there, and wherever one is there it must be ours. Now both.
- **A state that isn't ASCII was a 500.** `secrets.compare_digest` raises `TypeError` on such a `str`, and the callback catches only `SsoRefused`. The state and the nonce are now compared as bytes (`sso._same`).
- **The callback's code and state were in the access log.** uvicorn logs the path with its query. A filter on `uvicorn.access` replaces that path's query (`sso.CallbackQueryFilter`). The values work once and need the session cookie and the client secret beside them, so this is hygiene, not an open door. **Not done:** the web image's nginx logs the same address. An exact-match `location` with `access_log off` would do it, but its `proxy_pass` could not be run here (no Docker, no nginx), so it is left to the maintainer; the guide says what those logs hold.
- **The limits page said changing a user ends their session.** Only a delete or a password reset does (`session_version`); a role change doesn't. The page now says so. Whether a role change should end sessions is a separate question, not answered here.
- **The nginx half, done the same day** at the maintainer's word. `web/nginx.conf.template` gives `/api/auth/sso/callback` an exact-match location: proxied as `/api/` is, logged with a format that has the path and no query (`no_query`), so the line stays and only the code and state go. Not `access_log off`, which would drop the request from the log altogether. Run against a local nginx 1.24 and a stub upstream: the query reached the upstream whole, the log line had none, and `/api/runs?limit=5` kept its own. `check-image.sh` asserts all three in the image, which is nginx 1.30 and was not run here. A proxy the operator puts in front is theirs to configure; the guide says so.

## A connection is checked before it is saved (2026-11-22)

- **Asked for** (#288, first filed from a review on 2026-11-11 as a Test button): the check is part of saving. Creating or editing a connection opens a dialog that checks it; a failed check prevents the save and leaves the form as typed; the check is that it connects and that its credentials may do what its role needs; it changes nothing in the database; every edit of a connection runs it; the list's Test runs the same.
- **A route that checks and saves nothing,** `POST /connections/check`, and not a check inside create and update (confirmed by the maintainer): inside the save it would connect while holding the connection's row lock, for up to ten seconds a role, and would refuse every connection whose database the API can't reach yet, which a script setting connections up ahead needs, as do the tests' and the guide's own fixtures. So the app always checks and the API still saves what it is sent.
- **Its secrets are the save's.** A create's are as typed; an edit's go through the same merge and the same `_store_secrets` guards (`connections._edited`, now shared with the save): a stored secret only for the connection it belongs to and only while no other setting changed, so the check never sends one to a host just typed. They are stored in the transaction as a save stores them, resolved, and the transaction rolled back before any connector connects: nothing is stored and no lock is held while it does.
- **Who:** `connections:create` for a new connection, `connections:update` and the connection's own access for an edit. Not `connections:test`, which neither implies: the check is part of saving. Creating gives no right to an existing connection's check, which connects with its stored secret.
- **A bounded number a minute for each caller** (20, `throttle.CONNECTION_CHECKS_PER_MINUTE`), counted first: the route connects to a host the caller typed. Every connect still passes `check_endpoint`. Not audited, as Test is not: nothing changed.
- **What a connector answers:** `access_checks()` on both bases, on a connected instance, each an `AccessCheck` (what was asked, in words; passed, failed with why and the granting statement, or not checked with why). Read-only by rule, as `cdc_prerequisite_problems` is.
  - *Postgres:* usage of the connection's schema, then reading its tables or creating tables in it (`has_schema_privilege`, `has_table_privilege`). Tested on real Postgres, the catalog compared before and after.
  - *SQL Server:* `HAS_PERMS_BY_NAME` for reading the schema, or `CREATE TABLE` and `ALTER` on it. A user sees only objects it holds a right on, so "sees no table" is the failure. Tested on a real server in the worker image.
  - *Snowflake:* not checked for what the role may create. The grants would have to be read through the role hierarchy, unproven against a real account from here; its connect already refuses a database or warehouse the role may not use.
  - *Delta destination:* not checked for writing, which storage can't be asked without a write. *Blob Storage and Cosmos DB sources:* connecting reads them.
- **"Not checked" does not block** (confirmed): shown, and the save is the person's.
- **Test answers the same checks** beside its `ok` and `error`, and now closes its connector with `close_quietly`, as the rule always said.
- **Not done:** the check of the one table a pipeline will read (pre-flight has it); Snowflake's grants.
- **From the branch's review** (2026-11-22):
  - *SQL Server's source check passed on any table the user could see,* and any right on a table shows it. It now asks `HAS_PERMS_BY_NAME(…, 'OBJECT', 'SELECT')` of each, and fails when the user sees tables and may read none. Tested with a user holding only INSERT.
  - *A panic inside a connector's library* (a `BaseException`, as delta-rs raises) was a 500 from the check; it is a failed check, as it is a failed run in the executor.
  - *The token of a cloud credential is fetched while the secrets are resolved,* before the rollback: "nothing connects with the transaction open" is true of the connectors, and the rule line now says which.
  - *Test now answers `ok: false`* for a connection that connects and lacks a right, where it answered true. Meant, and a change for a client that reads it.
  - *The route's row in the permission table is the least it needs* (`connections:view`); what more is decided in the route, from the body, and tested in `test_connection_check.py`.
- **From Copilot's first review of #485** (2026-11-22): SQL Server's source check passed on the schema's SELECT right alone, though a DENY on a table outweighs it. It passes on the schema's right only when every table it sees is readable (or there is none). **A limit, measured and kept as a test:** a table the user is denied and holds no other right on is hidden from it in `sys.objects`, so a schema of those cannot be told from an empty one by the connection; the pipeline's own check names the table.
- **From Copilot's second review of #485** (2026-11-22), each a failing test first:
  - *A source granted some columns of a table was refused.* Both databases asked for the whole table's SELECT. PostgreSQL asks `has_any_column_privilege`; SQL Server also asks each visible column. Which columns a pipeline picks stays the pipeline's check.
  - *A SQL Server destination passed on the rights to create a table alone.* A table made in a schema belongs to the schema's owner, so its maker may not fill it: shown on a real server (the INSERT is refused), then asked for as a second check, `SELECT`, `INSERT`, `UPDATE` and `DELETE` on the schema, with a GRANT for the missing ones. **An operator whose destination user held only CREATE TABLE and ALTER** now sees that check fail on the connection's next edit; such a destination could not have run.
- **A right only some pipelines need is a warning, not a failure** (2026-11-23, from Copilot's review of #489 and confirmed by the maintainer): 0.35.0's SQL Server destination check failed on any of SELECT, INSERT, UPDATE and DELETE, and so refused a user whose APPEND pipelines with IGNORE had been running: those issue no UPDATE and no DELETE (read from `AzureSqlDestination.merge_to_final` and `apply_changes`: UPDATE is MERGE's, a soft delete's and a refilled column's; DELETE a hard delete's). The connection can't know what its pipelines will do. It fails on SELECT and INSERT, which every write needs, and answers a fourth outcome, `warning`, for the other two, with the GRANT; a warning never makes `ok` false, and the app waits for the person as it does for what is not checked. **Wrong before this:** the 0.35.0 changelog and what the maintainer was told ("such a destination could not write") said too much; #489 corrects the changelog.
- **From Copilot's review of #490** (2026-11-23): the warning's words exempted an append-only pipeline from UPDATE outright, though a rebuilt column's refill (`_refill`, in any write mode) issues one; the decision above already listed it and the message did not. The message and the guide say "until a column is rebuilt".

## Connections and pipelines as files: the format and `export` (2026-11-23)

- **Asked for** (#425): pipelines and connections kept as files, reviewed in a pull request, promoted between deployments, rebuilt from a repository. The design is `docs/superpowers/specs/2026-11-23-pipelines-as-files-design.md`; this is its first part, and the parts that change a deployment (`plan`, `apply`) follow.
- **A command over the API, in the engine package** (chosen by the maintainer over a separate client package and over plan and apply as API routes): `ferryman`, module `ferryman.cli`. Its version is the server's, the files are checked by the API's own models, and permissions, validation and the audit log apply unchanged. A separate, lighter client can be built later on the same format.
- **Its two dependencies are an extra of their own,** `cli` (`httpx`, PyYAML), installed by `Dockerfile.api` alone. The design said core dependencies; the maintainer's concern was the images' size, and the worker and scheduler images have no use for them. Measured: the API image went from 990 MB to 991 MB.
- **The file is the create body with names:** connections, the cloud credential and the access roles by name, since an id means nothing in another deployment. Access roles are written sorted by name: the API keeps them in the order of their ids.
- **A secret is `{ env: NAME }`,** never a value, and only on a setting the connector's schema marks `x-secret`: a literal there is refused, and so is `{ env }` anywhere else. While a file's settings are checked, a placeholder stands where the secret is named; a test holds every connector's secret settings to a plain string, so the placeholder always passes.
- **Checked with the API's own code:** `ConnectionCreate` and `PipelineCreate` (a placeholder id where a name stands), `connection_schema`, `validate_connector_config` and `check_sign_in`. The allowed keys are the models' fields, so a field added to the API is one a file may hold. Unknown keys are errors, which pydantic alone would ignore.
- **A key written twice in a mapping is refused.** PyYAML keeps the last and says nothing, and a file would then hold a setting nobody reading it sees applied.
- **An error never carries what was typed.** A YAML error is its line and PyYAML's short reason, never its text, which quotes the line; a pydantic error is its place and message, never its input.
- **Export leaves out a pipeline's setting at the API's default** (read from `PipelineCreate`'s fields), writes a connection's `config` whole (the server's "settings changed" test is literal, so a dropped default would later read as a change and demand every secret), and writes `status` only when it is not `ACTIVE`.
- **A usage error exits `1`,** not argparse's `2`, which the design keeps for a plan with changes: a CI step must not read a typo as one.
- **Run from the built image against a deployment of 738 connections and 283 pipelines:** every file written loaded back valid.
- **Not done here:** `--json` for export (its result is the files); a server version check (the command ships in the server's image).
- **From the branch's review** (2026-11-23, a fresh reader before the pull request), each a failing test first:
  - *A secret's variable could pass to another connection.* Two names that gave one variable were told apart by a number in name order, so a connection made later took the variable an environment already set for another, and `apply` would have sent it that password. A variable is now named from its own connection and setting alone, and names that come out alike each get a mark from a hash of their own name.
  - *A connector's refusal of a setting quoted the value* (jsonschema's message), so a secret pasted on the wrong line was printed back. The file's check now says the setting and the rule (its type, its choices, its range), and keeps jsonschema's words only for a missing or unknown key.
  - *A merge key (`<<`) could set a key twice,* past the twice-written check. It is refused: no file needs one.
  - *YAML 1.1's booleans:* a column named `no`, `on` or `off` became a boolean. Only `true` and `false` are.
  - *A name of 255 characters failed the export half-way* (a file name too long). A file's name is cut to 200 bytes.
  - *Smaller:* a variable is never one the command or the server reads (`FERRYMAN_…` gets `CONNECTION_` before it); an address that isn't one, a redirect and a JSON answer that isn't a list are each said, never a traceback; hidden directories aren't read, so a repository's own `.github` is left alone.
  - *Left for `apply`:* a test that sends an exported document back through the create routes. The reviewer did it by hand and it held; the names-to-ids step it needs is `apply`'s.
- **From Copilot's first review of #492** (2026-11-23), each a failing test first:
  - *The variable's mark still depended on which connections existed.* The fix above marked two alike only while both existed: delete one and the other took the plain name, which an environment still set to the deleted one's password. A variable is now a function of its own connection and setting alone: plain when the connection's name is lowercase letters, digits and underscores (then the name is the variable, letter for letter), and always marked otherwise. Many real names (`Demo database`) are therefore marked; a readable name that could later be read for another connection was the worse trade. The mark on names that still come out alike (`a_b`'s `c` and `a`'s `b_c`) stays as a backstop.
  - *PyYAML's short reason quotes too:* an undefined alias and an unknown tag are named in it. A YAML error is now one of our own sentences by its kind (not valid YAML, an alias, a tag), with its line; only our own refusals keep their words.
  - *An export of nothing into a directory that did not exist made no directory,* so what it wrote could not be read back. The directory is always made.
- **From Copilot's second review of #492** (2026-11-23): the plain form was still not one name per pair (`crm` and `crm_`; `warehouse`'s `private_key` and `warehouse_private`'s `key`; `ferryman_api` and `connection_ferryman_api`), and the backstop for those again depended on which existed. The name is now a function of the one pair, with no look at any other, and its two forms cannot meet: plain is `CONNECTION__SETTING`, only where both are lowercase words joined by single underscores, so the one double underscore is where they meet; every other name has no double underscore and ends in its mark. Tested on those pairs directly (`test_no_two_secrets_share_a_variable_whichever_exist`).
- **From Copilot's third review of #492** (2026-11-23), two it had missed, each a failing test first:
  - *Eight digits of mark were too few:* it named two valid connection names that clean to one variable and share their first eight (checked: both `fc718620`). Sixteen now.
  - *An error about the request can quote its headers:* a key with a newline in it makes httpx refuse the header and say what it was. A key that is not visible ASCII is refused before any request, and whatever a transport error says has the key struck from it.
- **From Copilot's fourth review of #492** (2026-11-23), two remarks in its summary with no issue filed:
  - *A built-in tag on a value it can't read* (`!!int`, `!!float`, `!!timestamp`) raised Python's own error, which quotes the value, as a traceback. Whatever PyYAML raises that is not its own error is now "not valid YAML".
  - *A pipeline whose accepted losses number more than 1,000* exports a list the loader refuses, since the create body takes 1,000. Left: it is the API's limit on one request, and what to do past it (send them in parts, or raise the limit) is `apply`'s to decide, where the list is sent. Until then the loader says which pipeline and that the list is too long.
- **From Copilot's fifth review of #492** (2026-11-23), a remark in its summary with no issue filed: the twice-written refusal named the key, and under a secret setting a key may be what someone typed for the secret. It says the line and not the key.
- **From Copilot's sixth review of #492** (2026-11-23), a remark in its summary with no issue filed: file names that came out alike were told apart by a number in name order, so a forced export after another object appeared wrote one object under a second name beside its old file, and the directory then held it twice and was refused. A file's name is now worked out from its object's name alone, as a secret's variable is: plain where the name is the file's name on any disk (lowercase ASCII, nothing replaced), otherwise with a mark of its own.
- **From Copilot's seventh review of #492** (2026-11-23): a plain file name could be another object's marked one (`a b`, and a connection named `a-b-` and that mark), and the second was written over the first with both reported. A name that ends like a mark is never plain, and `write` works out every path before writing any and refuses two objects on one file, whatever the naming comes to.
- **From Copilot's eighth review of #492** (2026-11-23), a remark in its summary with no issue filed: a connection named `con`, `nul` or another name Windows keeps for a device would be exported as a file that can't be made or checked out there. Such a name is never plain.
- **From Copilot's ninth review of #492** (2026-11-23), a remark in its summary with no issue filed: the marked form of `con.eu` was still `con.eu-…`, and Windows reads what is before the first dot as the device. That dot becomes `-` in such a name.
- **From Copilot's tenth review of #492** (2026-11-23), a remark in its summary with no issue filed: an export is three requests, not one moment, so a connection renamed between them left a pipeline naming a connection no file had, and the export said it was done. A pipeline whose connection was not among those just read stops the export, saying to run it again.
- **From Copilot's eleventh review of #492** (2026-11-23), a remark in its summary with no issue filed: the check above went by name, and a name can pass to another connection between the requests, putting the pipeline's file on that one's settings. A pipeline's connection is found by its id among those read and must have the name the pipeline's answer gives it.

## Connections and pipelines as files: `plan` (2026-11-23)

- **The second part of #425:** `ferryman plan <directory>` says what applying the files would do and changes nothing.
- **A file is compared with the document export makes of the same object,** never with the API's row: one normal form, so an export planned back is empty by construction. Run against a deployment of 738 connections and 283 pipelines: 1,021 unchanged, in under two seconds.
- **One API change:** `POST /pipelines/validate` takes `pipeline_id`, so the pre-flight of an existing pipeline's settings is not refused for writing the table it already writes (`places.others_writing` had the exclusion, unused by this route). Nothing else of that pipeline is read; one that is not the organization's is 404.
- **The lines:** `create`, `replace`, `update`, `rename`, `status`, `unchanged`, `unmanaged`, by what applying does. A `replace` is a pipeline whose connections, stream, target or fixed read settings differ, which `PipelineUpdate` and `_kept_namespace` do not let an edit change. A connection is never replaced: a changed connector is an error.
- **Compared as the API compares:** a connection's unset, null and empty setting are one; roles and access roles are sets; a pipeline's setting left out is the API's default; a target left out is the destination's defaults, as create stores it (`validation.target_options`); a connection the same files rename is the same connection to the pipelines that name it.
- **Secrets:** a plan says the variable and whether it is set, never a value. A stored secret is kept, and its variable not read, unless the connection is new or another setting of it changes, where the API wants it again, the dry run included. With the variable unset the restarts are "not checked".
- **Data loss, where this departs from the design's "the same list":** for a new or replaced pipeline the document's `acknowledged_data_loss` must be exactly what pre-flight finds. For an update it must hold every loss pre-flight finds and may hold more: a pipeline's acceptances accumulate, and an exported file of one with history could otherwise never be planned. For a pipeline that exists, entries beyond those accepted must be exactly what its last run found, since that is all the API takes; an entry left out withdraws nothing.
- **Not checked against an error:** a refusal for want of a permission (403) is "not checked" and exits `1` only with `--strict`; any other refusal of a check is an error, since `apply` would meet it. A pipeline on a connection the files create is not pre-flighted: the connection has no id yet.
- **A pipeline may name a connection no file holds** while the deployment has it: files need not hold a whole deployment.
- **From the branch's review** (2026-11-23, a fresh reader before the pull request), each a failing test first:
  - *A secret the document dropped was planned as removed and never was:* an edit that leaves a secret out keeps it (`connections._edited`). The body sends it empty, which is how it goes; a test saves that body and plans again.
  - *A loss pre-flight found for an edit was an error nothing could answer:* writing it in the document met "only what a run found can be accepted". For an edit it is now said and stops nothing, as the API saves the edit either way and the next run records the loss. The "must hold every loss" rule above is for a new or replaced pipeline only.
  - *Every edit was pre-flighted as a create,* so a schedule edited on a disabled connection was an error where the API saves it, and needed permissions the edit does not. Only an edit of what the API checks against the databases (`_BEHAVIOR_FIELDS`) is pre-flighted, and none on a disabled connection, which is said as not checked.
  - *A change of roles was taken for a change of settings,* asking for a secret the API takes back as stored.
  - *A secret was struck from a refusal only as typed:* a key with a newline or a quote is quoted escaped (`repr`, JSON). Each form is struck.
  - *`--strict` passed a plan that sends a secret with no variable set.* It exits `1`.
  - *A pipeline on a connection the same files point elsewhere was pre-flighted against the old place,* and said nothing of it. It is "not checked", as on a connection the files create.
  - *Smaller:* a null in `target_config` is not set; a fixed read setting the document leaves out is kept, as the API keeps it, and is no replace; an answer of another shape is an error, not a traceback.
  - *Left for `apply`:* a status the API reaches only in two steps (disabled to paused); two new pipelines in one set of files that write one table, where pre-flight passes both and create refuses the second.
- **From Copilot's first review of #495** (2026-11-23), each a failing test first:
  - *An edit's pre-flight was of the document as written,* so one that left out the schema it reads (kept by the API) was checked against the default schema: another table. The body now carries the read settings the API would save (`plan._kept_read`, after `_kept_namespace`); a replacement's stays the document's own.
  - *An edit that changes no behavior was asked nothing,* so a schedule of zero seconds planned clean and the API would refuse it. Its settings are asked of pre-flight without a stream, which runs create's checks on them and connects to nothing. It needs the permissions pre-flight does; a key without them is told "not checked".
  - *Read options were compared key by key,* missing that with nothing an edit may change, options written at all (an empty mapping too) must be the stored ones. They are compared as `_kept_namespace` takes them.
  - *`read_config.options` written as a string crashed the comparison.* The loader refuses options that are not a mapping, and a namespace that is not a string.
- **From Copilot's second review of #495** (2026-11-23), two it had missed, each a failing test first:
  - *A connection whose roles the files change* was not counted among those a pipeline's pre-flight would be stale for, so a new pipeline writing to a connection the same files make a destination was refused against the old roles. It is "not checked", as for a changed setting. The rule for sending a secret again is untouched: roles are still not settings.
  - *A schedule setting written as null was dropped as if left out,* so the file planned as unchanged and never reached the API, which refuses a null there. A schedule's null is kept and differs from an absent key. A read setting's null is still one left out, as the API reads it.
- **From Copilot's third review of #495** (2026-11-23), four it had missed, each a failing test first:
  - *A target setting written as null was compared as left out and sent as written,* so pre-flight refused a target the comparison had passed. The body leaves it out too (`bodies.pipeline_body`).
  - *A setting that goes with a role the connection no longer has* (Azure SQL's `page_size`, the source's alone) was taken for a changed setting, and asked for the secret again. Only a setting the new roles declare is one the API compares.
  - *A replacement showed its read settings as an edit would keep them,* hiding that a schema or file settings the document leaves out are lost: a replacement is made from the document alone. Once a pipeline is to be replaced, they are compared that way.
  - *A loss accepted before and left out of the document was said to be unaccepted* when an edit's pre-flight found it again. What was accepted stands for an edit.
- **From Copilot's fourth review of #495** (2026-11-23): empty read options written where none are stored planned as unchanged, though the API refuses that edit (with nothing an edit may change, options written at all must be the stored ones, and none is not empty). It is a replace, and so reaches pre-flight.
- **From Copilot's fifth review of #495** (2026-11-23), two remarks in its summary with no issue filed, each a failing test first:
  - *A list that is a set was compared as written:* a role or a lineage column named twice differed from the one the API keeps, and the update would have been planned for ever. Roles, access roles and lineage columns are compared as sets.
  - *A read setting written as null was compared as left out and sent as null,* which pre-flight could refuse. The body leaves it out, as it does a target's.
- **From Copilot's sixth review of #495** (2026-11-23), two remarks in its summary with no issue filed, each a failing test first:
  - *Values were compared as Python compares them,* where 900 is 900.0 and 1 is True; the API refuses a schedule of 900.0 seconds, and the file planned as unchanged. Values are compared as their JSON (`plan._same`).
  - *A secret was struck from a refusal only whole.* A refusal may quote the one line of a key it stopped at, so each line of a secret of eight characters or more is struck too.
- **From Copilot's seventh review of #495** (2026-11-23): comparing values as their JSON, the round before, also made a port of 5433.0 a changed setting that asks for the secret again, where the API's own test (`_settings`, Python's equality) takes it for the same and keeps the stored one. The difference is still shown; whether a secret is sent again goes by the API's equality.
- **From Copilot's eighth review of #495** (2026-11-23), two remarks in its summary with no issue filed, each a failing test first:
  - *A read option written as null was taken for one left out,* where the API merges what is written over the stored options, null included, and then refuses it. An option is compared by whether it is written as well as by its value, as a schedule's settings are.
  - *PyYAML makes a date of `2026-01-01`,* which is no JSON value: the plan's output and every request body would have failed on it with a traceback. The loader reads a date as the text it was written as, and refuses whatever else a tag makes that JSON cannot carry.
- **From Copilot's ninth review of #495** (2026-11-23), a remark in its summary with no issue filed: `.inf` and `.nan` are YAML numbers that JSON has none for, and Python's encoder writes them all the same. The loader refuses them with the other values a request cannot carry.

## Connections and pipelines as files: `apply` (2026-11-23)

- **The third part of #425:** `ferryman apply <directory>` prints the plan and carries it out.
- **A key that makes a restricted connection may use it** (chosen by the maintainer over refusing to create one): a key's restricted connections were a list fixed when the key was made, so files applied with a key locked it out of what it had just made. `connections._keep_for_its_key` adds the connection to the key's list in the transaction that restricts it. **Also when a key restricts a connection it could already use,** which the maintainer was not asked about and follows from the same reason: without it, adding `access_roles` to a connection in a file would lock the applying key out at the next apply. A dry run gives nothing, and a key gains no connection it could not use (the access check comes first). The answer to the save says `usable` as the save left it.
- **Order:** connections; then the pipelines, planned again against the deployment as it now is, so one on a connection just made is pre-flighted; then statuses; then prune. A connection the files bring back to active is brought back with the connections, since nothing is made on a disabled one; a status away from active is set last.
- **A plan with an error applies nothing.** After that each change is its own request, and one failure stops only what is built on it: a pipeline whose connection failed is skipped. It is not a transaction, as the design said it would not be.
- **Nothing destructive without its flag:** `--allow-restarts` (the save carries `confirmed_restarts`, exactly the pipelines the plan's dry run named, so the server refuses if it would restart another), `--replace` (delete, then create; if the create fails the outcome says the pipeline was deleted and not made again), `--prune`. An object a document says it was `previously` named is never pruned: were the rename not made, it would still be there under its old name.
- **A connection is checked before every save,** new or edited, as the app does, and the check's limit of so many a minute is the one thing apply waits for. What was not checked, and a warning, are printed and stop nothing.
- **A status the API reaches in two steps** (disabled to paused: enable, then pause) is taken in two.
- **`--json` never asks,** so it needs `--yes`: its output is for a program.
- **Left as they are:** two new pipelines in one set of files that write one table (the second's create is refused, in the API's words); a pipeline with more than 1,000 accepted losses, whose file the loader refuses.
- **A replaced pipeline keeps a status the files do not manage:** made again it is active, and one that was paused or disabled would have run, from the beginning. It is set back as it was unless its document names a status.
- **From the branch's review** (2026-11-23, a fresh reader before the pull request), each a failing test first:
  - *`--replace` deleted a pipeline whose pre-flight had not been checked,* and then could not make it again: a key that may delete it and may not use its connection lost the pipeline and its runs. A replacement whose pre-flight is "not checked" is refused.
  - *A failure between the phases lost what had been done:* the second plan and the last read of the deployment raised out of the run, and nothing done before them was reported. Each outcome is now reported as it happens, a read that fails is an outcome of its own, and an interrupt says that what is listed was done.
  - *A key creating a restricted connection under a taken name got a 500:* reading the key flushed the new row outside the block that turns the name's conflict into a 409. It is read inside it.
  - *The check's words went out with secrets in them:* only the API's refusals had what was sent struck. Every outcome's words and notes have.
  - *A new connection's refusal had its host and user struck from it,* making it unreadable: only its secrets are.
  - *A status taken in two steps and stopped after the first* left the object active where it had been disabled, with only the API's error to say so. The outcome says where it was left. A new or replaced pipeline whose document pauses or disables it is set so as it is made, not at the end.
  - *What the API warns of when it saves or deletes* (a slot or a staging table left behind) was dropped. It is printed under the outcome.
  - *A disabled connection the files pause, with a new pipeline on it, could never be applied:* only disabled-to-active counted as being brought back. It is made active, has its pipelines made and is then paused.
  - *A deleted connection stayed on its keys' lists,* which now grow by what a key makes. A delete takes it off them.
  - *Smaller:* the key's row is read afresh under its lock; two documents for one object are an error in a plan built of documents, as they are in the loader.
  - *Known and kept:* a key made by a member that restricts an open connection to admins keeps the use of it, though its maker could not then use it. The key could use it before, and rotating the key drops it from the list (`_clean_connections`).
- **From Copilot's first review of #497** (2026-11-23), each a failing test first:
  - *A connection's delete rewrote each key's list from an unlocked read,* so a list a save was adding to at that moment lost the addition. Each key is read afresh under its lock, connection first and then keys, the order a save takes them.
  - *`--prune` deleted from the deployment as it was at the end,* so a pipeline someone made while apply ran was deleted unseen. Only what the plan showed as unmanaged is pruned.
  - *A replacement was pre-flighted with every other pipeline, before any was made:* a new pipeline taking the table it was to move to left it deleted and unmakeable. It is pre-flighted once more just before its delete, and left alone if that no longer passes.
  - *Rotating a key that had kept a connection its maker could no longer use was refused,* where this record said the connection would be dropped. Rotation drops what whoever rotates may not use.
  - *An error the second plan found on a pipeline with nothing more to change* (a run ended between the two) was dropped, and its status still set. It fails that pipeline.
  - *A pipeline the files resume or enable was brought back although its connection's change had failed,* to run against the database the files had left. It is skipped, as its edit would be.
- **From Copilot's second review of #497** (2026-11-23):
  - *Rotation rewrote a key's list from an unlocked read,* and a connection's delete took its keys' locks before the connection's own, where a save takes the connection first: one could lose an addition, the other deadlock. Rotation reads the key afresh under its lock, and a delete locks the connection first. Neither is shown by a test: the API's tests run on SQLite, which has no row locks.
  - *A status that passes through active* (disabled to paused: enabled, then paused) was not held back when the pipeline's connection had failed to change, though one that ends at active was. Both are, with a failing test first.
- **From Copilot's third review of #497** (2026-11-23), each a failing test first:
  - *The second plan could replace a pipeline the first had not shown as replaced:* one made anew under its name while apply ran would have been deleted with its runs. Only a pipeline the shown plan was to replace, by its id, is replaced; any other is refused, to be applied again.
  - *A connection the files disable was disabled although a pipeline of the files had failed to be made on it,* after which no apply could make it: a disabled connection takes none, and pre-flight says so. It is paused instead, which holds its pipelines as well and takes new ones, and the outcome says so; the next apply makes the pipeline and disables it.
- **From Copilot's fourth review of #497** (2026-11-23), a remark in its summary with no issue filed: a key that may delete and make pipelines and may not operate them would replace a paused or disabled pipeline and leave the new one active, unable to stop it. Before the delete, that the key can stop it is shown on the pipeline that is there, by an action that leaves a stopped one as it is; refused, nothing is deleted. A new pipeline whose document stops it has no such check to make: if it cannot be stopped the outcome says it is active.
- **From Copilot's fifth review of #497** (2026-11-23), a remark in its summary with no issue filed: a replaced pipeline whose stop was refused for asking too often was left active, and with its status not in its document no later apply would stop it. Told to wait there, apply waits and tries again, a few times; if it still cannot, the outcome says the pipeline is active and that it is the operator's to stop.
- **From Copilot's sixth review of #497** (2026-11-23), a remark in its summary with no issue filed: the status a replaced pipeline was set back to was remembered only while that apply ran. A delete followed by a failed create lost it, and the next apply made the pipeline active, to run from the beginning. **This withdraws "a replaced pipeline keeps a status the files do not manage", above:** a paused or disabled pipeline is replaced only when its document says its status, so that every apply knows it. An exported document does.
- **From Copilot's seventh review of #497** (2026-11-23), a remark in its summary with no issue filed: a disabled connection the files pause was made active with the connections and paused at the end, so the pipelines it had could run in between, and for good if apply stopped there. It is enabled and paused in one go, with the connections: paused, it takes new pipelines and runs none.
- **From Copilot's eighth review of #497** (2026-11-23), a remark in its summary with no issue filed: a connection brought back to active before its pipelines were changed let them run as they had been, and an edit then met a run in progress. A disabled connection is taken out to paused, never to active, with the connections, and a connection is made active only with the statuses at the end.
- **From Copilot's ninth review of #497** (2026-11-23), a remark in its summary with no issue filed: a connection was made active although a pipeline of the files on it had failed to change, and before a pipeline on it that the files pause had been paused. What is to be stopped is stopped first, then pipelines are made active, then connections; and a connection is not made active while a pipeline of the files on it was not changed.
- **From Copilot's tenth review of #497** (2026-11-23), a remark in its summary with no issue filed: a paused connection was resumed although the other connection of a pipeline on it had failed to change, so that pipeline, held until then, would run against the place the files had left. A connection is not made active while that is so either.
- **From Copilot's eleventh review of #497** (2026-11-23), a remark in its summary with no issue filed: which pipelines a connection carries was read from the documents alone, so one the files move to another connection, and whose replacement was refused, was not counted on the connection it still ran through. It is counted there, as the deployment has it.
- **From Copilot's twelfth review of #497** (2026-11-23), which found nothing to change and named two things for the maintainer:
  - *The locks on a key's list had no test,* SQLite having none. `tests/connectors/test_key_connection_list_lock.py` now runs them on PostgreSQL: connections one key makes at once are all on its list, and a delete among saves leaves the list right. Both fail with the key read unlocked. Rotation's lock is the same read and has no test of its own.
  - *A key may keep the use of a connection its maker no longer has* (it restricted an open one to admins). Kept, and the maintainer's to confirm: the key could use the connection before, gains nothing, and loses it when rotated.

## Connections and pipelines as files: the end-to-end check (2026-11-23)

- **The fourth and last part of #425.** `engine/check-files-command.sh` runs `ferryman` from the API image against the compose stack: a key made through the API, two connections to the demo database and a pipeline, written as files, planned, applied, exported, edited, refused and replaced, and pruned. Nothing is stood in for: the check before a save connects, pre-flight reads the source. The `e2e` job runs it after the browser's specs, on the stack they ran on.
- **What it settled,** which the three parts before it had each listed as not verified: the command from the built image against a running deployment; the dry run, the check and pre-flight against real databases; a key that makes a connection and goes on to use it. Run locally against a stack built from `master` with some 740 connections and 280 pipelines of other tests: 23 checks, all passed.
- **`--prune` is checked only on a stack of its own** (`FILES_CHECK_PRUNE=1`, which the `e2e` job sets): it exports everything, removes its own three files and applies that with `--prune`. From Copilot's review of #499: that is not safe on a shared stack, as first written here, since what another client makes between the export and the apply's own plan has no file and is deleted too. Without the variable the script deletes its own objects by their ids.
- **A shell script and not a pytest or Playwright file:** what is under test is the image's entry point, the mounted directory, the user it runs as and the variables passed by name, which is how the guide tells an operator to run it.
- **Not covered:** `--rotate-secrets` and `--allow-restarts` carried through to a restart (the in-process tests cover both); connectors other than PostgreSQL.

## An edit that would move a pipeline's route is refused (2026-11-25)

- **Found in** the 0.40.0 project review (#512): `PATCH /pipelines/{id}` with `{"stream": "another_table"}` answered 200 and changed nothing. `PipelineUpdate` left the route out on purpose, and pydantic drops a field a model doesn't declare; the same attempt through `read_config.namespace` was a 400. A client, or a files tool, believed the route had moved. Two tests asserted the silent answer (`test_update_ignores_locked_route_fields`, and the target's), so it was written down as intended; `engine/CLAUDE.md` already said 400.
- **Now** `source_connection_id`, `destination_connection_id`, `stream` and `target_config` are declared on `PipelineUpdate` and refused by the service when they differ from the pipeline's (`pipelines._refuse_a_moved_route`): 400, "The … of an existing pipeline cannot be changed", the namespace's words. Nothing of the edit is saved.
- **Sent back as stored, they pass,** as an unchanged `read_config.namespace` does: a client may send a pipeline back whole. The stored target has the destination's defaults filled in (Snowflake's `names`), so the target sent is compared key by key, and one that names fewer keys with the same values is no change.
- **Not `extra="forbid"`:** every other unknown field is still ignored, on this model as across the API. Refusing them would be the first model to do so and a wider break for clients; it stays a decision of its own.
- **`status` stays undeclared:** it changes through its own routes, and the issue didn't ask.
- **The `ferryman` command** never sent these: a difference in one is a replacement (`plan._FIXED`).

## The docs pages load only what the API serves (2026-11-25)

- **Found in** the 0.40.0 project review (#510): `/docs` and `/redoc` were FastAPI's defaults, so they loaded script and CSS from `cdn.jsdelivr.net` by a floating major tag (`swagger-ui-dist@5`, `redoc@2`) with no integrity hash, fonts from Google on `/redoc`, and FastAPI's favicon. Behind the web image they are on the app's own origin (`/api/docs`), without sign-in, so a hijacked CDN package would have run as script there and called the API with the session of whoever had the page open. They also needed an outbound connection an air-gapped deployment lacks.
- **Decided:** bundle, not sign-in. Swagger UI 5.36.0 and ReDoc 2.5.4 are vendored in `engine/src/ferryman/api/docs_assets/` and served by a static mount at `/docs-assets/`, with the SPA's fonts (Inter 400/500/600 and Geist Mono 400/500, the `@fontsource` versions the SPA pins) and the brand favicon. The pages are our own HTML (`api/docs_pages.py`), every URL relative as before, with no inline script: each page's settings are a file (`swagger-init.js`, `redoc-init.js`).
- **Pinned:** `manifest.json` names each package's exact version and each file's SHA-256, and a test fails on a file that doesn't match, on one the manifest doesn't name, on a font version other than the SPA's, and on a favicon other than the SPA's. A new version is copied in by hand from the npm package. Neither Dependabot nor the `Audit` workflow sees these files: that is the cost of having no Node step in the API image's build, and no lockfile of their own.
- **Committed, not fetched at build:** 3.2 MB in the repository. Fetched in the Dockerfile, `uv run ferryman-api` and the tests would have had no pages, and a build would have needed the network for them.
- **A content security policy on the two pages,** which the CDN had ruled out (`docs/decisions/operations.md`, "It sends no content security policy"): `default-src 'none'`, scripts, fonts, images and requests from `'self'`, `frame-ancestors 'none'`. Two allowances, each measured: `style-src 'unsafe-inline'`, since both libraries write inline styles, and `worker-src blob:`, since ReDoc starts its search in a worker made from a blob. The API's JSON answers still carry none.
- **The pages and `/openapi.json` stay open without sign-in,** on purpose: they describe the API every deployment of this version has, and nothing of the deployment. Try it out still sends requests with the browser's session and no `X-Requested-With`, so it reads and can't change anything.
- **On-brand only in type and icon:** Swagger UI names the generic `sans-serif` and `monospace`, so `docs.css` sets Inter on everything and Geist Mono on the selectors its stylesheet sets in monospace, a list to look over when Swagger UI is upgraded (a missed one shows in Inter). ReDoc takes the two families through its theme. Their colors are their own.
- **ReDoc's badge:** its "API docs by Redocly" link draws a logo from `cdn.redoc.ly`, which the policy refuses; the link's words remain. The refusal is logged in the browser's console on `/redoc`.
- **Licenses** ship beside the files (`docs_assets/licenses/`): Swagger UI's (Apache-2.0, with its NOTICE and its bundle's third-party list), ReDoc's (MIT, and its bundle's list) and the fonts' (OFL).
- **Measured** in Chromium against the app on SQLite: on both pages every request went to the API's own host, with no policy violation but the badge's; `/docs` listed the routes, and Try it out on `GET /auth/methods` answered; `/redoc` rendered and its search found "pipeline"; Inter and Geist Mono were the fonts loaded.
- **Not measured here:** the pages through the web image's proxy at `/api/docs`. The URLs are relative as they were, which is what made that path work before.

## A schedule's interval is at least a minute (2026-11-25)

- **Found in** the 0.40.0 project review (#516), as an observation: `interval_seconds` and `min_interval_seconds` were checked as `gt=0`, so 1 was accepted, and with the scheduler looking every 10 seconds such a pipeline ran on every tick, back to back, for as long as it was active.
- **Decided** by the maintainer: a floor of 60 seconds on both (`pipelines.MIN_INTERVAL_SECONDS`), over the scheduler's tick (a 10 second pipeline still runs back to back) and over leaving it. The SPA's custom duration already clamped to a minute (`web/src/lib/schedule.ts:toSeconds`), so only API and file clients could go lower; the two are now a pair in `CLAUDE.md`. For the user this is built for, a pipeline that never rests keeps a warehouse awake all day.
- **`sla_seconds` keeps `gt=0`:** the issue named the two intervals, and an SLA under a minute still runs no more often than its minimum interval.
- **Pipelines already below the floor keep running.** An edit checks the schedule only when it changes it (`update_pipeline`): a rename passes, the stored schedule sent back unchanged passes, and the next change to it must meet the floor. Before, every edit re-checked the stored schedule, which would have refused every edit of such a pipeline. No migration rewrites a stored interval.
- **Create, pre-flight and the `ferryman` command's plan** refuse a shorter one through the same check.

