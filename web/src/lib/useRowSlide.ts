import { useLayoutEffect, useRef } from 'react'

const REDUCED = '(prefers-reduced-motion: reduce)'

// The one duration token a reorder takes: read from the stylesheet, so index.css stays its home.
function enterMs(): number {
  const value = getComputedStyle(document.documentElement).getPropertyValue('--dur-enter').trim()
  const ms = parseFloat(value)
  return Number.isFinite(ms) ? (value.endsWith('s') && !value.endsWith('ms') ? ms * 1000 : ms) : 180
}

function ease(): string {
  return getComputedStyle(document.documentElement).getPropertyValue('--ease').trim() || 'ease-out'
}

// How far a row's running slide draws it from its place: the translation in its computed transform.
function shift(row: HTMLElement): number {
  const m = /^matrix\(([^)]+)\)$/.exec(getComputedStyle(row).transform)
  return m ? Number(m[1].split(',')[5]) || 0 : 0
}

function tops(body: HTMLElement): Map<string, number> {
  const out = new Map<string, number>()
  body.querySelectorAll<HTMLElement>(':scope > tr[data-row]').forEach((row) => {
    out.set(row.dataset.row!, row.offsetTop)
  })
  return out
}

// A whole list's rows move to their new places when its order changes (a sort, a filter, a poll
// that reorders it) instead of jumping there; a row that wasn't shown before fades in, and one
// that leaves goes at once. Attach the ref to the `tbody`, give each `tr` `data-row` with the key
// passed here, and pass the keys in the order shown. Positions are offsets inside the table, so
// a scroll between two orders doesn't count as a move; a resize measures them again.
export function useRowSlide(keys: readonly string[]) {
  const body = useRef<HTMLTableSectionElement>(null)
  const before = useRef<Map<string, number> | null>(null)
  const order = keys.join('\n')

  useLayoutEffect(() => {
    const el = body.current
    if (!el) return
    const now = tops(el)
    const was = before.current
    before.current = now
    // The first rows to arrive (after the skeleton, or after an empty list) aren't a reorder; and
    // with reduced motion nothing moves. The stylesheet's reduce block can't stop these: they are
    // script animations, not CSS ones.
    if (!was || was.size === 0) return
    if (typeof window.matchMedia === 'function' && window.matchMedia(REDUCED).matches) return
    const options = { duration: enterMs(), easing: ease() }
    el.querySelectorAll<HTMLElement>(':scope > tr[data-row]').forEach((row) => {
      if (typeof row.animate !== 'function') return
      // A row still sliding is drawn off its old place by its transform: start from there, and
      // stop the old slide, or a sort chosen mid-slide jumps each row to its last destination.
      const drawn = shift(row)
      row.getAnimations?.().forEach((a) => a.cancel())
      const laid = was.get(row.dataset.row!)
      const from = laid === undefined ? undefined : laid + drawn
      if (from === undefined) {
        row.animate([{ opacity: 0 }, { opacity: 1 }], options)
        return
      }
      const dy = from - now.get(row.dataset.row!)!
      if (Math.abs(dy) >= 1)
        row.animate([{ transform: `translateY(${dy}px)` }, { transform: 'none' }], options)
    })
  }, [order])

  // A narrower window rewraps rows, so the offsets taken before it would read as a move.
  useLayoutEffect(() => {
    const el = body.current
    if (!el || typeof ResizeObserver !== 'function') return
    const observer = new ResizeObserver(() => {
      if (before.current) before.current = tops(el)
    })
    observer.observe(el)
    return () => observer.disconnect()
  }, [])

  return body
}
