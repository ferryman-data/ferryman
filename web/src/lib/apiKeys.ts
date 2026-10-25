import type { ApiKey } from '../api/client'

export const EXPIRY_PRESETS = [30, 90, 180, 365]
export const DEFAULT_EXPIRY_DAYS = 90
export const MAX_EXPIRY_DAYS = 365
// Inside this many days the list warns, so a CI job's key is replaced before it stops working. The
// alert channels are told at the same point (alerts.KEY_EXPIRY_WARNING); change one, change the other.
export const EXPIRY_WARNING_DAYS = 14

const DAY = 86_400_000

export function expiryText(key: Pick<ApiKey, 'expires_at' | 'expired'>, now: Date = new Date()) {
  const left = new Date(key.expires_at).getTime() - now.getTime()
  if (key.expired || left <= 0) return { text: 'Expired', tone: 'expired' as const }
  if (left < DAY) return { text: 'Expires today', tone: 'soon' as const }
  // Rounded up: a key made for 30 days reads "30 days", not 29 and some hours.
  const days = Math.ceil(left / DAY)
  const text = days === 1 ? 'Expires in 1 day' : `Expires in ${days} days`
  return { text, tone: days <= EXPIRY_WARNING_DAYS ? ('soon' as const) : ('ok' as const) }
}

// One address or range per line (commas and spaces also separate); the server checks each.
export function parseAddresses(text: string): string[] {
  return text.split(/[\s,]+/).filter(Boolean)
}

export function addressesText(ips: string[]): string {
  if (ips.length === 0) return 'Any'
  if (ips.length === 1) return ips[0]
  return `${ips.length} ranges`
}
