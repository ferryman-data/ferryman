// What the API's single sign-on callback says when it signs nobody in (`sso_error` in the
// address; engine/src/ferryman/api/sso.py). Only a code: the reason is in the API's log.
const MESSAGES: Record<string, string> = {
  no_account: 'No Ferryman user has the email you signed in with. Ask an administrator to add you.',
  unverified: "Your identity provider didn't confirm your email address, so you weren't signed in.",
  denied: 'The sign-in was canceled.',
}

export const SSO_ERROR_PARAM = 'sso_error'

export function ssoErrorText(code: string): string {
  return (
    (Object.hasOwn(MESSAGES, code) && MESSAGES[code]) ||
    "Single sign-on didn't complete. Try again, or ask an administrator to check the API's log."
  )
}

// The address without the code, which is also where signing in again should land.
export function withoutSsoError(path: string, search: string): string {
  const params = new URLSearchParams(search)
  params.delete(SSO_ERROR_PARAM)
  const rest = params.toString()
  return rest ? `${path}?${rest}` : path
}
