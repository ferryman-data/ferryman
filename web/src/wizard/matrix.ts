import type { MatrixConstraints } from '../api/client'

// Mirrors the server's connectors/validation.py. Returns a human reason if the option is
// invalid for the rest of the configuration (so the wizard can disable-with-reason), else
// null. tests/api/test_catalog.py walks every combination asserting these same rules match
// what the server enforces.

export function writeModeDisabledReason(
  mode: string,
  readStrategy: string,
  deleteStrategy: string,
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
  const byDelete = c.delete_strategy_requires_write_mode?.[deleteStrategy]
  if (byDelete && !byDelete.includes(mode)) {
    return `${deleteStrategy} requires write mode ${byDelete.join(' or ')}`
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
