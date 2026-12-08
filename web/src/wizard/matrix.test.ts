import { describe, expect, it } from 'vitest'
import type { MatrixConstraints } from '../api/client'
import { deleteStrategyInvalidReason, noDeletesReason, writeModeInvalidReason } from './matrix'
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
        writeModeInvalidReason(write as string, read as string, C) === null &&
        deleteStrategyInvalidReason(del as string, read as string, write as string, C) === null
      return offered !== accepted
    })
    expect(wrong).toEqual([])
    expect(contract.combinations.length).toBeGreaterThanOrEqual(18)
  })
})

describe('write mode matrix', () => {
  it('CDC allows only MERGE', () => {
    expect(writeModeInvalidReason('MERGE', 'CDC', C)).toBeNull()
    expect(writeModeInvalidReason('APPEND', 'CDC', C)).toMatch(/Merge/)
    expect(writeModeInvalidReason('REPLACE', 'CDC', C)).toMatch(/Merge/)
  })

  it('REPLACE requires FULL_LOAD', () => {
    expect(writeModeInvalidReason('REPLACE', 'INCREMENTAL', C)).toMatch(/Full load/)
    expect(writeModeInvalidReason('REPLACE', 'FULL_LOAD', C)).toBeNull()
  })

  it('MERGE/APPEND are fine under FULL_LOAD and INCREMENTAL', () => {
    expect(writeModeInvalidReason('MERGE', 'INCREMENTAL', C)).toBeNull()
    expect(writeModeInvalidReason('APPEND', 'FULL_LOAD', C)).toBeNull()
  })
})

describe('delete strategy matrix', () => {
  it('HARD_DELETE requires FULL_LOAD or CDC', () => {
    expect(deleteStrategyInvalidReason('HARD_DELETE', 'INCREMENTAL', 'MERGE', C)).toMatch(/Full load or CDC/)
    expect(deleteStrategyInvalidReason('HARD_DELETE', 'FULL_LOAD', 'MERGE', C)).toBeNull()
    expect(deleteStrategyInvalidReason('HARD_DELETE', 'CDC', 'MERGE', C)).toBeNull()
  })

  it('IGNORE is always allowed', () => {
    expect(deleteStrategyInvalidReason('IGNORE', 'INCREMENTAL', 'MERGE', C)).toBeNull()
  })
})

describe('soft delete constraints', () => {
  it('does not narrow write mode by the delete strategy', () => {
    // Deliberate: the sections narrow downward only. If write mode were also narrowed by
    // delete strategy the two would hide each other's options and a user who picked
    // SOFT_DELETE could never get back to APPEND. The delete strategy adapts instead.
    expect(writeModeInvalidReason('APPEND', 'FULL_LOAD', C)).toBeNull()
    expect(writeModeInvalidReason('MERGE', 'FULL_LOAD', C)).toBeNull()
  })

  it('disables SOFT_DELETE outside FULL_LOAD and the change reads', () => {
    expect(deleteStrategyInvalidReason('SOFT_DELETE', 'INCREMENTAL', 'MERGE', C)).toMatch(/Full load/)
    for (const read of ['FULL_LOAD', 'CDC', 'CHANGE_TRACKING'])
      expect(deleteStrategyInvalidReason('SOFT_DELETE', read, 'MERGE', C)).toBeNull()
  })

  it('disables SOFT_DELETE when the write mode is not MERGE', () => {
    expect(deleteStrategyInvalidReason('SOFT_DELETE', 'FULL_LOAD', 'APPEND', C)).toMatch(/Merge/)
  })
})

describe('a source whose changes never include a delete', () => {
  const cosmos = { display_name: 'Azure Cosmos DB', change_read_deletes: false }

  it('takes only IGNORE with its change read', () => {
    expect(noDeletesReason('HARD_DELETE', 'CDC', cosmos)).toBe(
      "Azure Cosmos DB's changes never include a delete",
    )
    expect(noDeletesReason('SOFT_DELETE', 'CDC', cosmos)).not.toBeNull()
    expect(noDeletesReason('IGNORE', 'CDC', cosmos)).toBeNull()
  })

  it('keeps every delete strategy for its full load', () => {
    expect(noDeletesReason('HARD_DELETE', 'FULL_LOAD', cosmos)).toBeNull()
  })

  it('is no rule for a source that carries them, or one not yet known', () => {
    expect(noDeletesReason('HARD_DELETE', 'CDC', { display_name: 'PostgreSQL' })).toBeNull()
    expect(noDeletesReason('HARD_DELETE', 'CDC', undefined)).toBeNull()
  })
})
