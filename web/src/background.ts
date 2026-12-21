import { useSyncExternalStore } from 'react'

const KEY = 'dr-background'
// What is drawn behind the pages (index.css, `data-background`).
export type Background = 'current' | 'beams' | 'still' | 'bubbles'
// The choice as the account keeps it (enums.Background); null for an account that has made none.
export type AccountBackground = 'CURRENT' | 'BEAMS' | 'STILL' | 'BUBBLES'
// What an account that has chosen none is shown.
export const DEFAULT_BACKGROUND: Background = 'current'

export const BACKGROUND_CHOICES: { value: Background; label: string }[] = [
  { value: 'current', label: 'Current' },
  { value: 'beams', label: 'Beams' },
  { value: 'still', label: 'Still' },
  { value: 'bubbles', label: 'Bubbles' },
]

const isBackground = (value: string | null): value is Background =>
  BACKGROUND_CHOICES.some((b) => b.value === value)

// The background this page shows, null for none: signed out, where the page is the stylesheet's
// own (the Still wash), whatever any account chose.
let current: Background | null = null
const listeners = new Set<() => void>()

function show(background: Background | null): void {
  current = background
  if (background === null) document.documentElement.removeAttribute('data-background')
  else document.documentElement.setAttribute('data-background', background)
  listeners.forEach((listener) => listener())
}

// At the load (main.tsx): shows this browser's copy of the signed-in account's background, so
// a reload paints it before /me answers. The copy is there only between a sign-in and the end
// of its session (forgetBackground), so someone signed out is not shown it. Storage can throw
// on every access (theme.ts): then the background arrives with the account.
export function loadBackground(): void {
  try {
    const kept = localStorage.getItem(KEY)
    if (isBackground(kept)) show(kept)
  } catch {
    // No storage, no kept background.
  }
}

// A background, chosen here or read from the account: shown, and kept in this browser for the
// next load.
export function applyBackground(background: Background): void {
  try {
    localStorage.setItem(KEY, background)
  } catch {
    // Not remembered; the page still shows it.
  }
  show(background)
}

export const toAccountBackground = (background: Background): AccountBackground =>
  background.toUpperCase() as AccountBackground

// Called with the account's background whenever the account is read: the account's choice, or
// the default for an account that has made none.
export function followAccountBackground(background: AccountBackground | null): void {
  const mine = background?.toLowerCase() ?? null
  const next = isBackground(mine) ? mine : DEFAULT_BACKGROUND
  if (next !== current) applyBackground(next)
}

// Signed out: the page goes back to the stylesheet's own background, and this browser forgets
// the account's, so the sign-in page is the same for everyone.
export function forgetBackground(): void {
  try {
    localStorage.removeItem(KEY)
  } catch {
    // Nothing was kept.
  }
  if (current !== null) show(null)
}

function subscribe(listener: () => void) {
  listeners.add(listener)
  return () => {
    listeners.delete(listener)
  }
}

// The background the account menu marks: the default for someone who has chosen none.
export function useBackground(): Background {
  return useSyncExternalStore(subscribe, () => current ?? DEFAULT_BACKGROUND)
}
