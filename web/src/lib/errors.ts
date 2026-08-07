// Page loads used to swallow failures with `.catch(() => undefined)`, which rendered an
// empty page indistinguishable from "no data yet". Loads report through this; actions keep
// reporting through toasts.

export function errorMessage(e: unknown, fallback = 'Something went wrong'): string {
  if (e instanceof Error && e.message) return e.message
  if (typeof e === 'string' && e) return e
  return fallback
}

export function loadFailed(what: string, e: unknown): string {
  return `Could not load ${what}: ${errorMessage(e)}`
}
