import { useCallback, useRef, useState, type ComponentProps, type Ref } from 'react'
import { createPortal } from 'react-dom'
import { VIEWER_CLOCK } from '../lib/clock'
import { useLeave } from '../lib/useLeave'
import { useAnchoredList } from './useAnchoredList'

// A time box. The box is the browser's own `<input type="time">`, which the keyboard, a screen
// reader and a phone's own picker all work as they do anywhere. The browser's desktop picker
// can't be styled, so with a mouse the box opens this one under it instead: hours, minutes in
// steps of five, and AM or PM on the viewer's 12-hour clock. It only sets the box's value, so it
// is hidden from assistive tech and the keyboard, which have the box itself.
const MINUTES = [0, 5, 10, 15, 20, 25, 30, 35, 40, 45, 50, 55]
const HOURS_12 = [12, 1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11]
const HOURS_24 = Array.from({ length: 24 }, (_, h) => h)
const two = (n: number) => String(n).padStart(2, '0')

export default function TimeField({
  value,
  onValue,
  ref,
  ...rest
}: Omit<ComponentProps<'input'>, 'type' | 'value' | 'onChange'> & {
  value: string
  onValue: (value: string) => void
  ref?: Ref<HTMLInputElement>
}) {
  const box = useRef<HTMLInputElement | null>(null)
  const pop = useRef<HTMLDivElement>(null)
  const [open, setOpen] = useState(false)
  const dismiss = useCallback(() => setOpen(false), [])
  const style = useAnchoredList(open, box, pop, 7, dismiss)
  useLeave(open, pop)

  const [h, m] = /^\d\d:\d\d/.test(value)
    ? [Number(value.slice(0, 2)), Number(value.slice(3, 5))]
    : [null, null]
  const put = (hour: number, minute: number) => onValue(`${two(hour)}:${two(minute)}`)
  const twelve = VIEWER_CLOCK.hour12
  const pm = h !== null && h >= 12
  const column = (name: string, cells: { text: string; on: boolean; choose: () => void }[]) => (
    <div className="time-col" data-part={name}>
      {cells.map((c) => (
        <button
          key={c.text}
          type="button"
          tabIndex={-1}
          className={c.on ? 'on' : undefined}
          // Keeps the focus in the box, so typing carries on from a choice.
          onMouseDown={(e) => e.preventDefault()}
          onClick={c.choose}
        >
          {c.text}
        </button>
      ))}
    </div>
  )

  return (
    <>
      <input
        {...rest}
        type="time"
        value={value}
        ref={(el) => {
          box.current = el
          if (typeof ref === 'function') ref(el)
          else if (ref) ref.current = el
        }}
        onChange={(e) => onValue(e.target.value)}
        onPointerDown={(e) => {
          if (e.pointerType === 'mouse') setOpen(true)
        }}
        onKeyDown={(e) => {
          if (e.key === 'Escape' && open) {
            e.stopPropagation()
            setOpen(false)
          }
        }}
        onBlur={dismiss}
      />
      {open &&
        createPortal(
          <div
            ref={pop}
            className="time-pop"
            aria-hidden="true"
            style={{
              left: style.left,
              top: style.top,
              bottom: style.bottom,
              maxHeight: style.maxHeight,
            }}
          >
            {twelve
              ? column(
                  'hour',
                  HOURS_12.map((hour) => ({
                    text: String(hour),
                    on: h !== null && h % 12 === hour % 12,
                    choose: () => put((hour % 12) + (pm ? 12 : 0), m ?? 0),
                  })),
                )
              : column(
                  'hour',
                  HOURS_24.map((hour) => ({
                    text: two(hour),
                    on: h === hour,
                    choose: () => put(hour, m ?? 0),
                  })),
                )}
            {column(
              'minute',
              MINUTES.map((minute) => ({
                text: two(minute),
                on: m === minute,
                choose: () => put(h ?? 0, minute),
              })),
            )}
            {twelve &&
              column('half', [
                { text: 'AM', on: h !== null && !pm, choose: () => put((h ?? 0) % 12, m ?? 0) },
                { text: 'PM', on: pm, choose: () => put(((h ?? 0) % 12) + 12, m ?? 0) },
              ])}
          </div>,
          document.body,
        )}
    </>
  )
}
