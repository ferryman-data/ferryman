import type { CloudCredential, CloudProvider } from '../api/client'

export const PROVIDER_NAMES: Record<CloudProvider, string> = {
  azure: 'Microsoft Azure',
  aws: 'Amazon Web Services',
}

// What a credential signs in as, from its non-secret settings: the app, or the key (and the
// role it assumes).
export function credentialIdentity(c: Pick<CloudCredential, 'provider' | 'settings'>): string {
  if (c.provider === 'azure') return c.settings.client_id ?? ''
  return c.settings.role_arn
    ? `${c.settings.access_key_id} → ${c.settings.role_arn}`
    : (c.settings.access_key_id ?? '')
}

export function accessText(roles: string[] | null, names: Record<string, string>): string {
  if (roles === null) return 'Everyone who can create connections'
  if (roles.length === 0) return 'Admins only'
  return `Admins, ${roles.map((r) => names[r] ?? r).join(', ')}`
}
