import type { MatrixConstraints } from '../api/client'

// Mirrors the server's connectors/validation.py. Returns a human reason if the option is
// invalid for the chosen read strategy (so the wizard can disable-with-reason), else null.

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
  c: MatrixConstraints,
): string | null {
  const requires = c.delete_strategy_requires_read_strategy[strategy]
  if (requires && !requires.includes(readStrategy)) {
    return `${strategy} requires read strategy ${requires.join(' or ')}`
  }
  return null
}
