import { useEffect, useLayoutEffect, useRef, useState, type CSSProperties, type RefObject } from 'react'
import { useSettled } from '../lib/settled'

const MAX_LIST_HEIGHT = 260

interface Rect {
  left: number
  top: number
  width: number
  maxWidth: number
  maxHeight: number
  flipped: boolean
}

// Where an open list sits against the control that opened it (a Select's trigger, a
// FolderPicker's field), and when it is dismissed. The list is portaled to <body> so
// `.content`'s overflow:auto can't clip it, which means it must be positioned from the
// anchor's viewport rect. `rows` is how many rows it shows, to decide whether it fits below.
export function useAnchoredList(
  open: boolean,
  anchorRef: RefObject<HTMLElement | null>,
  listRef: RefObject<HTMLElement | null>,
  rows: number,
  dismiss: () => void,
  // The most it grows to before it scrolls: a list of options to scroll through by default; a
  // menu, whose every row should be in sight, asks for more.
  maxListHeight: number = MAX_LIST_HEIGHT,
  // The least width the list takes whatever its anchor's: what keeps it inside the window's right
  // edge is worked out from it, so a list of a fixed width (a calendar) names its own.
  leastWidth: number = 160,
): CSSProperties {
  const [rect, setRect] = useState<Rect | null>(null)
  // Where the anchor was when the list opened, to tell a scroll that moved it from a late one.
  const openedAt = useRef<{ top: number; left: number } | null>(null)
  // Placed again when an arrival ends: the anchor may have been measured inside a dialog still
  // settling into place.
  const settled = useSettled(open)

  useLayoutEffect(() => {
    if (!open) return
    const el = anchorRef.current
    if (!el) return
    const r = el.getBoundingClientRect()
    openedAt.current = { top: r.top, left: r.left }
    const below = window.innerHeight - r.bottom
    const flipped = below < Math.min(maxListHeight, rows * 34 + 8) && r.top > below
    // The list is at least as wide as the anchor but grows to fit its content (a
    // native popup sizes to content; matching the anchor truncates long labels).
    // Keep it on screen when that growth would overflow the right edge.
    const maxWidth = Math.min(window.innerWidth - 16, 460)
    const left = Math.max(8, Math.min(r.left, window.innerWidth - 8 - Math.max(r.width, leastWidth)))
    // No taller than the room on its side, less a margin: at its full height on a short window
    // (a phone in landscape, a window beside devtools) its first rows were above the window, or
    // its last below, where no scrolling reaches them.
    const room = (flipped ? r.top : window.innerHeight - r.bottom) - 4 - 8
    setRect({
      left,
      top: flipped ? r.top : r.bottom + 4,
      width: r.width,
      maxWidth,
      maxHeight: Math.max(34, Math.min(maxListHeight, room)),
      flipped,
    })
  }, [open, rows, anchorRef, settled, maxListHeight, leastWidth])

  // Close rather than follow: a list that drifts from its anchor is worse than one
  // that dismisses.
  useEffect(() => {
    if (!open) return
    const onDocPointer = (e: PointerEvent) => {
      const t = e.target as Node
      if (anchorRef.current?.contains(t) || listRef.current?.contains(t)) return
      dismiss()
    }
    // Capture phase sees scrolls from every element, including the list's own
    // overflow — so ignore those, or scrolling the options (or arrowing past the
    // visible ones, which calls scrollIntoView) would dismiss the list.
    // A scroll that left the anchor where it was is not one to close for: the scroll event
    // comes a frame late, so a click that first scrolled the anchor into view (a scroll still
    // settling, or a test's click) closed the list it had just opened.
    const onScroll = (e: Event) => {
      if (listRef.current?.contains(e.target as Node)) return
      const r = anchorRef.current?.getBoundingClientRect()
      const at = openedAt.current
      if (r && at && Math.abs(r.top - at.top) < 1 && Math.abs(r.left - at.left) < 1) return
      dismiss()
    }
    document.addEventListener('pointerdown', onDocPointer)
    window.addEventListener('scroll', onScroll, true)
    window.addEventListener('resize', dismiss)
    return () => {
      document.removeEventListener('pointerdown', onDocPointer)
      window.removeEventListener('scroll', onScroll, true)
      window.removeEventListener('resize', dismiss)
    }
  }, [open, anchorRef, listRef, dismiss])

  return {
    left: rect?.left,
    top: rect?.flipped ? undefined : rect?.top,
    bottom: rect?.flipped ? window.innerHeight - (rect?.top ?? 0) + 4 : undefined,
    minWidth: rect?.width,
    maxWidth: rect?.maxWidth,
    maxHeight: rect?.maxHeight,
  }
}
