import { describe, expect, it } from 'vitest'
import { schemaChangeText } from './schemaChanges'

describe('schemaChangeText', () => {
  it.each([
    [{ column: 'email', change: 'added', to: 'text' }, 'Added email (text)'],
    [
      { column: 'name', change: 'widened', from: 'character varying(10)', to: 'text' },
      'Widened name from character varying(10) to text',
    ],
    [
      { column: 'code', change: 'converted', from: 'integer', to: 'text' },
      'Changed code from integer to text, converting its values',
    ],
    [
      { column: 'code', change: 'kept_as', from: 'text', to: 'integer', kept_as: 'code_before_20261028' },
      'Changed code from text to integer: its earlier values are kept in code_before_20261028, and it is filled from the source',
    ],
    [
      { column: 'legacy', change: 'no_longer_in_source' },
      'legacy is no longer in the source: kept, empty in new rows',
    ],
    [{ column: 'nn', change: 'not_null_set' }, 'nn no longer accepts empty values, as at the source'],
    [{ column: 'nn', change: 'not_null_dropped' }, 'nn accepts empty values, as at the source'],
    [
      { column: 'id, region', change: 'key_replaced', from: 'id', to: 'id, region' },
      "Replaced the table's primary key (id) with a unique key on (id, region), the pipeline's key",
    ],
  ] as const)('says %o in words', (change, text) => {
    expect(schemaChangeText(change)).toBe(text)
  })
})
