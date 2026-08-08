import { describe, expect, it } from 'vitest'
import type { MatrixConstraints } from '../api/client'
import { deleteStrategyDisabledReason, writeModeDisabledReason } from './matrix'

const C: MatrixConstraints = {
  read_strategy_forces_write_mode: { CDC: 'MERGE' },
  write_mode_requires_read_strategy: { REPLACE: ['FULL_LOAD'] },
  delete_strategy_requires_read_strategy: { HARD_DELETE: ['FULL_LOAD', 'CDC'], SOFT_DELETE: ['FULL_LOAD'] },
  delete_strategy_requires_write_mode: { SOFT_DELETE: ['MERGE'] },
  primary_key_required: true,
}

describe('write mode matrix', () => {
  it('CDC allows only MERGE', () => {
    expect(writeModeDisabledReason('MERGE', 'CDC', 'IGNORE', C)).toBeNull()
    expect(writeModeDisabledReason('APPEND', 'CDC', 'IGNORE', C)).toMatch(/MERGE/)
    expect(writeModeDisabledReason('REPLACE', 'CDC', 'IGNORE', C)).toMatch(/MERGE/)
  })

  it('REPLACE requires FULL_LOAD', () => {
    expect(writeModeDisabledReason('REPLACE', 'INCREMENTAL', 'IGNORE', C)).toMatch(/FULL_LOAD/)
    expect(writeModeDisabledReason('REPLACE', 'FULL_LOAD', 'IGNORE', C)).toBeNull()
  })

  it('MERGE/APPEND are fine under FULL_LOAD and INCREMENTAL', () => {
    expect(writeModeDisabledReason('MERGE', 'INCREMENTAL', 'IGNORE', C)).toBeNull()
    expect(writeModeDisabledReason('APPEND', 'FULL_LOAD', 'IGNORE', C)).toBeNull()
  })
})

describe('delete strategy matrix', () => {
  it('HARD_DELETE requires FULL_LOAD or CDC', () => {
    expect(deleteStrategyDisabledReason('HARD_DELETE', 'INCREMENTAL', 'MERGE', C)).toMatch(
      /FULL_LOAD or CDC/,
    )
    expect(deleteStrategyDisabledReason('HARD_DELETE', 'FULL_LOAD', 'MERGE', C)).toBeNull()
    expect(deleteStrategyDisabledReason('HARD_DELETE', 'CDC', 'MERGE', C)).toBeNull()
  })

  it('IGNORE is always allowed', () => {
    expect(deleteStrategyDisabledReason('IGNORE', 'INCREMENTAL', 'MERGE', C)).toBeNull()
  })
})

describe('soft delete constraints', () => {
  it('disables APPEND when the delete strategy is SOFT_DELETE', () => {
    expect(writeModeDisabledReason('APPEND', 'FULL_LOAD', 'SOFT_DELETE', C)).toMatch(/MERGE/)
    expect(writeModeDisabledReason('MERGE', 'FULL_LOAD', 'SOFT_DELETE', C)).toBeNull()
  })

  it('disables SOFT_DELETE outside FULL_LOAD', () => {
    expect(deleteStrategyDisabledReason('SOFT_DELETE', 'INCREMENTAL', 'MERGE', C)).toMatch(/FULL_LOAD/)
    expect(deleteStrategyDisabledReason('SOFT_DELETE', 'FULL_LOAD', 'MERGE', C)).toBeNull()
  })

  it('disables SOFT_DELETE when the write mode is not MERGE', () => {
    expect(deleteStrategyDisabledReason('SOFT_DELETE', 'FULL_LOAD', 'APPEND', C)).toMatch(/MERGE/)
  })
})
