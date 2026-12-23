import {
  cloneElement,
  useEffect,
  useId,
  useLayoutEffect,
  useRef,
  useState,
  type FocusEvent as ReactFocusEvent,
  type MouseEvent as ReactMouseEvent,
  type ReactElement,
  type Ref,
  type RefObject,
} from 'react'
import { createPortal } from 'react-dom'
import { useSettled } from '../lib/settled'

// Whether a mouseover is the pointer arriving, not moving between the anchor's own children,
// where it fires again: a bubble put away with Escape stays away until the pointer comes back.
function arrives(e: ReactMouseEvent<HTMLElement>) {
  return !(e.relatedTarget instanceof Node && e.currentTarget.contains(e.relatedTarget))
}

// One bubble at a time: a tooltip opened by keyboard focus closes when the pointer opens another.
let closeShown: (() => void) | undefined

// The bubble both kinds of tip share. It renders at <body>, positioned from its anchor, because a
// table's scroll frame would clip it. It takes no pointer events: in a column of buttons it covers
// part of the one above, and that button's clicks must reach it.
function useBubble(anchor: RefObject<HTMLElement | null>, text: string, side: 'above' | 'right' = 'above') {
  const bubble = useRef<HTMLSpanElement>(null)
  const hideTimer = useRef<number | undefined>(undefined)
  const byPointer = useRef(false)
  const openedAt = useRef<{ top: number; left: number } | null>(null)
  const [open, setOpen] = useState(false)
  // Placed again when an arrival ends: its anchor may have been measured in a list still
  // dropping in, or a dialog still settling.
  const settled = useSettled(open)
  const [close] = useState(() => () => setOpen(false))

  // Stable, as close is, because the pointer effect below uses them.
  const [{ cancelHide, hideSoon }] = useState(() => {
    const cancelHide = () => {
      window.clearTimeout(hideTimer.current)
      hideTimer.current = undefined
    }
    // A short grace, so the pointer can cross the gap onto the bubble (WCAG 1.4.13).
    const hideSoon = () => {
      cancelHide()
      hideTimer.current = window.setTimeout(() => {
        hideTimer.current = undefined
        setOpen(false)
      }, 100)
    }
    return { cancelHide, hideSoon }
  })
  const show = (via: 'pointer' | 'focus' = 'pointer') => {
    cancelHide()
    byPointer.current = via === 'pointer'
    if (closeShown !== close) closeShown?.()
    closeShown = close
    setOpen(true)
  }
  useEffect(
    () => () => {
      window.clearTimeout(hideTimer.current)
      if (closeShown === close) closeShown = undefined
    },
    [close],
  )

  // Hoverable without taking the pointer: a bubble opened by the pointer stays open while the
  // pointer is over it, and closes after the grace once it is over neither the bubble nor the
  // anchor. One opened by keyboard focus ignores the pointer.
  useEffect(() => {
    if (!open) return
    const within = (el: HTMLElement | null, e: MouseEvent) => {
      const r = el?.getBoundingClientRect()
      return !!r && e.clientX >= r.left && e.clientX <= r.right && e.clientY >= r.top && e.clientY <= r.bottom
    }
    const onMove = (e: MouseEvent) => {
      if (!byPointer.current) return
      if (within(bubble.current, e)) cancelHide()
      else if (!within(anchor.current, e) && hideTimer.current === undefined) hideSoon()
    }
    document.addEventListener('mousemove', onMove)
    return () => document.removeEventListener('mousemove', onMove)
  }, [open, anchor, cancelHide, hideSoon])

  useEffect(() => {
    if (!open) return
    const onKey = (e: KeyboardEvent) => {
      if (e.key === 'Escape') setOpen(false)
    }
    // Close rather than follow, as the Select list does (useAnchoredList), and as there only
    // for a scroll that moved the anchor: the scroll event comes a frame late, so the scroll that
    // brought a button into view as Tab focused it closed the bubble its focus had just opened.
    const onScroll = () => {
      const r = anchor.current?.getBoundingClientRect()
      const at = openedAt.current
      if (r && at && Math.abs(r.top - at.top) < 1 && Math.abs(r.left - at.left) < 1) return
      setOpen(false)
    }
    document.addEventListener('keydown', onKey)
    window.addEventListener('scroll', onScroll, true)
    return () => {
      document.removeEventListener('keydown', onKey)
      window.removeEventListener('scroll', onScroll, true)
    }
  }, [open, anchor])

  // Above the anchor, centered; below it when there is no room above; kept on screen. Beside it,
  // on the right, for an anchor in a column of them (the sidebar rail), where above would cover
  // the one before.
  useLayoutEffect(() => {
    if (!open || !anchor.current || !bubble.current) return
    const r = anchor.current.getBoundingClientRect()
    openedAt.current = { top: r.top, left: r.left }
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
  }, [open, anchor, side, settled])

  const node =
    open &&
    createPortal(
      // aria-hidden: its text is the trigger's description already. With no role to find it by, a
      // test finds it by its test id, as the dialog backdrop is.
      <span ref={bubble} className="tip-bubble" aria-hidden="true" data-testid="tooltip">
        {text}
      </span>,
      document.body,
    )
  return { show, hideSoon, close, node }
}

// The short visible label of an icon button, on hover and on keyboard focus; `title` showed only
// on a slow mouse hover. The text is also the trigger's description, from a hidden copy, so a
// screen reader hears it whether or not the bubble shows; `names` drops that when the text is
// already the trigger's name (a rail link), so it isn't heard twice.
//
// `reason`: why the button can't be used now. The bubble shows it in place of the label, and the
// button is aria-disabled, not disabled: a disabled button takes no focus, so its reason reached
// only a mouse, never the keyboard or a touch. It keeps its place in the tab order, does nothing
// when activated, and shows the reason on focus and on a tap. Keep native `disabled` for a
// button that is only busy.
export default function Tooltip({
  text,
  reason,
  side,
  names = false,
  children,
}: {
  text: string
  reason?: string | null
  side?: 'above' | 'right'
  names?: boolean
  children: ReactElement<{
    'aria-describedby'?: string
    'aria-disabled'?: boolean
    disabled?: boolean
    onClick?: (e: ReactMouseEvent<HTMLElement>) => void
  }>
}) {
  const id = useId()
  const wrap = useRef<HTMLSpanElement>(null)
  const focused = useRef(false)
  const shown = reason || text
  const { show, hideSoon, close, node } = useBubble(wrap, shown, side)

  const focusVisible = (el: EventTarget) => {
    try {
      return (el as HTMLElement).matches(':focus-visible')
    } catch {
      return true
    }
  }

  const extra = {
    ...(names ? {} : { 'aria-describedby': id }),
    ...(reason
      ? {
          'aria-disabled': true,
          disabled: undefined,
          onClick: (e: ReactMouseEvent<HTMLElement>) => e.preventDefault(),
        }
      : {}),
  }

  return (
    <span
      className={reason ? 'has-tip blocked' : 'has-tip'}
      ref={wrap}
      // A bubble opened by focus stays the focus's: the pointer crossing the button doesn't take
      // it over and close it on the way out.
      // onMouseOver, never onMouseEnter: React makes an enter from the mouseout of what the
      // pointer left, and when that was removed while the pointer rested on it (a skeleton its
      // content replaced) no mouseout comes, so the enter never fired and the bubble never showed.
      onMouseOver={(e) => {
        if (arrives(e)) show(focused.current ? 'focus' : 'pointer')
      }}
      onMouseLeave={() => {
        if (!focused.current) hideSoon()
      }}
      onFocus={(e) => {
        // A click focuses the button too; only keyboard focus opens it.
        if (!focusVisible(e.target)) return
        focused.current = true
        show('focus')
      }}
      onBlur={() => {
        focused.current = false
        close()
      }}
      // A tap opens the bubble through the mouse events a touch browser makes up, and it then sat
      // above the dialog the tap opened. Acting on the button puts it away; on one that can't be
      // used, the tap is how touch reads the reason.
      onClick={() => (reason ? show('focus') : close())}
    >
      {cloneElement(children, extra)}
      {!names && (
        <span id={id} hidden>
          {shown}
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

// The whole of a value cut short by an ellipsis, on hover or the keyboard's focus of a child that
// takes it, and only when it is cut. It adds
// no tab stop and no description: the cut is visual, so a screen reader already reads all of it.
// The child is the element that holds the value (a td, a .cap span, a link, a Select option); it
// gets no wrapper, which a table cell can't take, and keeps its own mouse handlers.
export function FullText({
  text,
  children,
}: {
  text: string
  children: ReactElement<{
    ref?: Ref<HTMLElement>
    onMouseOver?: (e: ReactMouseEvent<HTMLElement>) => void
    onMouseLeave?: () => void
    onFocus?: (e: ReactFocusEvent<HTMLElement>) => void
    onBlur?: (e: ReactFocusEvent<HTMLElement>) => void
  }>
}) {
  const anchor = useRef<HTMLElement>(null)
  const { show, hideSoon, close, node } = useBubble(anchor, text)
  const focused = useRef(false)
  return (
    <>
      {cloneElement(children, {
        ref: anchor,
        // A bubble opened by focus stays the focus's, as Tooltip's does: the pointer crossing it
        // doesn't take it over and close it on the way out.
        // onMouseOver, as Tooltip's is, and as there only when the pointer arrives.
        onMouseOver: (e: ReactMouseEvent<HTMLElement>) => {
          children.props.onMouseOver?.(e)
          if (!arrives(e)) return
          if (anchor.current && isCut(anchor.current)) show(focused.current ? 'focus' : 'pointer')
        },
        onMouseLeave: () => {
          children.props.onMouseLeave?.()
          if (!focused.current) hideSoon()
        },
        // A child that takes the keyboard's focus itself (a link, a button) shows it then too: a
        // cut name is otherwise the pointer's alone. One that takes none never gets these.
        onFocus: (e: ReactFocusEvent<HTMLElement>) => {
          children.props.onFocus?.(e)
          let seen = true
          try {
            seen = e.target.matches(':focus-visible')
          } catch {
            // No :focus-visible to ask: show it.
          }
          if (!(seen && anchor.current && isCut(anchor.current))) return
          focused.current = true
          show('focus')
        },
        onBlur: (e: ReactFocusEvent<HTMLElement>) => {
          children.props.onBlur?.(e)
          focused.current = false
          close()
        },
      })}
      {node}
    </>
  )
}
