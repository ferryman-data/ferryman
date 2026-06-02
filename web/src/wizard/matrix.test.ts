import { describe, expect, it } from 'vitest'
import type { MatrixConstraints } from '../api/client'
import { deleteStrategyDisabledReason, writeModeDisabledReason } from './matrix'

const C: MatrixConstraints = {
  read_strategy_forces_write_mode: { CDC: 'MERGE' },
  write_mode_requires_read_strategy: { REPLACE: ['FULL_LOAD'] },
  delete_strategy_requires_read_strategy: { HARD_DELETE: ['FULL_LOAD', 'CDC'] },
  primary_key_required: true,
}

describe('write mode matrix', () => {
  it('CDC allows only MERGE', () => {
    expect(writeModeDisabledReason('MERGE', 'CDC', C)).toBeNull()
    expect(writeModeDisabledReason('APPEND', 'CDC', C)).toMatch(/MERGE/)
    expect(writeModeDisabledReason('REPLACE', 'CDC', C)).toMatch(/MERGE/)
  })

  it('REPLACE requires FULL_LOAD', () => {
    expect(writeModeDisabledReason('REPLACE', 'INCREMENTAL', C)).toMatch(/FULL_LOAD/)
    expect(writeModeDisabledReason('REPLACE', 'FULL_LOAD', C)).toBeNull()
  })

  it('MERGE/APPEND are fine under FULL_LOAD and INCREMENTAL', () => {
    expect(writeModeDisabledReason('MERGE', 'INCREMENTAL', C)).toBeNull()
    expect(writeModeDisabledReason('APPEND', 'FULL_LOAD', C)).toBeNull()
  })
})

describe('delete strategy matrix', () => {
  it('HARD_DELETE requires FULL_LOAD or CDC', () => {
    expect(deleteStrategyDisabledReason('HARD_DELETE', 'INCREMENTAL', C)).toMatch(
      /FULL_LOAD or CDC/,
    )
    expect(deleteStrategyDisabledReason('HARD_DELETE', 'FULL_LOAD', C)).toBeNull()
    expect(deleteStrategyDisabledReason('HARD_DELETE', 'CDC', C)).toBeNull()
  })

  it('IGNORE is always allowed', () => {
    expect(deleteStrategyDisabledReason('IGNORE', 'INCREMENTAL', C)).toBeNull()
  })
})
