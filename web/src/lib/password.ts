// Mirrors NewPassword in engine/src/dataroute/api/schemas.py.
export const MIN_PASSWORD = 8

// The line under a new password and its confirmation: what they still need.
export function newPasswordNote(password: string, confirm: string): string {
  return confirm !== '' && confirm !== password
    ? "The passwords don't match."
    : `At least ${MIN_PASSWORD} characters.`
}

export const newPasswordReady = (password: string, confirm: string) =>
  password.length >= MIN_PASSWORD && password === confirm
