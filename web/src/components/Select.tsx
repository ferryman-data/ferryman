import { useCallback, useEffect, useId, useLayoutEffect, useRef, useState } from 'react'
import { createPortal } from 'react-dom'
import { FullText } from './Tooltip'

export interface SelectOption {
  value: string
  label: string
  // What the option means, as a second line under the label (a run status).
  description?: string
  // A disabled option stays listed but can't be picked; `note` says why, beside the label.
  disabled?: boolean
  note?: string
}

interface Props {
  value: string
  options: SelectOption[]
  onChange: (value: string) => void
  placeholder?: string
  id?: string
  disabled?: boolean
  ariaLabel?: string
}

interface Rect {
  left: number
  top: number
  width: number
  maxWidth: number
  flipped: boolean
}

const MAX_LIST_HEIGHT = 260
const TYPEAHEAD_MS = 500

export default function Select({
  value,
  options,
  onChange,
  placeholder = '—',
  id,
  disabled,
  ariaLabel,
}: Props) {
  const listId = useId()
  const triggerRef = useRef<HTMLButtonElement>(null)
  const listRef = useRef<HTMLUListElement>(null)
  const typed = useRef({ buffer: '', at: 0 })

  const [open, setOpen] = useState(false)
  const [active, setActive] = useState(0)
  const [rect, setRect] = useState<Rect | null>(null)
  // Where the trigger was when the list opened, to tell a scroll that moved it from a late one.
  const openedAt = useRef<{ top: number; left: number } | null>(null)

  const selectedIndex = options.findIndex((o) => o.value === value)
  const selected = selectedIndex >= 0 ? options[selectedIndex] : undefined

  const close = useCallback((refocus = true) => {
    setOpen(false)
    if (refocus) triggerRef.current?.focus()
  }, [])

  const enabledFrom = useCallback(
    (from: number, step: 1 | -1) => {
      for (let i = from; i >= 0 && i < options.length; i += step) if (!options[i].disabled) return i
      return -1
    },
    [options],
  )

  const openList = useCallback(() => {
    if (disabled) return
    setActive(selectedIndex >= 0 ? selectedIndex : Math.max(enabledFrom(0, 1), 0))
    setOpen(true)
  }, [disabled, selectedIndex, enabledFrom])

  const pick = useCallback(
    (index: number) => {
      const opt = options[index]
      if (opt?.disabled) return
      if (opt) onChange(opt.value)
      close()
    },
    [options, onChange, close],
  )

  // The list is portalled to <body> so `.content`'s overflow:auto can't clip it, which
  // means it must be positioned from the trigger's viewport rect.
  useLayoutEffect(() => {
    if (!open) return
    const el = triggerRef.current
    if (!el) return
    const r = el.getBoundingClientRect()
    openedAt.current = { top: r.top, left: r.left }
    const below = window.innerHeight - r.bottom
    const flipped = below < Math.min(MAX_LIST_HEIGHT, options.length * 34 + 8) && r.top > below
    // The list is at least as wide as the trigger but grows to fit its content (a
    // native popup sizes to content; matching the trigger truncates long labels).
    // Keep it on screen when that growth would overflow the right edge.
    const maxWidth = Math.min(window.innerWidth - 16, 460)
    const left = Math.max(8, Math.min(r.left, window.innerWidth - 8 - Math.max(r.width, 160)))
    setRect({
      left,
      top: flipped ? r.top : r.bottom + 4,
      width: r.width,
      maxWidth,
      flipped,
    })
  }, [open, options.length])

  // Close rather than follow: a list that drifts from its trigger is worse than one
  // that dismisses.
  useEffect(() => {
    if (!open) return
    const onDocPointer = (e: PointerEvent) => {
      const t = e.target as Node
      if (triggerRef.current?.contains(t) || listRef.current?.contains(t)) return
      setOpen(false)
    }
    // Capture phase sees scrolls from every element, including the list's own
    // overflow — so ignore those, or scrolling the options (or arrowing past the
    // visible ones, which calls scrollIntoView) would dismiss the list.
    // A scroll that left the trigger where it was is not one to close for: the scroll event
    // comes a frame late, so a click that first scrolled the trigger into view (a scroll still
    // settling, or a test's click) closed the list it had just opened.
    const onScroll = (e: Event) => {
      if (listRef.current?.contains(e.target as Node)) return
      const r = triggerRef.current?.getBoundingClientRect()
      const at = openedAt.current
      if (r && at && Math.abs(r.top - at.top) < 1 && Math.abs(r.left - at.left) < 1) return
      setOpen(false)
    }
    const onResize = () => setOpen(false)
    document.addEventListener('pointerdown', onDocPointer)
    window.addEventListener('scroll', onScroll, true)
    window.addEventListener('resize', onResize)
    return () => {
      document.removeEventListener('pointerdown', onDocPointer)
      window.removeEventListener('scroll', onScroll, true)
      window.removeEventListener('resize', onResize)
    }
  }, [open])

  // Keep the active option in view when arrowing through a long list.
  useEffect(() => {
    if (!open) return
    const el = document.getElementById(`${listId}-opt-${active}`)
    el?.scrollIntoView({ block: 'nearest' })
  }, [open, active, listId])

  const typeahead = (key: string) => {
    const now = Date.now()
    typed.current.buffer = now - typed.current.at > TYPEAHEAD_MS ? key : typed.current.buffer + key
    typed.current.at = now
    const prefix = typed.current.buffer.toLowerCase()
    const found = options.findIndex((o) => !o.disabled && o.label.toLowerCase().startsWith(prefix))
    if (found >= 0) setActive(found)
  }

  const onKeyDown = (e: React.KeyboardEvent) => {
    if (disabled) return
    if (!open) {
      if (['Enter', ' ', 'ArrowDown', 'ArrowUp'].includes(e.key)) {
        e.preventDefault()
        openList()
      }
      return
    }
    switch (e.key) {
      case 'ArrowDown':
        e.preventDefault()
        setActive((i) => {
          const j = enabledFrom(i + 1, 1)
          return j >= 0 ? j : i
        })
        break
      case 'ArrowUp':
        e.preventDefault()
        setActive((i) => {
          const j = enabledFrom(i - 1, -1)
          return j >= 0 ? j : i
        })
        break
      case 'Home':
        e.preventDefault()
        setActive(Math.max(enabledFrom(0, 1), 0))
        break
      case 'End':
        e.preventDefault()
        setActive((i) => {
          const j = enabledFrom(options.length - 1, -1)
          return j >= 0 ? j : i
        })
        break
      case 'Enter':
      case ' ':
        e.preventDefault()
        pick(active)
        break
      case 'Escape':
        // Closes the list only: inside a dialog, Escape reaching the document closed the dialog too.
        e.preventDefault()
        e.stopPropagation()
        close()
        break
      case 'Tab':
        setOpen(false)
        break
      default:
        if (e.key.length === 1 && !e.metaKey && !e.ctrlKey && !e.altKey) typeahead(e.key)
    }
  }

  return (
    <>
      <button
        ref={triggerRef}
        id={id}
        type="button"
        role="combobox"
        aria-label={ariaLabel}
        aria-haspopup="listbox"
        aria-expanded={open}
        aria-controls={open ? listId : undefined}
        aria-activedescendant={open ? `${listId}-opt-${active}` : undefined}
        disabled={disabled}
        className={selected ? 'select-trigger' : 'select-trigger placeholder'}
        onClick={() => (open ? close(false) : openList())}
        onKeyDown={onKeyDown}
      >
        <span className="select-value">{selected ? selected.label : placeholder}</span>
        <svg className="select-chevron" viewBox="0 0 24 24" aria-hidden="true">
          <path d="M6 9.5 12 15.5 18 9.5" />
        </svg>
      </button>

      {open &&
        createPortal(
          <ul
            ref={listRef}
            id={listId}
            role="listbox"
            className="select-list"
            style={{
              left: rect?.left,
              top: rect?.flipped ? undefined : rect?.top,
              bottom: rect?.flipped ? window.innerHeight - (rect?.top ?? 0) + 4 : undefined,
              minWidth: rect?.width,
              maxWidth: rect?.maxWidth,
            }}
          >
            {options.map((o, i) => (
              // A long table name is cut; hovering it shows the whole label and note.
              <FullText key={o.value} text={o.note ? `${o.label}: ${o.note}` : o.label}>
                <li
                  id={`${listId}-opt-${i}`}
                  role="option"
                  aria-selected={o.value === value}
                  aria-disabled={o.disabled || undefined}
                  className={
                    'select-option' +
                    (i === active ? ' active' : '') +
                    (o.value === value ? ' selected' : '') +
                    (o.disabled ? ' disabled' : '') +
                    (o.description ? ' described' : '')
                  }
                  onPointerDown={(e) => e.preventDefault()} // keep focus on the trigger
                  onClick={() => pick(i)}
                  onMouseEnter={() => !o.disabled && setActive(i)}
                >
                  {o.description ? (
                    <span className="select-text">
                      <span className="select-label">{o.label}</span>
                      <span className="select-desc">{o.description}</span>
                    </span>
                  ) : (
                    <span className="select-label">{o.label}</span>
                  )}
                  {o.note && <span className="select-note">{o.note}</span>}
                </li>
              </FullText>
            ))}
          </ul>,
          document.body,
        )}
    </>
  )
}
