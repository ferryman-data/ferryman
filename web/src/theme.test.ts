import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { act, renderHook } from '@testing-library/react'
import {
  applyTheme,
  followAccount,
  getTheme,
  printInLight,
  showTheme,
  themeChoice,
  useThemeChoice,
} from './theme'

beforeEach(() => {
  localStorage.clear()
  document.documentElement.removeAttribute('data-theme')
  document.documentElement.removeAttribute('data-theme-choice')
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
  })

  it("is the system's, as it is now, for someone who chose System", () => {
    systemAsks('dark')
    applyTheme('system')
    expect(getTheme()).toBe('dark')
    systemAsks('light')
    expect(getTheme()).toBe('light')
  })

  it("lets a choice of System win over the old key's light", () => {
    systemAsks('dark')
    localStorage.setItem('dr-theme', 'light')
    applyTheme('system')
    expect(getTheme()).toBe('dark')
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

describe('applyTheme with System', () => {
  afterEach(() => vi.unstubAllGlobals())

  it("shows the system's theme and keeps the choice, not the theme", () => {
    systemAsks('light')
    applyTheme('system')
    expect(document.documentElement.getAttribute('data-theme')).toBe('light')
    expect(localStorage.getItem('dr-theme-choice')).toBe('system')
  })
})

describe('useThemeChoice', () => {
  it('is System for someone who has chosen nothing, and follows each choice', () => {
    const { result } = renderHook(() => useThemeChoice())
    expect(result.current).toBe('system')

    act(() => applyTheme('light'))
    expect(result.current).toBe('light')
    expect(document.documentElement.getAttribute('data-theme')).toBe('light')

    act(() => applyTheme('dark'))
    expect(result.current).toBe('dark')
    expect(localStorage.getItem('dr-theme-choice')).toBe('dark')
  })

  it('starts from the persisted choice', () => {
    localStorage.setItem('dr-theme-choice', 'light')
    expect(renderHook(() => useThemeChoice()).result.current).toBe('light')
  })

  it('falls back to dark, and still applies and holds a choice, when storage throws', () => {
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
      // Review of #360: Layout remounts after a sign-in, and read the first theme again while
      // the page showed the chosen one, so the menu marked a choice that was not on screen.
      expect(renderHook(() => useThemeChoice()).result.current).toBe('light')
      expect(getTheme()).toBe('light')
    } finally {
      vi.restoreAllMocks()
    }
  })
})

describe('followAccount', () => {
  afterEach(() => vi.unstubAllGlobals())

  it("takes the account's choice over this browser's", () => {
    // #524: light chosen on one browser opened dark on every other.
    applyTheme('dark')
    expect(followAccount('LIGHT')).toBeNull()
    expect(document.documentElement.getAttribute('data-theme')).toBe('light')
    expect(localStorage.getItem('dr-theme-choice')).toBe('light')
  })

  it('follows the system for an account that chose System, whatever this browser held', () => {
    systemAsks('light')
    localStorage.setItem('dr-theme', 'light')
    applyTheme('dark')
    expect(followAccount('SYSTEM')).toBeNull()
    expect(themeChoice()).toBe('system')
    expect(document.documentElement.getAttribute('data-theme')).toBe('light')
  })

  it("offers this browser's choice to an account that has none, and changes nothing here", () => {
    applyTheme('light')
    expect(followAccount(null)).toBe('LIGHT')
    expect(themeChoice()).toBe('light')
  })

  it("offers the old key's light too", () => {
    localStorage.setItem('dr-theme', 'light')
    expect(followAccount(null)).toBe('LIGHT')
  })

  it('offers nothing when neither holds a choice, and stores nothing', () => {
    expect(followAccount(null)).toBeNull()
    expect(localStorage.getItem('dr-theme-choice')).toBeNull()
  })

  it('leaves the page alone when the account agrees with this browser', () => {
    // The system's setting changed since the choice was shown: an agreeing answer from /me
    // must not repaint the page.
    systemAsks('dark')
    applyTheme('system')
    systemAsks('light')
    expect(followAccount('SYSTEM')).toBeNull()
    expect(document.documentElement.getAttribute('data-theme')).toBe('dark')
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
