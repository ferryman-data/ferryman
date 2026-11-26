import { useState } from 'react'

const KEY = 'dr-theme'
export type Theme = 'dark' | 'light'

// What the system asks for, for someone who has chosen nothing here: the app opened dark for
// everyone, whatever their system said. Dark where it can't be asked (no matchMedia).
function systemTheme(): Theme {
  try {
    return window.matchMedia('(prefers-color-scheme: light)').matches ? 'light' : 'dark'
  } catch {
    return 'dark'
  }
}

const isTheme = (value: string | null): value is Theme => value === 'light' || value === 'dark'

// The theme chosen with the switch, and until one is, the system's.
// Storage can throw on every access: a private window, a browser set to block site data, a
// sandboxed frame. main.tsx reads the theme before it renders anything, so an unguarded read
// left the page blank. Without storage the theme is the one the page already shows, the
// system's at first, and a change lasts until reload: read as the first one again when Layout
// remounts after a sign-in, the switch offered the theme already on screen.
export function getTheme(): Theme {
  try {
    const stored = localStorage.getItem(KEY)
    if (isTheme(stored)) return stored
  } catch {
    const shown = document.documentElement.getAttribute('data-theme')
    if (isTheme(shown)) return shown
  }
  return systemTheme()
}

// Shows a theme without storing it: the page's first theme is the system's until the switch
// is used, and storing it at load would have kept it after the system's setting changed.
export function showTheme(theme: Theme): void {
  document.documentElement.setAttribute('data-theme', theme)
}

// The switch's choice: shown, and kept for the next visit.
export function applyTheme(theme: Theme): void {
  showTheme(theme)
  try {
    localStorage.setItem(KEY, theme)
  } catch {
    // Not remembered; the page still shows it.
  }
}

// Paper is light: a browser prints no backgrounds by default, so the dark theme's light text
// came out on white. The page takes the light theme for the print and its own back after;
// nothing is stored, and the switch in the sidebar never sees it.
export function printInLight(): void {
  let before: string | null = null
  window.addEventListener('beforeprint', () => {
    before = document.documentElement.getAttribute('data-theme')
    document.documentElement.setAttribute('data-theme', 'light')
  })
  window.addEventListener('afterprint', () => {
    if (before !== null) document.documentElement.setAttribute('data-theme', before)
    before = null
  })
}

export function useTheme() {
  const [theme, setThemeState] = useState<Theme>(getTheme())
  const toggle = () => {
    const next: Theme = theme === 'dark' ? 'light' : 'dark'
    applyTheme(next)
    setThemeState(next)
  }
  return { theme, toggle }
}
