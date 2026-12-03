import { renderHook } from '@testing-library/react'
import { describe, expect, it, vi } from 'vitest'
import type { CatalogOptions, ConnectorCatalogEntry } from '../api/client'
import { deleteReasonOf, noRowCapOf, readReasonOf, useBehaviorCorrection, writeReasonOf } from './behavior'
import { deleteStrategyInvalidReason, writeModeInvalidReason } from './matrix'

const options: CatalogOptions = {
  read_strategies: [
    { value: 'FULL_LOAD', description: 'whole table' },
    { value: 'INCREMENTAL', description: 'past a cursor' },
    { value: 'CDC', description: 'change stream' },
  ],
  write_modes: [
    { value: 'APPEND', description: 'insert only' },
    { value: 'MERGE', description: 'upsert' },
    { value: 'REPLACE', description: 'truncate and load' },
  ],
  delete_strategies: [
    { value: 'HARD_DELETE', description: 'remove' },
    { value: 'SOFT_DELETE', description: 'mark' },
    { value: 'IGNORE', description: 'keep' },
  ],
  type_change_policies: [{ value: 'STOP', description: 'stop' }],
  schedule_types: [{ value: 'MANUAL', description: 'on demand' }],
  run_statuses: [{ value: 'SUCCEEDED', description: 'ok' }],
  run_timeout_default_seconds: 86400,
  constraints: {
    read_strategy_forces_write_mode: { CDC: 'MERGE' },
    write_mode_requires_read_strategy: { REPLACE: ['FULL_LOAD'] },
    delete_strategy_requires_read_strategy: {
      HARD_DELETE: ['FULL_LOAD', 'CDC'],
      SOFT_DELETE: ['FULL_LOAD'],
    },
    delete_strategy_requires_write_mode: { SOFT_DELETE: ['MERGE'] },
    primary_key_required: true,
  },
}

const dest = {
  name: 'postgres',
  display_name: 'PostgreSQL',
  role: 'destination',
  config_schema: {},
  supported_write_modes: ['APPEND', 'MERGE', 'REPLACE'],
  supported_delete_strategies: ['HARD_DELETE', 'SOFT_DELETE', 'IGNORE'],
} as ConnectorCatalogEntry

const anyTable = { noCdc: false, noIncremental: false, unverifiedKey: false }

describe('readReasonOf', () => {
  const supported = ['FULL_LOAD', 'INCREMENTAL', 'CDC']

  it('offers what the source supports', () => {
    expect(readReasonOf(supported, anyTable, 'CDC')).toBeNull()
  })

  it("says the source doesn't support a strategy", () => {
    expect(readReasonOf(['FULL_LOAD'], anyTable, 'CDC')).toBe("source doesn't support CDC")
  })

  it('says a table has no change feed', () => {
    expect(readReasonOf(supported, { ...anyTable, noCdc: true }, 'CDC')).toBe(
      'this table has no change feed to read',
    )
  })

  it("says a table can't be read incrementally", () => {
    expect(readReasonOf(supported, { ...anyTable, noIncremental: true }, 'INCREMENTAL')).toBe(
      "this table can't be read incrementally",
    )
    expect(readReasonOf(supported, { ...anyTable, noIncremental: true }, 'FULL_LOAD')).toBeNull()
  })

  // #580: a delete event carries only the key the table declares.
  it('offers no change read with a key the source cannot prove unique', () => {
    const limits = { ...anyTable, unverifiedKey: true }
    const all = [...supported, 'CHANGE_TRACKING']
    expect(readReasonOf(all, limits, 'CDC')).toBe('it needs a key the source table declares')
    expect(readReasonOf(all, limits, 'CHANGE_TRACKING')).toBe('it needs a key the source table declares')
    expect(readReasonOf(all, limits, 'FULL_LOAD')).toBeNull()
    expect(readReasonOf(all, limits, 'INCREMENTAL')).toBeNull()
  })
})

describe('writeReasonOf', () => {
  it("says the destination doesn't support a mode", () => {
    const appendOnly = { ...dest, supported_write_modes: ['APPEND'] }
    expect(writeReasonOf(appendOnly, options, 'FULL_LOAD', 'MERGE')).toBe("destination doesn't support MERGE")
  })

  it("gives the matrix's reason", () => {
    const reason = writeModeInvalidReason('REPLACE', 'INCREMENTAL', options.constraints)
    expect(reason).not.toBeNull()
    expect(writeReasonOf(dest, options, 'INCREMENTAL', 'REPLACE')).toBe(reason)
    expect(writeReasonOf(dest, options, 'FULL_LOAD', 'REPLACE')).toBeNull()
  })

  it('has no reason before the options or the connector arrive', () => {
    expect(writeReasonOf(undefined, null, 'INCREMENTAL', 'REPLACE')).toBeNull()
  })
})

describe('deleteReasonOf', () => {
  it("says the destination doesn't support a strategy", () => {
    const keepOnly = { ...dest, supported_delete_strategies: ['IGNORE'] }
    expect(deleteReasonOf(keepOnly, options, 'FULL_LOAD', 'MERGE', 'HARD_DELETE', undefined)).toBe(
      "destination doesn't support HARD_DELETE",
    )
  })

  it("gives the matrix's reason", () => {
    const reason = deleteStrategyInvalidReason('SOFT_DELETE', 'FULL_LOAD', 'APPEND', options.constraints)
    expect(reason).not.toBeNull()
    expect(deleteReasonOf(dest, options, 'FULL_LOAD', 'APPEND', 'SOFT_DELETE', undefined)).toBe(reason)
    expect(deleteReasonOf(dest, options, 'FULL_LOAD', 'MERGE', 'SOFT_DELETE', undefined)).toBeNull()
  })

  it('refuses a delete strategy with a change read that never carries a delete', () => {
    const cosmos = {
      ...dest,
      role: 'source' as const,
      display_name: 'Azure Cosmos DB',
      change_read_deletes: false,
    }
    expect(deleteReasonOf(dest, options, 'CDC', 'MERGE', 'HARD_DELETE', cosmos)).toBe(
      "Azure Cosmos DB's changes never include a delete",
    )
    expect(deleteReasonOf(dest, options, 'CDC', 'MERGE', 'IGNORE', cosmos)).toBeNull()
  })
})

describe('useBehaviorCorrection', () => {
  const base = {
    options,
    supportedRead: ['FULL_LOAD', 'INCREMENTAL', 'CDC'],
    limits: anyTable,
    dest,
    source: undefined,
    destConnId: 'd1',
    readStrategy: 'FULL_LOAD',
    writeMode: 'MERGE',
    deleteStrategy: 'IGNORE',
  }
  const spies = () => ({ onRead: vi.fn(), onWrite: vi.fn(), onDelete: vi.fn() })

  it('moves a delete strategy off one the source never reports', () => {
    const s = spies()
    const cosmos = {
      ...dest,
      role: 'source' as const,
      display_name: 'Azure Cosmos DB',
      change_read_deletes: false,
    }
    renderHook(() =>
      useBehaviorCorrection({
        ...base,
        source: cosmos,
        readStrategy: 'CDC',
        deleteStrategy: 'HARD_DELETE',
        ...s,
      }),
    )
    expect(s.onDelete).toHaveBeenCalledWith('IGNORE')
  })

  it('leaves choices that are all still offered', () => {
    const s = spies()
    renderHook(() => useBehaviorCorrection({ ...base, ...s }))
    expect(s.onRead).not.toHaveBeenCalled()
    expect(s.onWrite).not.toHaveBeenCalled()
    expect(s.onDelete).not.toHaveBeenCalled()
  })

  it('moves the write mode to the first one still offered', () => {
    const s = spies()
    renderHook(() =>
      useBehaviorCorrection({ ...base, readStrategy: 'INCREMENTAL', writeMode: 'REPLACE', ...s }),
    )
    expect(s.onWrite).toHaveBeenCalledWith('APPEND')
  })

  it('moves the delete handling to the first one still offered', () => {
    const s = spies()
    renderHook(() =>
      useBehaviorCorrection({ ...base, readStrategy: 'INCREMENTAL', deleteStrategy: 'HARD_DELETE', ...s }),
    )
    expect(s.onDelete).toHaveBeenCalledWith('IGNORE')
  })

  it("moves the read strategy off one the source doesn't support", () => {
    const s = spies()
    renderHook(() => useBehaviorCorrection({ ...base, supportedRead: ['INCREMENTAL', 'CDC'], ...s }))
    expect(s.onRead).toHaveBeenCalledWith('INCREMENTAL')
  })

  it("moves the read strategy off one this table can't take", () => {
    const s = spies()
    renderHook(() =>
      useBehaviorCorrection({
        ...base,
        readStrategy: 'INCREMENTAL',
        limits: { noCdc: false, noIncremental: true, unverifiedKey: false },
        ...s,
      }),
    )
    expect(s.onRead).toHaveBeenCalledWith('FULL_LOAD')
  })

  it('moves the read strategy off a change read once the key is one the source cannot prove', () => {
    const s = spies()
    renderHook(() =>
      useBehaviorCorrection({
        ...base,
        readStrategy: 'CDC',
        supportedRead: ['CDC', 'FULL_LOAD', 'INCREMENTAL'],
        limits: { noCdc: false, noIncremental: false, unverifiedKey: true },
        ...s,
      }),
    )
    expect(s.onRead).toHaveBeenCalledWith('FULL_LOAD')
  })

  it('waits for the options before correcting a write mode', () => {
    const s = spies()
    renderHook(() =>
      useBehaviorCorrection({
        ...base,
        options: null,
        readStrategy: 'INCREMENTAL',
        writeMode: 'REPLACE',
        ...s,
      }),
    )
    expect(s.onWrite).not.toHaveBeenCalled()
  })
})

describe('noRowCapOf', () => {
  const source = (row_cap?: boolean): ConnectorCatalogEntry => ({
    name: 'azurecosmos',
    display_name: 'Azure Cosmos DB',
    role: 'source',
    config_schema: {},
    ...(row_cap === undefined ? {} : { row_cap }),
  })

  it("says why Rows per run isn't offered for a source that can't stop at a row count", () => {
    expect(noRowCapOf(source(false))).toBe(
      "Rows per run is not offered here: Azure Cosmos DB can't stop a read at a number of rows.",
    )
  })

  it('offers it for any other source, and before the catalog has loaded', () => {
    expect(noRowCapOf(source(true))).toBeUndefined()
    expect(noRowCapOf(source())).toBeUndefined()
    expect(noRowCapOf(undefined)).toBeUndefined()
  })
})
