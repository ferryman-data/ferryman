import { useAuth } from './AuthContext'
import type { User } from '../api/client'

export function canDo(user: Pick<User, 'permissions'> | null | undefined, permission: string) {
  return user?.permissions?.includes(permission) ?? false
}

// The API is the boundary; this only decides what is worth showing.
export function useCan() {
  const { user } = useAuth()
  return (permission: string) => canDo(user, permission)
}

// What the user may do to one pipeline, or one job. Changing or running it also takes the use of
// the connections it acts through (`usable`: the API's require_pipeline_use, and a job's every
// step's): someone outside their teams sees it only.
const THROUGH_ITS_CONNECTIONS = [
  'pipelines:update',
  'pipelines:operate',
  'pipelines:delete',
  'jobs:update',
  'jobs:operate',
  'jobs:delete',
]

export function useCanOn(thing: { usable?: boolean }) {
  const can = useCan()
  return (permission: string) =>
    can(permission) && (thing.usable !== false || !THROUGH_ITS_CONNECTIONS.includes(permission))
}

// What a page needs: one permission, any one of a list (a page whose sections need different
// ones), or all of a list (`{ all }`: a page whose every request needs each of them).
export type PermissionNeed = string | string[] | { all: string[] }

export function needList(need: PermissionNeed): { all: boolean; permissions: string[] } {
  if (typeof need === 'string') return { all: false, permissions: [need] }
  if (Array.isArray(need)) return { all: false, permissions: need }
  return { all: true, permissions: need.all }
}

export function meetsNeed(held: readonly string[] | undefined, need: PermissionNeed) {
  const { all, permissions } = needList(need)
  const has = (p: string) => held?.includes(p) ?? false
  return all ? permissions.every(has) : permissions.some(has)
}
