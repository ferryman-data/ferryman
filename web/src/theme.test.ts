import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { act, renderHook } from '@testing-library/react'
import { applyTheme, getTheme, printInLight, showTheme, useTheme } from './theme'

beforeEach(() => {
  localStorage.clear()
  document.documentElement.removeAttribute('data-theme')
})
afterEach(() => localStorage.clear())

// The system's setting, as the browser answers `(prefers-color-scheme: light)`; jsdom has no
// matchMedia at all.
function systemAsks(theme: 'light' | 'dark') {
  vi.stubGlobal('matchMedia', (query: string) => ({
    matches: query === '(prefers-color-scheme: light)' && theme === 'light',
  }))
}

describe('getTheme', () => {
  afterEach(() => vi.unstubAllGlobals())

  it('is dark when nothing is stored and the system can not be asked', () => {
    expect(getTheme()).toBe('dark')
  })

  it("is the system's theme when nothing is stored", () => {
    // The app opened dark for everyone, whatever their system asked for.
    systemAsks('light')
    expect(getTheme()).toBe('light')
    systemAsks('dark')
    expect(getTheme()).toBe('dark')
  })

  it("keeps the switch's choice over the system's", () => {
    systemAsks('light')
    localStorage.setItem('dr-theme-choice', 'dark')
    expect(getTheme()).toBe('dark')
  })

  it("is the system's for an unrecognized stored value", () => {
    systemAsks('light')
    localStorage.setItem('dr-theme-choice', 'chartreuse')
    expect(getTheme()).toBe('light')
  })

  it('returns light only for the exact stored value', () => {
    localStorage.setItem('dr-theme-choice', 'light')
    expect(getTheme()).toBe('light')
  })

  it("does not take the old key's dark for a choice", () => {
    // Review of #523: every load wrote `dr-theme`, so everyone who had opened the app held
    // `dark` there and would never have followed their system.
    systemAsks('light')
    localStorage.setItem('dr-theme', 'dark')
    expect(getTheme()).toBe('light')
  })

  it("keeps the old key's light, which only the switch wrote", () => {
    systemAsks('dark')
    localStorage.setItem('dr-theme', 'light')
    expect(getTheme()).toBe('light')
  })

  it("lets a new choice win over the old key's light", () => {
    localStorage.setItem('dr-theme', 'light')
    applyTheme('dark')
    expect(getTheme()).toBe('dark')
  })

  it("is the theme on screen, not the system's, when nothing is chosen", () => {
    // Review of #523: the system's setting changed while the sign-in page was open, Layout
    // mounted and read the new one, and the switch offered the theme already on screen.
    systemAsks('dark')
    showTheme(getTheme())
    systemAsks('light')
    expect(getTheme()).toBe('dark')
    expect(renderHook(() => useTheme()).result.current.theme).toBe('dark')
  })

  it('falls back to dark for an unrecognized stored value', () => {
    localStorage.setItem('dr-theme-choice', 'chartreuse')
    expect(getTheme()).toBe('dark')
  })
})

describe('showTheme', () => {
  it('stamps the root element and stores nothing', () => {
    // Stored at load, the system's theme would have stayed after the system's setting changed.
    showTheme('light')
    expect(document.documentElement.getAttribute('data-theme')).toBe('light')
    expect(localStorage.getItem('dr-theme-choice')).toBeNull()
    expect(localStorage.getItem('dr-theme')).toBeNull()
  })
})

describe('applyTheme', () => {
  it('stamps the root element and persists the choice', () => {
    applyTheme('light')
    expect(document.documentElement.getAttribute('data-theme')).toBe('light')
    expect(localStorage.getItem('dr-theme-choice')).toBe('light')
  })
})

describe('useTheme', () => {
  it('toggles dark to light and back, persisting each time', () => {
    const { result } = renderHook(() => useTheme())
    expect(result.current.theme).toBe('dark')

    act(() => result.current.toggle())
    expect(result.current.theme).toBe('light')
    expect(document.documentElement.getAttribute('data-theme')).toBe('light')

    act(() => result.current.toggle())
    expect(result.current.theme).toBe('dark')
    expect(localStorage.getItem('dr-theme-choice')).toBe('dark')
  })

  it('starts from the persisted theme', () => {
    localStorage.setItem('dr-theme-choice', 'light')
    const { result } = renderHook(() => useTheme())
    expect(result.current.theme).toBe('light')
  })

  it('falls back to dark, and still applies a theme, when storage throws', () => {
    // #278: with site data blocked every storage access throws, and main.tsx reads the theme
    // before it renders: the page stayed blank.
    const blocked = () => {
      throw new DOMException('The operation is insecure.', 'SecurityError')
    }
    vi.spyOn(Storage.prototype, 'getItem').mockImplementation(blocked)
    vi.spyOn(Storage.prototype, 'setItem').mockImplementation(blocked)
    try {
      expect(getTheme()).toBe('dark')
      expect(() => applyTheme('light')).not.toThrow()
      expect(document.documentElement.getAttribute('data-theme')).toBe('light')
      // Review of #360: Layout remounts after a sign-in, and read dark again while the page
      // was light, so the switch offered light and its first click changed nothing.
      expect(renderHook(() => useTheme()).result.current.theme).toBe('light')
    } finally {
      vi.restoreAllMocks()
    }
  })
})

describe('printInLight', () => {
  it('shows the light theme for a print and the page s own after, storing nothing', () => {
    // #319: the dark theme printed its light text on white paper.
    applyTheme('dark')
    printInLight()

    window.dispatchEvent(new Event('beforeprint'))
    expect(document.documentElement.getAttribute('data-theme')).toBe('light')
    expect(localStorage.getItem('dr-theme-choice')).toBe('dark')

    window.dispatchEvent(new Event('afterprint'))
    expect(document.documentElement.getAttribute('data-theme')).toBe('dark')
    expect(getTheme()).toBe('dark')
  })
})
