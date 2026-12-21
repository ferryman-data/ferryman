import { afterEach, beforeEach, describe, expect, it } from 'vitest'
import { act, renderHook } from '@testing-library/react'
import {
  applyBackground,
  followAccountBackground,
  forgetBackground,
  loadBackground,
  useBackground,
} from './background'

const root = document.documentElement
// A page as it loads, signed out: nothing stored, nothing shown.
const clean = () => {
  forgetBackground()
  localStorage.clear()
}
beforeEach(clean)
afterEach(clean)

describe('loadBackground', () => {
  it('shows none when this browser holds none', () => {
    // Signed out, the page is the stylesheet's own: the sign-in page is the same for everyone.
    loadBackground()
    expect(root.hasAttribute('data-background')).toBe(false)
  })

  it("shows this browser's copy before the account answers", () => {
    localStorage.setItem('dr-background', 'beams')
    loadBackground()
    expect(root.getAttribute('data-background')).toBe('beams')
  })

  it('takes no background it does not know', () => {
    localStorage.setItem('dr-background', 'mist')
    loadBackground()
    expect(root.hasAttribute('data-background')).toBe(false)
  })
})

describe('followAccountBackground', () => {
  it("shows the account's choice and keeps a copy", () => {
    followAccountBackground('BUBBLES')
    expect(root.getAttribute('data-background')).toBe('bubbles')
    expect(localStorage.getItem('dr-background')).toBe('bubbles')
  })

  it('shows the default for an account that has chosen none', () => {
    followAccountBackground(null)
    expect(root.getAttribute('data-background')).toBe('current')
  })

  it("replaces this browser's copy, which may be another account's", () => {
    applyBackground('beams')
    followAccountBackground('STILL')
    expect(root.getAttribute('data-background')).toBe('still')
  })
})

describe('forgetBackground', () => {
  it('gives the page back to the stylesheet and forgets the copy', () => {
    applyBackground('beams')
    forgetBackground()
    expect(root.hasAttribute('data-background')).toBe(false)
    expect(localStorage.getItem('dr-background')).toBeNull()
  })
})

describe('useBackground', () => {
  it('marks the default until one is shown, then the one shown', () => {
    const { result } = renderHook(() => useBackground())
    expect(result.current).toBe('current')
    act(() => applyBackground('bubbles'))
    expect(result.current).toBe('bubbles')
  })
})
