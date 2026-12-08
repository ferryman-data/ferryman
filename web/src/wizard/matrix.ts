import type { MatrixConstraints } from '../api/client'
import { behaviorName } from '../lib/behaviorTags'

const named = (values: string[]) => values.map(behaviorName).join(' or ')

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
    return `${behaviorName(readStrategy)} requires write mode ${behaviorName(forced)}`
  }
  const requires = c.write_mode_requires_read_strategy[mode]
  if (requires && !requires.includes(readStrategy)) {
    return `${behaviorName(mode)} requires read strategy ${named(requires)}`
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
    return `${behaviorName(strategy)} requires read strategy ${named(requiresRead)}`
  }
  const requiresWrite = c.delete_strategy_requires_write_mode?.[strategy]
  if (requiresWrite && !requiresWrite.includes(writeMode)) {
    return `${behaviorName(strategy)} requires write mode ${named(requiresWrite)}`
  }
  return null
}

// connectors/validation.py's rule for a source whose change read never carries a delete (the
// catalog's change_read_deletes false: Cosmos DB's change feed): reading its changes, a pipeline
// takes only IGNORE.
export function noDeletesReason(
  strategy: string,
  readStrategy: string,
  source: { display_name: string; change_read_deletes?: boolean } | undefined,
): string | null {
  if (source?.change_read_deletes !== false) return null
  if (!CHANGE_READS.includes(readStrategy) || strategy === 'IGNORE') return null
  return `${source.display_name}'s changes never include a delete`
}

// Why a hidden option is hidden, naming it once. The reasons name the option themselves
// ("Replace requires read strategy Full load", "source doesn't support CDC"), since other places
// show them alone; beside the option's name that said it twice.
export function withheldText(value: string, reason: string): string {
  const list = (text: string) => text.replaceAll(' or ', ', ').replace(/, ([^,]*)$/, ' or $1')
  const name = behaviorName(value)
  if (reason.startsWith(`${name} requires `)) return `${name} needs ${list(reason.slice(name.length + 10))}.`
  if (reason.endsWith(` doesn't support ${name}`))
    return `${name}: the ${reason.slice(0, -name.length - 1)} it.`
  return `${name}: ${reason}.`
}
