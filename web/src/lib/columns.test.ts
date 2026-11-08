import { describe, expect, it } from 'vitest'
import { columnsChoice, copiedColumns, toggled } from './columns'

const names = ['id', 'name', 'secret', 'updated_at']

describe('copiedColumns', () => {
  it('copies every column but those left out, in the table order', () => {
    expect(copiedColumns(names, ['secret'], [])).toEqual(['id', 'name', 'updated_at'])
  })

  it('always copies the key and the cursor', () => {
    expect(copiedColumns(names, ['id', 'updated_at', 'secret'], ['id', 'updated_at'])).toEqual([
      'id',
      'name',
      'updated_at',
    ])
  })
})

describe('columnsChoice', () => {
  it('sends nothing while every column is copied, so one added later is copied too', () => {
    expect(columnsChoice(names, [], ['id'])).toBeUndefined()
    // Leaving out only the key leaves out nothing.
    expect(columnsChoice(names, ['id'], ['id'])).toBeUndefined()
  })

  it('sends the copied list once a column is left out', () => {
    expect(columnsChoice(names, ['secret'], ['id'])).toEqual(['id', 'name', 'updated_at'])
  })

  it('ignores a left-out column the table no longer has', () => {
    expect(columnsChoice(names, ['gone'], ['id'])).toBeUndefined()
  })
})

describe('toggled', () => {
  it('adds a column that is missing and removes one that is there', () => {
    expect(toggled(['a'], 'b')).toEqual(['a', 'b'])
    expect(toggled(['a', 'b'], 'a')).toEqual(['b'])
  })
})
