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
