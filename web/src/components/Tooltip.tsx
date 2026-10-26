import {
  cloneElement,
  useEffect,
  useId,
  useLayoutEffect,
  useRef,
  useState,
  type ReactElement,
  type Ref,
  type RefObject,
} from 'react'
import { createPortal } from 'react-dom'

// One bubble at a time: a tooltip opened by keyboard focus closes when the pointer opens another.
let closeShown: (() => void) | undefined

// The bubble both kinds of tip share. It renders at <body>, positioned from its anchor, because a
// table's scroll frame would clip it.
function useBubble(anchor: RefObject<HTMLElement | null>, text: string, side: 'above' | 'right' = 'above') {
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

  // Above the anchor, centred; below it when there is no room above; kept on screen. Beside it,
  // on the right, for an anchor in a column of them (the sidebar rail), where above would cover
  // the one before.
  useLayoutEffect(() => {
    if (!open || !anchor.current || !bubble.current) return
    const r = anchor.current.getBoundingClientRect()
    const b = bubble.current.getBoundingClientRect()
    const gap = 6
    let top: number
    let left: number
    if (side === 'right') {
      top = Math.min(Math.max(8, r.top + r.height / 2 - b.height / 2), window.innerHeight - 8 - b.height)
      left = r.right + gap
    } else {
      const above = r.top - b.height - gap
      top = above >= 8 ? above : r.bottom + gap
      left = Math.min(Math.max(8, r.left + r.width / 2 - b.width / 2), window.innerWidth - 8 - b.width)
    }
    bubble.current.style.top = `${top}px`
    bubble.current.style.left = `${left}px`
  }, [open, anchor, side])

  const node =
    open &&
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
    )
  return { show, hideSoon, close, node }
}

// The short visible label of an icon button (and the reason a button is disabled), on hover and
// on keyboard focus; `title` showed only on a slow mouse hover. The text is also the trigger's
// description, from a hidden copy, so a screen reader hears it whether or not the bubble shows;
// `names` drops that when the text is already the trigger's name (a rail link), so it isn't heard
// twice.
export default function Tooltip({
  text,
  side,
  names = false,
  children,
}: {
  text: string
  side?: 'above' | 'right'
  names?: boolean
  children: ReactElement<{ 'aria-describedby'?: string }>
}) {
  const id = useId()
  const wrap = useRef<HTMLSpanElement>(null)
  const { show, hideSoon, close, node } = useBubble(wrap, text, side)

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
      onBlur={close}
    >
      {names ? children : cloneElement(children, { 'aria-describedby': id })}
      {!names && (
        <span id={id} hidden>
          {text}
        </span>
      )}
      {node}
    </span>
  )
}

// Whether the element, or anything in it, is ellipsized: text-overflow leaves scrollWidth at the
// full text's width.
function isCut(el: HTMLElement) {
  return [el, ...el.querySelectorAll<HTMLElement>('*')].some((n) => n.scrollWidth > n.clientWidth)
}

// The whole of a table value cut short by an ellipsis, on hover, and only when it is cut. It adds
// no tab stop and no description: the cut is visual, so a screen reader already reads all of it.
// The child is the element that holds the value (a td, a .cap span, a link, a Select option); it
// gets no wrapper, which a table cell can't take, and keeps its own mouse handlers.
export function FullText({
  text,
  children,
}: {
  text: string
  children: ReactElement<{ ref?: Ref<HTMLElement>; onMouseEnter?: () => void; onMouseLeave?: () => void }>
}) {
  const anchor = useRef<HTMLElement>(null)
  const { show, hideSoon, node } = useBubble(anchor, text)
  return (
    <>
      {cloneElement(children, {
        ref: anchor,
        onMouseEnter: () => {
          children.props.onMouseEnter?.()
          if (anchor.current && isCut(anchor.current)) show()
        },
        onMouseLeave: () => {
          children.props.onMouseLeave?.()
          hideSoon()
        },
      })}
      {node}
    </>
  )
}
