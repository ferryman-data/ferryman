import { describe, expect, it } from 'vitest'
import { givenOut, namesTyped, storeAccessText, storeSignIn } from './secretStores'

describe('secret store wording', () => {
  it('says how a store signs in', () => {
    expect(storeSignIn({ sign_in: 'host', cloud_credential: null })).toBe("The host's identity")
    expect(
      storeSignIn({
        sign_in: 'credential',
        cloud_credential: { id: 'c1', name: 'prod-azure', provider: 'azure' },
      }),
    ).toBe('prod-azure')
  })

  it('says what a store gives out', () => {
    expect(givenOut([])).toBe('None')
    expect(givenOut(['db-*', 'warehouse-password'])).toBe('db-*, warehouse-password')
    expect(givenOut(['db-*', '*'])).toBe('Every secret')
  })

  it('reads the names typed, a line or a comma apart, once each', () => {
    expect(namesTyped(' db-* \n\nwarehouse-password, db-*\n')).toEqual(['db-*', 'warehouse-password'])
    expect(namesTyped('  \n')).toEqual([])
  })

  it('says who can use a store', () => {
    expect(storeAccessText(null, {})).toBe('Everyone who can edit connections')
    expect(storeAccessText([], {})).toBe('Admins only')
    expect(storeAccessText(['t1', 't2'], { t1: 'Analysts' })).toBe('Admins, Analysts, t2')
  })
})
