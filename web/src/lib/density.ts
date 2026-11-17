import { useSyncExternalStore } from 'react'

export type Density = 'comfortable' | 'compact'

// One key per user, so two people taking turns at one browser keep their own. Kept in the browser,
// as the theme is: it doesn't follow a user to another one.
const PREFIX = 'dr-density:'

let current: Density = 'comfortable'
// Whose choice it is: the user Layout signed in with, none on the sign-in page.
let owner: string | null = null
const listeners = new Set<() => void>()

// Storage can throw on every access (a private window, blocked site data): without it the
// density is comfortable, and a change lasts until reload.
function stored(userId: string): Density {
  try {
    return localStorage.getItem(PREFIX + userId) === 'compact' ? 'compact' : 'comfortable'
  } catch {
    return 'comfortable'
  }
}

// On the root, so every table's rows follow it (index.css, [data-density='compact']).
function show(density: Density) {
  current = density
  if (density === 'compact') document.documentElement.setAttribute('data-density', 'compact')
  else document.documentElement.removeAttribute('data-density')
  listeners.forEach((listener) => listener())
}

// The signed-in user's own density, or comfortable once nobody is: Layout calls it as the user
// changes.
export function loadDensity(userId: string | null): void {
  owner = userId
  show(userId ? stored(userId) : 'comfortable')
}

function subscribe(listener: () => void) {
  listeners.add(listener)
  return () => {
    listeners.delete(listener)
  }
}

export function useDensity() {
  const density = useSyncExternalStore(subscribe, () => current)
  const choose = (next: Density) => {
    if (owner) {
      try {
        localStorage.setItem(PREFIX + owner, next)
      } catch {
        // Not remembered; the tables still show it.
      }
    }
    show(next)
  }
  return { density, choose }
}
