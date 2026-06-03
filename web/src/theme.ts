import { useState } from 'react'

const KEY = 'dr-theme'
export type Theme = 'dark' | 'light'

export function getTheme(): Theme {
  return localStorage.getItem(KEY) === 'light' ? 'light' : 'dark'
}

export function applyTheme(theme: Theme): void {
  document.documentElement.setAttribute('data-theme', theme)
  localStorage.setItem(KEY, theme)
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
