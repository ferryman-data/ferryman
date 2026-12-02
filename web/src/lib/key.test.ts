import { describe, expect, it } from 'vitest'
import { keyMarkOf, sameKey, unverifiedKey, unverifiedTitle } from './key'

const pk = { columns: ['id'], primary: true }
const pair = { columns: ['tenant_id', 'slug'], primary: false }
const all = ['id', 'tenant_id', 'slug', 'region']

describe('unverifiedKey', () => {
  it('needs nothing accepted where the source declares no keys at all', () => {
    expect(unverifiedKey(['anything'], null, [])).toBeNull()
  })

  it('takes a declared key, in any order, and any key that holds one whole', () => {
    expect(unverifiedKey(['id'], [pk, pair], all)).toBeNull()
    expect(unverifiedKey(['slug', 'tenant_id'], [pk, pair], all)).toBeNull()
    expect(unverifiedKey(['region', 'id'], [pk], all)).toBeNull()
  })

  it('says columns that hold no declared key replace the table\u2019s', () => {
    expect(unverifiedKey(['region'], [pk], all)).toBe('REPLACES_SOURCE_KEY')
    // Part of a key proves nothing.
    expect(unverifiedKey(['tenant_id'], [pair], all)).toBe('REPLACES_SOURCE_KEY')
  })

  it('says a table or view with no key has none to replace', () => {
    expect(unverifiedKey(['region'], [], all)).toBe('NO_SOURCE_KEY')
  })

  it('says a declared key with a column beside it that can be empty is not the table\u2019s', () => {
    // As the engine does: such a key is stored nowhere, so it is accepted, not passed.
    expect(unverifiedKey(['id', 'region'], [pk], ['id'])).toBe('REPLACES_SOURCE_KEY')
  })

  it('judges nothing until a column is ticked', () => {
    expect(unverifiedKey([], [], all)).toBeNull()
  })
})

describe('keyMarkOf', () => {
  it('holds an acceptance for one key of one table', () => {
    const mark = keyMarkOf('NO_SOURCE_KEY', ['b', 'a'], ['c1', 'public', 'orders_view'])
    expect(keyMarkOf('NO_SOURCE_KEY', ['a', 'b'], ['c1', 'public', 'orders_view'])).toBe(mark)
    expect(keyMarkOf('NO_SOURCE_KEY', ['a', 'b'], ['c1', 'public', 'late_view'])).not.toBe(mark)
    expect(keyMarkOf('NO_SOURCE_KEY', ['a', 'b'], ['c2', 'public', 'orders_view'])).not.toBe(mark)
    expect(keyMarkOf('REPLACES_SOURCE_KEY', ['a', 'b'], ['c1', 'public', 'orders_view'])).not.toBe(mark)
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
