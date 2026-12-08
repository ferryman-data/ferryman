import { describe, expect, it } from 'vitest'
import { behaviorName, behaviorTagClass } from './behaviorTags'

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

describe('behaviorName', () => {
  it('says each value in words, as the screen does', () => {
    expect(behaviorName('FULL_LOAD')).toBe('Full load')
    expect(behaviorName('CHANGE_TRACKING')).toBe('Change tracking')
    expect(behaviorName('CDC')).toBe('CDC')
    expect(behaviorName('SOFT_DELETE')).toBe('Soft delete')
    expect(behaviorName('REBUILD')).toBe('Rebuild')
  })

  it('shows a value it has no words for as it is', () => {
    expect(behaviorName('SOMETHING_NEW')).toBe('SOMETHING_NEW')
    expect(behaviorName('constructor')).toBe('constructor')
  })
})
