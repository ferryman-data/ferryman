import { describe, expect, it } from 'vitest'
import { behaviorTagClass } from './behaviorTags'

describe('behaviorTagClass', () => {
  it('gives every value of one setting its own look', () => {
    for (const values of [
      ['FULL_LOAD', 'INCREMENTAL', 'CDC'],
      ['MERGE', 'APPEND', 'REPLACE'],
      ['IGNORE', 'SOFT_DELETE', 'HARD_DELETE'],
    ]) {
      expect(new Set(values.map(behaviorTagClass)).size).toBe(values.length)
    }
  })

  it('gives the two change reads, which behave alike, one look', () => {
    expect(behaviorTagClass('CHANGE_TRACKING')).toBe(behaviorTagClass('CDC'))
  })

  it('marks the two settings that remove destination rows alike', () => {
    expect(behaviorTagClass('REPLACE')).toBe('tag tone-magenta')
    expect(behaviorTagClass('HARD_DELETE')).toBe('tag tone-magenta')
  })

  it('gives the plain choice of each setting one quiet look', () => {
    for (const value of ['FULL_LOAD', 'MERGE', 'IGNORE', 'STOP']) {
      expect(behaviorTagClass(value)).toBe('tag tone-sand')
    }
  })

  it('leaves an unknown value, or an inherited name, as a plain tag', () => {
    expect(behaviorTagClass('SOMETHING_NEW')).toBe('tag')
    expect(behaviorTagClass('constructor')).toBe('tag')
  })
})
