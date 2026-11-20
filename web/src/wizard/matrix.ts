import type { MatrixConstraints } from '../api/client'

// enums.CHANGE_READS: reads of a stream of changes, deletes included, that snapshot the table first.
export const CHANGE_READS = ['CDC', 'CHANGE_TRACKING']

// Mirrors the server's connectors/validation.py. Returns a reason if the option is invalid
// for the rest of the configuration (the wizard hides it), else null. matrix.test.ts runs
// these over every combination in matrix.contract.json, which
// engine/tests/api/test_catalog.py keeps equal to what the server publishes and enforces.

// Deliberately not narrowed by the delete strategy. The form offers only valid options, and
// the sections narrow downward — read gates write, read and write gate delete. If write mode
// were also narrowed by delete strategy the two would hide each other's options and a user
// who picked SOFT_DELETE could not get back to APPEND. The delete strategy adapts instead.
export function writeModeInvalidReason(
  mode: string,
  readStrategy: string,
  c: MatrixConstraints,
): string | null {
  const forced = c.read_strategy_forces_write_mode[readStrategy]
  if (forced && mode !== forced) {
    return `${readStrategy} requires write mode ${forced}`
  }
  const requires = c.write_mode_requires_read_strategy[mode]
  if (requires && !requires.includes(readStrategy)) {
    return `${mode} requires read strategy ${requires.join(' or ')}`
  }
  return null
}

export function deleteStrategyInvalidReason(
  strategy: string,
  readStrategy: string,
  writeMode: string,
  c: MatrixConstraints,
): string | null {
  const requiresRead = c.delete_strategy_requires_read_strategy[strategy]
  if (requiresRead && !requiresRead.includes(readStrategy)) {
    return `${strategy} requires read strategy ${requiresRead.join(' or ')}`
  }
  const requiresWrite = c.delete_strategy_requires_write_mode?.[strategy]
  if (requiresWrite && !requiresWrite.includes(writeMode)) {
    return `${strategy} requires write mode ${requiresWrite.join(' or ')}`
  }
  return null
}

// Why a hidden option is hidden, naming it once. The reasons name the option themselves
// ("REPLACE requires read strategy FULL_LOAD", "source doesn't support CDC"), since other places
// show them alone; beside the option's name that said it twice.
export function withheldText(value: string, reason: string): string {
  const list = (text: string) => text.replaceAll(' or ', ', ').replace(/, ([^,]*)$/, ' or $1')
  if (reason.startsWith(`${value} requires `))
    return `${value} needs ${list(reason.slice(value.length + 10))}.`
  if (reason.endsWith(` doesn't support ${value}`))
    return `${value}: the ${reason.slice(0, -value.length - 1)} it.`
  return `${value}: ${reason}.`
}
