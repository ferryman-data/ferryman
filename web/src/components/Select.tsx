import { useCallback, useEffect, useId, useRef, useState } from 'react'
import { createPortal } from 'react-dom'
import { FullText } from './Tooltip'
import { useLeave } from '../lib/useLeave'
import { useAnchoredList } from './useAnchoredList'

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
  // Its choices are being fetched: it says so in place of a value, with a spinner, and can't be
  // opened until they arrive.
  loading?: string
  ariaLabel?: string
  // The id of the help under it, as an input's `aria-describedby`.
  describedBy?: string
  // A choice must be made: said to assistive tech, as an input's `required` is.
  required?: boolean
}

const TYPEAHEAD_MS = 500

export default function Select({
  value,
  options,
  onChange,
  placeholder = '—',
  id,
  disabled: disabledProp,
  loading,
  ariaLabel,
  describedBy,
  required,
}: Props) {
  const disabled = disabledProp || Boolean(loading)
  const listId = useId()
  const triggerRef = useRef<HTMLButtonElement>(null)
  const listRef = useRef<HTMLUListElement>(null)
  const typed = useRef({ buffer: '', at: 0 })

  const [open, setOpen] = useState(false)
  const [active, setActive] = useState(0)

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

  const dismiss = useCallback(() => setOpen(false), [])
  const listStyle = useAnchoredList(open, triggerRef, listRef, options.length, dismiss)
  useLeave(open, listRef)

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
        aria-describedby={describedBy}
        aria-required={required || undefined}
        aria-haspopup="listbox"
        aria-expanded={open}
        aria-controls={open ? listId : undefined}
        aria-activedescendant={open ? `${listId}-opt-${active}` : undefined}
        disabled={disabled}
        aria-busy={loading ? true : undefined}
        className={
          loading ? 'select-trigger busy' : selected ? 'select-trigger' : 'select-trigger placeholder'
        }
        onClick={() => (open ? close(false) : openList())}
        onKeyDown={onKeyDown}
      >
        <span className="select-value">{loading ?? (selected ? selected.label : placeholder)}</span>
        {loading ? (
          <svg className="select-chevron spinner" viewBox="0 0 24 24" aria-hidden="true">
            <circle cx="12" cy="12" r="8.5" strokeDasharray="40 18" />
          </svg>
        ) : (
          <svg className="select-chevron" viewBox="0 0 24 24" aria-hidden="true">
            <path d="M6 9.5 12 15.5 18 9.5" />
          </svg>
        )}
      </button>

      {open &&
        createPortal(
          <ul ref={listRef} id={listId} role="listbox" className="select-list" style={listStyle}>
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
