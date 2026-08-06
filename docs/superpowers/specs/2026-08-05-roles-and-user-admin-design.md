# Roles & User Administration — Design

2026-08-05. Validated conversationally. First slice of the auth/authorization work: a role
on users, an admin-only area, and user management.

## Scope decomposition

The original request (users, roles, permissions, admin area, app settings) spans several
independent subsystems. It was decomposed, and **this spec covers slices 1–3 only**:

1. Roles + enforcement — role on users, `require_admin`, existing users migrated to admin.
2. Admin area shell — nav entry and routes gated by role.
3. User management — list/create/edit/delete users, assign roles.

Deferred to their own specs: **custom roles with a permission matrix** (slice 4) and
**app settings such as colour choices** (slice 5, which shares only the admin page's
location, not its machinery).

## Revises a previously settled decision

CLAUDE.md records *"Auth = app login + tenant isolation, **no RBAC**"*. This introduces
fixed roles, so that line must be updated when this lands.

## User-validated decisions

1. **Fixed roles: `ADMIN` / `MEMBER`.** Not a custom-role/permission matrix — that is
   slice 4, to be built only if fixed roles prove insufficient.
2. **First slice = roles + admin area + user management** together, as the smallest
   independently useful unit.

## Decisions made in the design (flagged, not separately approved)

- **Passwords:** there is no mail infrastructure, so no emailed invite. An admin sets an
  initial password at creation and can reset another user's password. Self-service
  password change is a later slice.
- **Deletion is a hard delete.** No table has a foreign key to `users` and nothing records
  attribution, so there is nothing to preserve. Deactivation would need an `is_active`
  column and a login check.
- **Lockout guards** (imposed regardless — the classic way an admin area becomes
  unreachable):
  - A user cannot change their own role.
  - A user cannot delete themselves.
  - ~~The **last ADMIN in a tenant** cannot be demoted or deleted.~~ **Dropped during
    implementation as unreachable:** `require_admin` means the actor is always an admin,
    and the two self-guards stop them removing themselves, so any operation on another
    user leaves the actor as an admin. The admin count can never reach zero, and the
    check would have been untestable dead code. `test_at_least_one_admin_always_remains`
    documents and proves the reasoning.

## Data

Migration `0006` adds `role` to `users`:

- `sa.String(50)`, not null, default `'MEMBER'` — a plain VARCHAR with
  `native_enum=False` semantics, matching the project's enum convention so adding a role
  later needs no migration.
- **Backfill sets all existing users to `ADMIN`.** There is currently one user and it is
  the admin account; defaulting it to MEMBER would lock everyone out of the area being
  built.

`enums.py` gains:

```python
class UserRole(str, enum.Enum):
    ADMIN = "ADMIN"
    MEMBER = "MEMBER"
```

The model, `alembic/env.py` and `tests/conftest.py` already import `User`; only the model
gains the column.

## API

`deps.py` gains `require_admin`, layered on `current_user`:

```python
def require_admin(user: User = Depends(current_user)) -> User:
    if user.role != UserRole.ADMIN:
        raise HTTPException(status_code=403, detail="Admin role required")
    return user
```

Gating is one line per route and is never inferred from the URL path.

New `routes/users.py` + `api/users.py` service, **tenant-scoped throughout** — an admin
must only ever see and modify users in their own tenant:

- `GET /users` → list of `UserOut`, tenant-scoped, ordered by email.
- `POST /users` → 201 `UserOut`. Body: `email`, `password`, `role`. 409 on duplicate
  email (the column is globally unique). Password hashed with the existing argon2 helper.
- `PATCH /users/{user_id}` → 200 `UserOut`. Optional `role` and/or `password`.
  404 cross-tenant. 409 for the self-role and last-admin guards.
- `DELETE /users/{user_id}` → 204. 404 cross-tenant. 409 for the self-delete and
  last-admin guards.

`UserOut` gains `role`, so `/me` tells the SPA what the current user is.

## Web

- `AuthContext`'s `User` type gains `role`.
- `components/Layout.tsx`: the **Admin** nav entry renders only when
  `user.role === 'ADMIN'`.
- New route `/admin/users` with `pages/AdminUsers.tsx`: a table of users with create,
  change-role, reset-password and delete.
- The client-side gate is **cosmetic**. A member who types the URL sees an empty table
  because every request 403s; the API is the real enforcement boundary.

## Testing

- `engine/tests/api/test_users.py` (new): a MEMBER gets 403 from every admin route;
  unauthenticated gets 401; an admin lists only their own tenant's users; create hashes
  the password and the new user can log in; duplicate email 409s; PATCH changes a role;
  each of the three lockout guards returns 409; DELETE removes a user.
- `engine/tests/api/test_auth.py`: `/me` includes the role.
- The existing migration test runs Alembic against real Postgres and will exercise `0006`.
- `web`: the Admin nav item appears for an admin and not for a member; the admin users
  table renders, creates and deletes.
- Browser pass: sign in as admin, see Admin in the nav, create a member, sign in as that
  member, confirm Admin is absent and `/admin/users` is empty.

## Out of scope

- Custom roles and a permission matrix.
- Self-service password change or profile page.
- App settings / colour choices.
- SSO/OAuth, audit logging, user deactivation, invitations.
