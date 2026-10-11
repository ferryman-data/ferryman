import { describe, expect, it } from 'vitest'
import type { MatrixConstraints } from '../api/client'
import { deleteStrategyDisabledReason, writeModeDisabledReason } from './matrix'
import contract from './matrix.contract.json'

// What the server publishes (/catalog/options) and enforces (validate_capabilities);
// engine/tests/api/test_catalog.py keeps the file equal to both.
const C: MatrixConstraints = contract.constraints

describe('matrix contract', () => {
  it('offers exactly the combinations the server accepts', () => {
    // L-21: these tests used hand-copied constraints and the server side checked a Python
    // copy of this predicate, so the copies could drift with every test green.
    const wrong = contract.combinations.filter(([read, write, del, accepted]) => {
      const offered =
        writeModeDisabledReason(write as string, read as string, C) === null &&
        deleteStrategyDisabledReason(del as string, read as string, write as string, C) === null
      return offered !== accepted
    })
    expect(wrong).toEqual([])
    expect(contract.combinations.length).toBeGreaterThanOrEqual(18)
  })
})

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
  it('does not narrow write mode by the delete strategy', () => {
    // Deliberate: the sections narrow downward only. If write mode were also narrowed by
    // delete strategy the two would hide each other's options and a user who picked
    // SOFT_DELETE could never get back to APPEND. The delete strategy adapts instead.
    expect(writeModeDisabledReason('APPEND', 'FULL_LOAD', C)).toBeNull()
    expect(writeModeDisabledReason('MERGE', 'FULL_LOAD', C)).toBeNull()
  })

  it('disables SOFT_DELETE outside FULL_LOAD', () => {
    expect(deleteStrategyDisabledReason('SOFT_DELETE', 'INCREMENTAL', 'MERGE', C)).toMatch(/FULL_LOAD/)
    expect(deleteStrategyDisabledReason('SOFT_DELETE', 'FULL_LOAD', 'MERGE', C)).toBeNull()
  })

  it('disables SOFT_DELETE when the write mode is not MERGE', () => {
    expect(deleteStrategyDisabledReason('SOFT_DELETE', 'FULL_LOAD', 'APPEND', C)).toMatch(/MERGE/)
  })
})
