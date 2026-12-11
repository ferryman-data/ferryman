import type { SecretStore } from '../api/client'

export const STORE_TYPE_NAMES: Record<SecretStore['type'], string> = {
  azure_key_vault: 'Azure Key Vault',
}

// A secret's name in a vault, as the server takes it (secret_stores.SECRET_NAME): any other is
// refused there, so the form asks for it to be corrected first.
export const SECRET_NAME = /^[A-Za-z0-9-]{1,127}$/

// How a store is signed in to, in words: the host's identity, or the credential by name.
export function storeSignIn(store: Pick<SecretStore, 'sign_in' | 'cloud_credential'>): string {
  return store.sign_in === 'host'
    ? "The host's identity"
    : (store.cloud_credential?.name ?? 'A cloud credential')
}

// The names a store gives out as one line: `*` alone is every secret.
export function givenOut(names: string[]): string {
  if (names.length === 0) return 'None'
  if (names.includes('*')) return 'Every secret'
  return names.join(', ')
}

// The list as typed, one name a line or separated by commas, without blanks or repeats. Whether
// each is a name the store can give out is the server's to say.
export function namesTyped(text: string): string[] {
  return [
    ...new Set(
      text
        .split(/[\n,]/)
        .map((n) => n.trim())
        .filter(Boolean),
    ),
  ]
}

export function storeAccessText(teams: string[] | null, names: Record<string, string>): string {
  if (teams === null) return 'Everyone who can edit connections'
  if (teams.length === 0) return 'Admins only'
  return `Admins, ${teams.map((t) => names[t] ?? t).join(', ')}`
}
