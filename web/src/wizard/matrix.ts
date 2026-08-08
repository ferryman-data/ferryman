import type { MatrixConstraints } from '../api/client'

// Mirrors the server's connectors/validation.py. Returns a human reason if the option is
// invalid for the rest of the configuration (so the wizard can disable-with-reason), else
// null. tests/api/test_catalog.py walks every combination asserting these same rules match
// what the server enforces.

// Deliberately not narrowed by the delete strategy. The form offers only valid options, and
// the sections narrow downward — read gates write, read and write gate delete. If write mode
// were also narrowed by delete strategy the two would hide each other's options and a user
// who picked SOFT_DELETE could not get back to APPEND. The delete strategy adapts instead.
export function writeModeDisabledReason(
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

export function deleteStrategyDisabledReason(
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
