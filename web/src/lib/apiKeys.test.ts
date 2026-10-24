import { describe, expect, it } from 'vitest'
import { expiryText } from './apiKeys'

const now = new Date('2026-10-24T12:00:00Z')
const key = (expires_at: string, expired = false) => ({ expires_at, expired })

describe('expiryText', () => {
  it('counts days left, rounded up, and is quiet while there are plenty', () => {
    expect(expiryText(key('2027-01-22T12:00:00Z'), now)).toEqual({ text: 'Expires in 90 days', tone: 'ok' })
    expect(expiryText(key('2027-01-22T11:59:00Z'), now)).toEqual({ text: 'Expires in 90 days', tone: 'ok' })
  })

  it('warns two weeks out, so the key is replaced before it stops working', () => {
    expect(expiryText(key('2026-11-07T12:00:00Z'), now)).toEqual({ text: 'Expires in 14 days', tone: 'soon' })
    expect(expiryText(key('2026-10-25T12:00:00Z'), now)).toEqual({ text: 'Expires in 1 day', tone: 'soon' })
    expect(expiryText(key('2026-10-25T13:00:00Z'), now)).toEqual({ text: 'Expires in 2 days', tone: 'soon' })
    expect(expiryText(key('2026-10-24T20:00:00Z'), now)).toEqual({ text: 'Expires today', tone: 'soon' })
  })

  it('says expired once the time has passed, or when the server says so', () => {
    expect(expiryText(key('2026-10-24T11:59:59Z'), now).tone).toBe('expired')
    expect(expiryText(key('2027-01-22T12:00:00Z', true), now)).toEqual({ text: 'Expired', tone: 'expired' })
  })
})
