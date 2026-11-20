import { describe, expect, it } from 'vitest'
import {
  MIN_PASSWORD,
  PASSWORD_RULE,
  newPasswordProblem,
  newPasswordReady,
  passwordMismatch,
} from './password'

describe('a new password', () => {
  it('is ready at the server minimum and when the confirmation matches', () => {
    expect(newPasswordReady('a'.repeat(MIN_PASSWORD), 'a'.repeat(MIN_PASSWORD))).toBe(true)
    expect(newPasswordReady('a'.repeat(MIN_PASSWORD - 1), 'a'.repeat(MIN_PASSWORD - 1))).toBe(false)
    expect(newPasswordReady('a'.repeat(MIN_PASSWORD), 'b'.repeat(MIN_PASSWORD))).toBe(false)
  })

  it('states the rule always, and a mismatch only once a confirmation differs', () => {
    expect(PASSWORD_RULE).toBe(`At least ${MIN_PASSWORD} characters.`)
    expect(passwordMismatch('secret-1', '')).toBeNull()
    expect(passwordMismatch('secret-1', 'secret-2')).toBe("The passwords don't match.")
    expect(passwordMismatch('secret-1', 'secret-1')).toBeNull()
  })

  it("gives a disabled button's reason only where the lines under the fields give none", () => {
    expect(newPasswordProblem('', '')).toBe('Enter a password.')
    expect(newPasswordProblem('secret-1', '')).toBe('Confirm the password.')
    // Too short and no match are said under the fields already.
    expect(newPasswordProblem('short', 'short')).toBeNull()
    expect(newPasswordProblem('secret-1', 'secret-2')).toBeNull()
  })
})
