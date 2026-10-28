import type { JsonSchemaProp } from '../api/client'

// Why a destination doesn't take this name (a Delta table's folder), from the pattern its
// target_schema declares and the hint beside it; null when it does, or declares no pattern.
export function nameMisfit(rule: JsonSchemaProp | undefined, name: string): string | null {
  if (!rule?.pattern || !name || new RegExp(rule.pattern).test(name)) return null
  return `'${name}' can't be used: ${rule['x-pattern-hint'] ?? "the destination doesn't take it."}`
}
