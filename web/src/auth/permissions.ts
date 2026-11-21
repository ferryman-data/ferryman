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
