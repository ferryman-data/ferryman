import { useSyncExternalStore } from 'react'

// Whether the signed-in user has folded the sidebar into its rail of icons (Layout's edge handle).
// One key per user, kept in the browser as the density is (lib/density.ts): it doesn't follow a
// user to another one, and without storage (a private window, blocked site data) the sidebar is
// open and a change lasts until reload.
const PREFIX = 'dr-sidebar:'

let current = false
// Whose choice it is: the user Layout signed in with, none on the sign-in page.
let owner: string | null = null
const listeners = new Set<() => void>()

function stored(userId: string): boolean {
  try {
    return localStorage.getItem(PREFIX + userId) === 'collapsed'
  } catch {
    return false
  }
}

function show(collapsed: boolean) {
  current = collapsed
  listeners.forEach((listener) => listener())
}

// The signed-in user's own choice, or open once nobody is: Layout calls it as the user changes.
export function loadSidebar(userId: string | null): void {
  owner = userId
  show(userId ? stored(userId) : false)
}

function subscribe(listener: () => void) {
  listeners.add(listener)
  return () => {
    listeners.delete(listener)
  }
}

export function useSidebarCollapsed() {
  const collapsed = useSyncExternalStore(subscribe, () => current)
  const choose = (next: boolean) => {
    if (owner) {
      try {
        if (next) localStorage.setItem(PREFIX + owner, 'collapsed')
        else localStorage.removeItem(PREFIX + owner)
      } catch {
        // Not remembered; the sidebar still follows it.
      }
    }
    show(next)
  }
  return { collapsed, choose }
}
