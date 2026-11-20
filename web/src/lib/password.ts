// Mirrors NewPassword in engine/src/ferryman/api/schemas.py.
export const MIN_PASSWORD = 8

// The rule, under the new password it describes.
export const PASSWORD_RULE = `At least ${MIN_PASSWORD} characters.`

// Under the confirmation, once it differs from the password; null until then.
export const passwordMismatch = (password: string, confirm: string): string | null =>
  confirm !== '' && confirm !== password ? "The passwords don't match." : null

// Why a new password can't be saved yet, for the line under a dialog's buttons: only what
// the lines under the fields (PASSWORD_RULE, passwordMismatch) don't already say.
export function newPasswordProblem(password: string, confirm: string): string | null {
  if (password === '') return 'Enter a password.'
  if (confirm === '') return 'Confirm the password.'
  return null
}

export const newPasswordReady = (password: string, confirm: string) =>
  password.length >= MIN_PASSWORD && password === confirm
