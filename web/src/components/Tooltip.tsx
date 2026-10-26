import { cloneElement, useEffect, useId, useLayoutEffect, useRef, useState, type ReactElement } from 'react'
import { createPortal } from 'react-dom'

// One bubble at a time: a tooltip opened by keyboard focus closes when the pointer opens another.
let closeShown: (() => void) | undefined

// The short visible label of an icon button (and the reason a button is disabled), on hover and
// on keyboard focus; `title` showed only on a slow mouse hover. The text is also the trigger's
// description, from a hidden copy, so a screen reader hears it whether or not the bubble shows.
// The bubble renders at <body>, positioned from the trigger, because a table's scroll frame
// would clip it.
export default function Tooltip({
  text,
  children,
}: {
  text: string
  children: ReactElement<{ 'aria-describedby'?: string }>
}) {
  const id = useId()
  const wrap = useRef<HTMLSpanElement>(null)
  const bubble = useRef<HTMLSpanElement>(null)
  const hideTimer = useRef<number | undefined>(undefined)
  const [open, setOpen] = useState(false)
  const [close] = useState(() => () => setOpen(false))

  const show = () => {
    window.clearTimeout(hideTimer.current)
    if (closeShown !== close) closeShown?.()
    closeShown = close
    setOpen(true)
  }
  // A short grace, so the pointer can move onto the bubble without it closing (WCAG 1.4.13).
  const hideSoon = () => {
    window.clearTimeout(hideTimer.current)
    hideTimer.current = window.setTimeout(() => setOpen(false), 100)
  }
  useEffect(
    () => () => {
      window.clearTimeout(hideTimer.current)
      if (closeShown === close) closeShown = undefined
    },
    [close],
  )

  useEffect(() => {
    if (!open) return
    const onKey = (e: KeyboardEvent) => {
      if (e.key === 'Escape') setOpen(false)
    }
    // Close rather than follow, as the Select list does.
    const onScroll = () => setOpen(false)
    document.addEventListener('keydown', onKey)
    window.addEventListener('scroll', onScroll, true)
    return () => {
      document.removeEventListener('keydown', onKey)
      window.removeEventListener('scroll', onScroll, true)
    }
  }, [open])

  // Above the trigger, centred; below it when there is no room above; kept on screen.
  useLayoutEffect(() => {
    if (!open || !wrap.current || !bubble.current) return
    const r = wrap.current.getBoundingClientRect()
    const b = bubble.current.getBoundingClientRect()
    const gap = 6
    const above = r.top - b.height - gap
    const top = above >= 8 ? above : r.bottom + gap
    const left = Math.min(Math.max(8, r.left + r.width / 2 - b.width / 2), window.innerWidth - 8 - b.width)
    bubble.current.style.top = `${top}px`
    bubble.current.style.left = `${left}px`
  }, [open])

  const focusVisible = (el: EventTarget) => {
    try {
      return (el as HTMLElement).matches(':focus-visible')
    } catch {
      return true
    }
  }

  return (
    <span
      className="has-tip"
      ref={wrap}
      onMouseEnter={show}
      onMouseLeave={hideSoon}
      onFocus={(e) => {
        // A click focuses the button too; only keyboard focus opens it.
        if (focusVisible(e.target)) show()
      }}
      onBlur={() => setOpen(false)}
    >
      {cloneElement(children, { 'aria-describedby': id })}
      <span id={id} hidden>
        {text}
      </span>
      {open &&
        createPortal(
          <span
            ref={bubble}
            className="tip-bubble"
            aria-hidden="true"
            onMouseEnter={show}
            onMouseLeave={hideSoon}
          >
            {text}
          </span>,
          document.body,
        )}
    </span>
  )
}
