import { describe, expect, it } from 'vitest'
import { nameMisfit } from './targetName'

const folder = {
  pattern: '^[A-Za-z0-9][A-Za-z0-9._-]*(/[A-Za-z0-9][A-Za-z0-9._-]*)*$',
  'x-pattern-hint': "use letters, digits, '.', '_' and '-'.",
}

describe('nameMisfit', () => {
  it('says why a name the pattern refuses cannot be used', () => {
    expect(nameMisfit(folder, 'my orders')).toBe(
      "'my orders' can't be used: use letters, digits, '.', '_' and '-'.",
    )
    expect(nameMisfit(folder, '_hidden')).not.toBeNull()
  })

  it('accepts a matching name, an empty one, and any name without a pattern', () => {
    expect(nameMisfit(folder, 'sales/orders')).toBeNull()
    expect(nameMisfit(folder, '')).toBeNull()
    expect(nameMisfit({ title: 'Table' }, 'my orders')).toBeNull()
    expect(nameMisfit(undefined, 'x')).toBeNull()
  })
})
