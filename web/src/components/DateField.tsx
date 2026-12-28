import { useCallback, useRef, useState, type ComponentProps } from 'react'
import { createPortal } from 'react-dom'
import { useLeave } from '../lib/useLeave'
import { useAnchoredList } from './useAnchoredList'

// A date box, as TimeField is a time box. The box is the browser's own `<input type="date">`,
// which the keyboard, a screen reader and a phone's own picker all work as they do anywhere. The
// browser's desktop calendar can't be styled, so with a mouse the box opens this one under it
// instead: a month of days, with the months before and after a press away. It only sets the
// box's value, so it is hidden from assistive tech and the keyboard, which have the box itself.
const WEEKDAYS = ['Su', 'Mo', 'Tu', 'We', 'Th', 'Fr', 'Sa']
const MONTH = new Intl.DateTimeFormat('en-US', { month: 'long', year: 'numeric' })
const two = (n: number) => String(n).padStart(2, '0')
const dayOf = (year: number, month: number, day: number) => `${year}-${two(month + 1)}-${two(day)}`
// The box gives a day from the year's first digit on (0002-12-03), before it has been typed whole.
const YEAR_UNFINISHED = /^0/
const A_DAY = /^(\d{4})-(\d{2})-(\d{2})$/
// The calendar's width as `.date-pop` lays it out (seven `--h-md` days, their gaps, the tray's and
// the card's padding, the border), and its height with six weeks: what keeps it in the window.
const POP_WIDTH = 234
const POP_HEIGHT = 262

// The month a day is in, as [year, month from 0]; none for text that is no day.
function monthOf(day: string | undefined): [number, number] | null {
  const parts = day === undefined ? null : A_DAY.exec(day)
  return parts ? [Number(parts[1]), Number(parts[2]) - 1] : null
}

function today(): string {
  const now = new Date()
  return dayOf(now.getFullYear(), now.getMonth(), now.getDate())
}

const Chevron = ({ back }: { back?: boolean }) => (
  <svg viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth="1.5" aria-hidden="true">
    <path
      d={back ? 'M10 3.5 5.5 8l4.5 4.5' : 'M6 3.5 10.5 8 6 12.5'}
      strokeLinecap="round"
      strokeLinejoin="round"
    />
  </svg>
)

export default function DateField({
  value,
  onValue,
  min,
  max,
  ...rest
}: Omit<ComponentProps<'input'>, 'type' | 'value' | 'onChange' | 'min' | 'max'> & {
  // A day as the browser's date box gives it (2026-12-10), or '' for none.
  value: string
  onValue: (value: string) => void
  min?: string
  max?: string
}) {
  const box = useRef<HTMLInputElement | null>(null)
  const pop = useRef<HTMLDivElement>(null)
  // What the box holds while its year is being typed: not a day to hand on yet, and put back as
  // `value` it would empty the box under the caret. Left unfinished, the box shows `value` again.
  const [typing, setTyping] = useState<string | null>(null)
  // The month on show while the calendar is open: null while it is shut.
  const [shown, setShown] = useState<[number, number] | null>(null)
  const open = shown !== null
  const dismiss = useCallback(() => setShown(null), [])
  const style = useAnchoredList(open, box, pop, 8, dismiss, POP_HEIGHT, POP_WIDTH)
  useLeave(open, pop)

  const now = today()
  // A day's text orders as its day does, so the bounds are compared as text.
  const allowed = (day: string) => (!min || day >= min) && (!max || day <= max)
  const start = () => {
    const from = monthOf(value) ?? monthOf(allowed(now) ? now : (max ?? min)) ?? monthOf(now)
    setShown(from)
  }
  const turn = (by: number) =>
    setShown((at) => {
      if (at === null) return at
      const next = new Date(at[0], at[1] + by, 1)
      return [next.getFullYear(), next.getMonth()]
    })

  const [year, month] = shown ?? [0, 0]
  const lead = open ? new Date(year, month, 1).getDay() : 0
  const days = open ? new Date(year, month + 1, 0).getDate() : 0
  const earlier = !min || dayOf(year, month, 1) > min
  const later = !max || dayOf(year, month, days) < max
  // Keeps the focus in the box, so typing carries on from a choice.
  const held = (e: { preventDefault: () => void }) => e.preventDefault()

  return (
    <>
      <input
        {...rest}
        type="date"
        value={typing ?? value}
        min={min}
        max={max}
        ref={box}
        onChange={(e) => {
          const unfinished = YEAR_UNFINISHED.test(e.target.value)
          setTyping(unfinished ? e.target.value : null)
          if (!unfinished) onValue(e.target.value)
        }}
        onPointerDown={(e) => {
          if (e.pointerType === 'mouse' && !open) start()
        }}
        // Where a click on the box opens the browser's own calendar, this one is open instead.
        onClick={(e) => {
          if (open) e.preventDefault()
        }}
        onKeyDown={(e) => {
          if (e.key === 'Escape' && open) {
            e.stopPropagation()
            dismiss()
          }
        }}
        onBlur={() => {
          setTyping(null)
          dismiss()
        }}
      />
      {open &&
        createPortal(
          <div
            ref={pop}
            className="date-pop"
            aria-hidden="true"
            style={{ left: style.left, top: style.top, bottom: style.bottom, maxHeight: style.maxHeight }}
          >
            <div className="date-head">
              <button
                type="button"
                tabIndex={-1}
                disabled={!earlier}
                onMouseDown={held}
                onClick={() => turn(-1)}
              >
                <Chevron back />
              </button>
              <span>{MONTH.format(new Date(year, month, 1))}</span>
              <button
                type="button"
                tabIndex={-1}
                disabled={!later}
                onMouseDown={held}
                onClick={() => turn(1)}
              >
                <Chevron />
              </button>
            </div>
            <div className="date-grid">
              {WEEKDAYS.map((name) => (
                <span key={name}>{name}</span>
              ))}
              {Array.from({ length: days }, (_, i) => {
                const day = dayOf(year, month, i + 1)
                const classes = [day === value && 'on', day === now && 'today'].filter(Boolean).join(' ')
                return (
                  <button
                    key={day}
                    type="button"
                    tabIndex={-1}
                    disabled={!allowed(day)}
                    className={classes || undefined}
                    style={i === 0 ? { gridColumnStart: lead + 1 } : undefined}
                    onMouseDown={held}
                    onClick={() => {
                      setTyping(null)
                      onValue(day)
                      dismiss()
                    }}
                  >
                    {i + 1}
                  </button>
                )
              })}
            </div>
          </div>,
          document.body,
        )}
    </>
  )
}
