import { useState } from 'react'

const KEY = 'dr-theme'
export type Theme = 'dark' | 'light'

// Storage can throw on every access: a private window, a browser set to block site data, a
// sandboxed frame. main.tsx reads the theme before it renders anything, so an unguarded read
// left the page blank. Without storage the theme is the one the page already shows, dark at
// first, and a change lasts until reload: read as dark again when Layout remounts after a
// sign-in, the switch offered the theme already on screen.
export function getTheme(): Theme {
  try {
    return localStorage.getItem(KEY) === 'light' ? 'light' : 'dark'
  } catch {
    return document.documentElement.getAttribute('data-theme') === 'light' ? 'light' : 'dark'
  }
}

export function applyTheme(theme: Theme): void {
  document.documentElement.setAttribute('data-theme', theme)
  try {
    localStorage.setItem(KEY, theme)
  } catch {
    // Not remembered; the page still shows it.
  }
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
