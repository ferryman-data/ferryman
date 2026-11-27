import { useSyncExternalStore } from 'react'

// `dr-theme` is the key the app wrote at every load, switch used or not, until the theme
// followed the system: its `dark` says nothing about a choice. Its `light` was only ever the
// switch's, so it is still read.
const KEY = 'dr-theme-choice'
const LEGACY_KEY = 'dr-theme'
// What the page shows.
export type Theme = 'dark' | 'light'
// What someone chose in the account menu: a theme, or whatever their system asks for.
export type ThemeChoice = 'system' | Theme
// The choice as the account keeps it (enums.Theme); null for an account that has made none.
export type AccountTheme = 'SYSTEM' | 'LIGHT' | 'DARK'

export const THEME_CHOICES: { value: ThemeChoice; label: string }[] = [
  { value: 'system', label: 'System' },
  { value: 'light', label: 'Light' },
  { value: 'dark', label: 'Dark' },
]

// What the system asks for. Dark where it can't be asked (no matchMedia).
function systemTheme(): Theme {
  try {
    return window.matchMedia('(prefers-color-scheme: light)').matches ? 'light' : 'dark'
  } catch {
    return 'dark'
  }
}

const isTheme = (value: string | null): value is Theme => value === 'light' || value === 'dark'
const isChoice = (value: string | null | undefined): value is ThemeChoice =>
  value === 'system' || isTheme(value ?? null)

// The choice this browser holds, if any: the account's, as it was when someone last signed in
// here or chose here. It is a copy, so the first paint and the sign-in page need no request.
// Storage can throw on every access: a private window, a browser set to block site data, a
// sandboxed frame. main.tsx reads the theme before it renders anything, so an unguarded read
// left the page blank. The page's own root then holds the choice until a reload.
export function themeChoice(): ThemeChoice | null {
  try {
    const chosen = localStorage.getItem(KEY)
    if (isChoice(chosen)) return chosen
    if (localStorage.getItem(LEGACY_KEY) === 'light') return 'light'
  } catch {
    // No storage, no kept choice.
  }
  const held = document.documentElement.dataset.themeChoice
  return isChoice(held) ? held : null
}

// The theme a choice shows: its own, or the system's.
// With no choice at all it is the theme the page already shows, and at the load, when it shows
// none yet, the system's: the page's own comes first so that a system setting changed since the
// load doesn't change the page under someone who chose nothing.
export function getTheme(): Theme {
  const chosen = themeChoice()
  if (isTheme(chosen)) return chosen
  if (chosen === 'system') return systemTheme()
  const shown = document.documentElement.getAttribute('data-theme')
  return isTheme(shown) ? shown : systemTheme()
}

// Shows a theme without storing it: the page's first theme is the system's until a choice is
// made, and storing it at load would have kept it after the system's setting changed.
export function showTheme(theme: Theme): void {
  document.documentElement.setAttribute('data-theme', theme)
}

const listeners = new Set<() => void>()

// A choice, made here or read from the account: shown, and kept in this browser for the next
// visit.
export function applyTheme(choice: ThemeChoice): void {
  document.documentElement.dataset.themeChoice = choice
  try {
    localStorage.setItem(KEY, choice)
  } catch {
    // Not remembered; the page still shows it.
  }
  showTheme(choice === 'system' ? systemTheme() : choice)
  listeners.forEach((listener) => listener())
}

export const toAccountTheme = (choice: ThemeChoice): AccountTheme => choice.toUpperCase() as AccountTheme

// Called with the account's theme whenever the account is read (/me, a sign-in, a choice of
// organization). The account's choice wins over this browser's copy. An account that has made
// none takes the choice this browser holds, which is returned for the caller to send up: the
// choice made here before choices were kept with the account.
export function followAccount(theme: AccountTheme | null): AccountTheme | null {
  if (theme === null) {
    const mine = themeChoice()
    return mine === null ? null : toAccountTheme(mine)
  }
  const choice = theme.toLowerCase()
  if (isChoice(choice) && choice !== themeChoice()) applyTheme(choice)
  return null
}

// Paper is light: a browser prints no backgrounds by default, so the dark theme's light text
// came out on white. The page takes the light theme for the print and its own back after;
// nothing is stored, and the account menu never sees it.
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

function subscribe(listener: () => void) {
  listeners.add(listener)
  return () => {
    listeners.delete(listener)
  }
}

// The choice the account menu marks: System for someone who has made none, which is what they
// are shown.
export function useThemeChoice(): ThemeChoice {
  return useSyncExternalStore(subscribe, () => themeChoice() ?? 'system')
}
