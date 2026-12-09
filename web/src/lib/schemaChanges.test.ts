import { describe, expect, it } from 'vitest'
import { changedWhen, schemaChangeParts, schemaChangeText } from './schemaChanges'

describe('schemaChangeText', () => {
  it.each([
    [{ column: 'email', change: 'added', to: 'text' }, 'Column email added (text)'],
    [
      { column: 'name', change: 'widened', from: 'character varying(10)', to: 'text' },
      'Column name changed from character varying(10) to text',
    ],
    [
      { column: 'code', change: 'converted', from: 'integer', to: 'text' },
      'Column code changed from integer to text',
    ],
    [
      { column: 'code', change: 'kept_as', from: 'text', to: 'integer', kept_as: 'code_before_20261028' },
      'Column code changed from text to integer, earlier values kept in code_before_20261028',
    ],
    [{ column: 'legacy', change: 'no_longer_in_source' }, 'Column legacy no longer in the source'],
    [{ column: 'nn', change: 'not_null_set' }, 'Column nn no longer allows nulls'],
    [{ column: 'nn', change: 'not_null_dropped' }, 'Column nn now allows nulls'],
    [
      { column: 'id, region', change: 'key_replaced', from: 'id', to: 'id, region' },
      'Primary key changed from id to id, region',
    ],
  ] as const)('says %o in words', (change, text) => {
    expect(schemaChangeText(change)).toBe(text)
  })
})

describe('schemaChangeParts', () => {
  it('sets each name apart from the words around it', () => {
    expect(
      schemaChangeParts({
        column: 'code',
        change: 'kept_as',
        from: 'text',
        to: 'integer',
        kept_as: 'code_old',
      }),
    ).toEqual([
      'Column ',
      { name: 'code' },
      ' changed from text to integer, earlier values kept in ',
      { name: 'code_old' },
    ])
  })
})

describe('changedWhen', () => {
  it('says the year: a history outlives its runs', () => {
    expect(changedWhen('2025-10-03T11:42:00Z')).toContain('2025')
  })
})
