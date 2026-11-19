import { describe, expect, it } from 'vitest'
import { ssoErrorText, withoutSsoError } from './sso'

describe('ssoErrorText', () => {
  it('explains each code the API sends', () => {
    expect(ssoErrorText('no_account')).toMatch(/No Ferryman user has the email/)
    expect(ssoErrorText('unverified')).toMatch(/didn't confirm your email/)
    expect(ssoErrorText('denied')).toBe('The sign-in was canceled.')
  })

  it('says only that it did not complete for any other code, a made-up one included', () => {
    const generic = ssoErrorText('failed')
    expect(generic).toMatch(/didn't complete/)
    expect(ssoErrorText('<script>')).toBe(generic)
    expect(ssoErrorText('constructor')).toBe(generic)
  })
})

describe('withoutSsoError', () => {
  it('drops the code and keeps the rest of the address', () => {
    expect(withoutSsoError('/runs', '?status=FAILED&sso_error=failed')).toBe('/runs?status=FAILED')
    expect(withoutSsoError('/', '?sso_error=denied')).toBe('/')
    expect(withoutSsoError('/pipelines/new', '?step=2')).toBe('/pipelines/new?step=2')
  })
})
