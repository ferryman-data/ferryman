import { describe, expect, it } from 'vitest'
import { accessText, credentialIdentity } from './cloud'

describe('credentialIdentity', () => {
  it('is the app for Azure, and the key and the role it assumes for AWS', () => {
    expect(credentialIdentity({ provider: 'azure', settings: { directory_id: 'd', client_id: 'app' } })).toBe(
      'app',
    )
    expect(credentialIdentity({ provider: 'aws', settings: { access_key_id: 'AKIA', region: 'r' } })).toBe(
      'AKIA',
    )
    expect(
      credentialIdentity({
        provider: 'aws',
        settings: { access_key_id: 'AKIA', region: 'r', role_arn: 'arn' },
      }),
    ).toBe('AKIA → arn')
  })
})

describe('accessText', () => {
  it('says who may use a credential', () => {
    expect(accessText(null, {})).toBe('Everyone who can create connections')
    expect(accessText([], {})).toBe('Admins only')
    expect(accessText(['r1', 'gone'], { r1: 'Operators' })).toBe('Admins, Operators, gone')
  })
})
