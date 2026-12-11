import type { PermissionInfo, Role } from '../api/client'

const GROUPS = [
  { resource: 'pipelines', label: 'Pipelines' },
  { resource: 'connections', label: 'Connections' },
  { resource: 'runs', label: 'Runs' },
  { resource: 'users', label: 'Users' },
  { resource: 'roles', label: 'Roles' },
  { resource: 'audit', label: 'Audit log' },
  { resource: 'alerts', label: 'Alerts' },
  { resource: 'api_keys', label: 'API keys' },
  { resource: 'organization', label: 'Organization' },
  { resource: 'cloud_credentials', label: 'Cloud credentials' },
  { resource: 'secret_stores', label: 'Secret stores' },
]

export interface PermissionGroup {
  label: string
  items: PermissionInfo[]
}

// View leads each group, since the rest require it; delete closes it. An action nobody placed
// goes before delete, alphabetically.
const ACTIONS = ['view', 'create', 'update', 'set_role', 'operate', 'test', 'use']
const actionOf = (permission: string) => permission.split(':')[1]
const rank = (permission: string) => {
  const action = actionOf(permission)
  if (action === 'delete') return ACTIONS.length + 1
  const at = ACTIONS.indexOf(action)
  return at === -1 ? ACTIONS.length : at
}

export function groupPermissions(catalog: PermissionInfo[]): PermissionGroup[] {
  const known = new Set(GROUPS.map((g) => g.resource))
  const resources = [
    ...GROUPS.map((g) => g.resource),
    ...[...new Set(catalog.map((c) => c.permission.split(':')[0]))].filter((r) => !known.has(r)),
  ]
  return resources
    .map((resource) => ({
      label: GROUPS.find((g) => g.resource === resource)?.label ?? resource,
      items: catalog
        .filter((c) => c.permission.startsWith(`${resource}:`))
        .sort((a, b) => rank(a.permission) - rank(b.permission) || a.permission.localeCompare(b.permission)),
    }))
    .filter((g) => g.items.length > 0)
}

// Ticking a permission ticks what it needs; the server refuses a role without them.
export function withImplied(
  selected: Set<string>,
  permission: string,
  catalog: PermissionInfo[],
): Set<string> {
  const next = new Set(selected)
  const add = (p: string) => {
    if (next.has(p)) return
    next.add(p)
    catalog.find((c) => c.permission === p)?.implies.forEach(add)
  }
  add(permission)
  return next
}

// Unticking one unticks everything that needs it.
export function withoutDependents(
  selected: Set<string>,
  permission: string,
  catalog: PermissionInfo[],
): Set<string> {
  const next = new Set(selected)
  const remove = (p: string) => {
    if (!next.delete(p)) return
    catalog.filter((c) => c.implies.includes(p)).forEach((c) => remove(c.permission))
  }
  remove(permission)
  return next
}

// The other boxes a tick or an untick moved, as a sentence: they change without being touched,
// and re-ticking the one that was unticked doesn't bring them back.
export function alsoMoved(
  before: Set<string>,
  after: Set<string>,
  permission: string,
  catalog: PermissionInfo[],
): string | null {
  const said = (p: string) => catalog.find((c) => c.permission === p)?.description ?? p
  const others = catalog
    .map((c) => c.permission)
    .filter((p) => p !== permission && before.has(p) !== after.has(p))
    .map(said)
  if (others.length === 0) return null
  return after.has(permission)
    ? `Also ticked: ${others.join(', ')}, which “${said(permission)}” needs.`
    : `Also unticked: ${others.join(', ')}, which ${others.length === 1 ? 'needs' : 'need'} “${said(permission)}”.`
}

// Nobody hands out more than they hold (the server enforces it; this only decides what to offer).
// Said once above the grid, not per box: a disabled checkbox can't take focus, so a tip on each
// reached only the mouse.
export const CANT_GRANT_NOTE = "Grayed-out permissions are ones you don't hold, so you can't grant them."

export const canGrant = (role: Pick<Role, 'permissions'>, mine: readonly string[]) =>
  role.permissions.every((p) => mine.includes(p))
