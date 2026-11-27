import { vi } from 'vitest'
import * as auth from '../auth/AuthContext'
import contract from '../auth/permissions.contract.json'
import type { User } from '../api/client'

type Role = keyof typeof contract.roles

// Signs a user in for the component under test. A role gets exactly the permissions the
// server gives it (the contract is generated from engine/src/ferryman/permissions.py); a
// list gets just those, for a case a role doesn't produce.
export function signInAs(who: Role | string[], over: Partial<User> = {}): User {
  const isRole = typeof who === 'string'
  const user: User = {
    id: 'u1',
    email: 'a@b.com',
    tenant_id: 't1',
    role: isRole ? who : 'CUSTOM',
    role_name: isRole ? who : 'Custom',
    tenant_name: 'Acme',
    organizations: [{ id: 't1', name: 'Acme' }],
    theme: null,
    version: '0.0.0',
    permissions: isRole ? [...contract.roles[who]] : who,
    ...over,
  }
  vi.spyOn(auth, 'useAuth').mockReturnValue({
    user,
    choosing: null,
    chooseOrganization: vi.fn(),
    loading: false,
    signedOutReason: null,
    login: vi.fn(),
    logout: vi.fn(),
    reload: vi.fn(),
    passwordChanged: vi.fn(),
    chooseTheme: vi.fn().mockResolvedValue(undefined),
  })
  return user
}
