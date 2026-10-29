import { describe, expect, it } from 'vitest'
import { MIN_PASSWORD, newPasswordNote, newPasswordReady } from './password'

describe('a new password', () => {
  it('is ready at the server minimum and when the confirmation matches', () => {
    expect(newPasswordReady('a'.repeat(MIN_PASSWORD), 'a'.repeat(MIN_PASSWORD))).toBe(true)
    expect(newPasswordReady('a'.repeat(MIN_PASSWORD - 1), 'a'.repeat(MIN_PASSWORD - 1))).toBe(false)
    expect(newPasswordReady('a'.repeat(MIN_PASSWORD), 'b'.repeat(MIN_PASSWORD))).toBe(false)
  })

  it('says the length until a confirmation is typed that differs', () => {
    expect(newPasswordNote('', '')).toBe(`At least ${MIN_PASSWORD} characters.`)
    expect(newPasswordNote('secret-1', 'secret-2')).toBe("The passwords don't match.")
    expect(newPasswordNote('secret-1', 'secret-1')).toBe(`At least ${MIN_PASSWORD} characters.`)
  })
})
