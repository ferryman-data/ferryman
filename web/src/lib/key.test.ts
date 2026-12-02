import { describe, expect, it } from 'vitest'
import { sameKey, unverifiedKey, unverifiedTitle } from './key'

const pk = { columns: ['id'], primary: true }
const pair = { columns: ['tenant_id', 'slug'], primary: false }

describe('unverifiedKey', () => {
  it('needs nothing accepted where the source declares no keys at all', () => {
    expect(unverifiedKey(['anything'], null)).toBeNull()
  })

  it('takes a declared key, in any order, and any key that holds one whole', () => {
    expect(unverifiedKey(['id'], [pk, pair])).toBeNull()
    expect(unverifiedKey(['slug', 'tenant_id'], [pk, pair])).toBeNull()
    expect(unverifiedKey(['region', 'id'], [pk])).toBeNull()
  })

  it('says columns that hold no declared key replace the table\u2019s', () => {
    expect(unverifiedKey(['region'], [pk])).toBe('REPLACES_SOURCE_KEY')
    // Part of a key proves nothing.
    expect(unverifiedKey(['tenant_id'], [pair])).toBe('REPLACES_SOURCE_KEY')
  })

  it('says a table or view with no key has none to replace', () => {
    expect(unverifiedKey(['region'], [])).toBe('NO_SOURCE_KEY')
  })

  it('judges nothing until a column is ticked', () => {
    expect(unverifiedKey([], [])).toBeNull()
  })
})

describe('sameKey', () => {
  it('ignores the order of the columns', () => {
    expect(sameKey(['a', 'b'], ['b', 'a'])).toBe(true)
    expect(sameKey(['a'], ['a', 'b'])).toBe(false)
    expect(sameKey(['a,b'], ['a', 'b'])).toBe(false)
  })
})

describe('unverifiedTitle', () => {
  it('names why the key cannot be checked', () => {
    expect(unverifiedTitle('NO_SOURCE_KEY', true)).toContain('a view declares no key')
    expect(unverifiedTitle('NO_SOURCE_KEY', false)).toContain('no unique key of the table covers it')
    expect(unverifiedTitle('REPLACES_SOURCE_KEY', false)).toContain('replaces the key the table declares')
  })
})
