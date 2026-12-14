import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { act, renderHook } from '@testing-library/react'
import {
  applyTheme,
  followAccount,
  loadTheme,
  printInLight,
  showTheme,
  themeChoice,
  useThemeChoice,
} from './theme'

// A page as it loads: nothing stored unless the test stores it and loads again.
beforeEach(() => {
  localStorage.clear()
  document.documentElement.removeAttribute('data-theme')
  loadTheme()
})
afterEach(() => {
  localStorage.clear()
  vi.unstubAllGlobals()
})

// The system's setting, as the browser answers `(prefers-color-scheme: light)`; the tests have
// no matchMedia at all (`test/setup.ts`).
function systemAsks(theme: 'light' | 'dark') {
  vi.stubGlobal('matchMedia', (query: string) => ({
    matches: query === '(prefers-color-scheme: light)' && theme === 'light',
  }))
}

describe('loadTheme', () => {
  it('is dark when nothing is stored and the system can not be asked', () => {
    expect(loadTheme()).toBe('dark')
    expect(themeChoice()).toBeNull()
  })

  it("is the system's theme when nothing is stored", () => {
    // The app opened dark for everyone, whatever their system asked for.
    systemAsks('light')
    expect(loadTheme()).toBe('light')
    systemAsks('dark')
    expect(loadTheme()).toBe('dark')
  })

  it("keeps the stored choice over the system's", () => {
    systemAsks('light')
    localStorage.setItem('dr-theme-choice', 'dark')
    expect(loadTheme()).toBe('dark')
    expect(themeChoice()).toBe('dark')
  })

  it("is the system's for an unrecognized stored value", () => {
    systemAsks('light')
    localStorage.setItem('dr-theme-choice', 'chartreuse')
    expect(loadTheme()).toBe('light')
    expect(themeChoice()).toBeNull()
  })

  it('falls back to dark for an unrecognized stored value', () => {
    localStorage.setItem('dr-theme-choice', 'chartreuse')
    expect(loadTheme()).toBe('dark')
  })

  it('returns light only for the exact stored value', () => {
    localStorage.setItem('dr-theme-choice', 'light')
    expect(loadTheme()).toBe('light')
  })

  it("does not take the old key's dark for a choice", () => {
    // Review of #523: every load wrote `dr-theme`, so everyone who had opened the app held
    // `dark` there and would never have followed their system.
    systemAsks('light')
    localStorage.setItem('dr-theme', 'dark')
    expect(loadTheme()).toBe('light')
    expect(themeChoice()).toBeNull()
  })

  it("keeps the old key's light, which only the switch wrote", () => {
    systemAsks('dark')
    localStorage.setItem('dr-theme', 'light')
    expect(loadTheme()).toBe('light')
    expect(themeChoice()).toBe('light')
  })

  it("lets a new choice win over the old key's light", () => {
    localStorage.setItem('dr-theme', 'light')
    applyTheme('dark')
    expect(loadTheme()).toBe('dark')
  })

  it("is the system's, as it is at the load, for someone who chose System", () => {
    systemAsks('dark')
    applyTheme('system')
    systemAsks('light')
    expect(loadTheme()).toBe('light')
    expect(themeChoice()).toBe('system')
  })

  it("lets a choice of System win over the old key's light", () => {
    systemAsks('dark')
    localStorage.setItem('dr-theme', 'light')
    applyTheme('system')
    expect(loadTheme()).toBe('dark')
  })

  it('is dark, with no choice, when storage throws', () => {
    // #278: with site data blocked every storage access throws, and main.tsx reads the theme
    // before it renders: the page stayed blank.
    vi.spyOn(Storage.prototype, 'getItem').mockImplementation(() => {
      throw new DOMException('The operation is insecure.', 'SecurityError')
    })
    try {
      expect(loadTheme()).toBe('dark')
      expect(themeChoice()).toBeNull()
    } finally {
      vi.restoreAllMocks()
    }
  })
})

describe('showTheme', () => {
  it('stamps the root element and stores nothing', () => {
    // Stored at load, the system's theme would have stayed after the system's setting changed.
    showTheme('light')
    expect(document.documentElement.getAttribute('data-theme')).toBe('light')
    expect(localStorage.getItem('dr-theme-choice')).toBeNull()
    expect(localStorage.getItem('dr-theme')).toBeNull()
    expect(themeChoice()).toBeNull()
  })
})

describe('applyTheme', () => {
  it('stamps the root element and persists the choice', () => {
    applyTheme('light')
    expect(document.documentElement.getAttribute('data-theme')).toBe('light')
    expect(localStorage.getItem('dr-theme-choice')).toBe('light')
  })

  it("shows the system's theme for System and keeps the choice, not the theme", () => {
    systemAsks('light')
    applyTheme('system')
    expect(document.documentElement.getAttribute('data-theme')).toBe('light')
    expect(localStorage.getItem('dr-theme-choice')).toBe('system')
  })

  it('still shows and holds a choice when storage throws', () => {
    const blocked = () => {
      throw new DOMException('The operation is insecure.', 'SecurityError')
    }
    vi.spyOn(Storage.prototype, 'getItem').mockImplementation(blocked)
    vi.spyOn(Storage.prototype, 'setItem').mockImplementation(blocked)
    try {
      expect(() => applyTheme('light')).not.toThrow()
      expect(document.documentElement.getAttribute('data-theme')).toBe('light')
      // Review of #360: Layout remounts after a sign-in, and read the first theme again while
      // the page showed the chosen one, so the menu marked a choice that was not on screen.
      expect(renderHook(() => useThemeChoice()).result.current).toBe('light')
    } finally {
      vi.restoreAllMocks()
    }
  })

  it('holds a choice that storage took no write of, though it can be read', () => {
    // Review of #538: storage that reads but refuses writes answered with the old choice, so
    // the menu marked a theme that was no longer on screen.
    localStorage.setItem('dr-theme-choice', 'dark')
    loadTheme()
    vi.spyOn(Storage.prototype, 'setItem').mockImplementation(() => {
      throw new DOMException('Quota exceeded', 'QuotaExceededError')
    })
    try {
      applyTheme('light')
      expect(themeChoice()).toBe('light')
      expect(renderHook(() => useThemeChoice()).result.current).toBe('light')
    } finally {
      vi.restoreAllMocks()
    }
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

  it('starts from the choice the page loaded with', () => {
    localStorage.setItem('dr-theme-choice', 'light')
    loadTheme()
    expect(renderHook(() => useThemeChoice()).result.current).toBe('light')
  })

  it("is this page's choice, not one another tab stored since", () => {
    // Review of #538: storage is every tab's. Read again, it marked the other tab's choice in
    // this page's menu while this page still showed its own.
    applyTheme('dark')
    localStorage.setItem('dr-theme-choice', 'light')
    expect(renderHook(() => useThemeChoice()).result.current).toBe('dark')
  })
})

describe('followAccount', () => {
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
    loadTheme()
    expect(followAccount(null)).toBe('LIGHT')
  })

  it('offers nothing when neither holds a choice, and stores nothing', () => {
    expect(followAccount(null)).toBeNull()
    expect(localStorage.getItem('dr-theme-choice')).toBeNull()
  })

  it('leaves the page alone when the account agrees with it', () => {
    // The system's setting changed since the choice was shown: an agreeing answer from /me
    // must not repaint the page.
    systemAsks('dark')
    applyTheme('system')
    systemAsks('light')
    expect(followAccount('SYSTEM')).toBeNull()
    expect(document.documentElement.getAttribute('data-theme')).toBe('dark')
  })

  it("shows the account's choice though another tab already stored it", () => {
    // Review of #538: compared with storage, which the tab that made the choice had already
    // written, this page was never repainted and its menu marked a theme it did not show.
    applyTheme('dark')
    localStorage.setItem('dr-theme-choice', 'light')
    expect(followAccount('LIGHT')).toBeNull()
    expect(document.documentElement.getAttribute('data-theme')).toBe('light')
    expect(themeChoice()).toBe('light')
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
    expect(themeChoice()).toBe('dark')
  })
})
