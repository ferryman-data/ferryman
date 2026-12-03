import { fireEvent, render, screen } from '@testing-library/react'
import { useState } from 'react'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import TimeField from './TimeField'

// The picker follows the viewer's clock, which is the machine's own: named here, so the tests
// read the same on a 24-hour machine.
const clock = vi.hoisted(() => ({ hour12: true }))
vi.mock('../lib/clock', () => ({ VIEWER_CLOCK: clock }))
beforeEach(() => {
  clock.hour12 = true
})

function Field({ start = '' }: { start?: string }) {
  const [value, setValue] = useState(start)
  return <TimeField aria-label="Time 1" value={value} onValue={setValue} />
}
const box = () => screen.getByLabelText('Time 1') as HTMLInputElement
const pick = (part: string, text: string) =>
  fireEvent.click(
    [...document.querySelectorAll(`.time-pop [data-part="${part}"] button`)].find(
      (b) => b.textContent === text,
    )!,
  )

describe('TimeField', () => {
  it('is the browser’s own time box, and typing in it sets the value', () => {
    render(<Field />)
    expect(box()).toHaveAttribute('type', 'time')
    fireEvent.change(box(), { target: { value: '06:15' } })
    expect(box().value).toBe('06:15')
  })

  it('opens its picker for a mouse only, hidden from assistive tech and the keyboard', () => {
    render(<Field start="09:30" />)
    fireEvent.pointerDown(box(), { pointerType: 'touch' })
    expect(document.querySelector('.time-pop')).toBeNull()
    fireEvent.pointerDown(box(), { pointerType: 'mouse' })
    const pop = document.querySelector('.time-pop')!
    expect(pop).toHaveAttribute('aria-hidden', 'true')
    for (const b of pop.querySelectorAll('button')) expect(b).toHaveAttribute('tabindex', '-1')
  })

  it('sets the hour, the minute and the half of the day, each keeping the others', () => {
    render(<Field start="09:30" />)
    fireEvent.pointerDown(box(), { pointerType: 'mouse' })
    pick('hour', '7')
    expect(box().value).toBe('07:30')
    pick('minute', '45')
    expect(box().value).toBe('07:45')
    pick('half', 'PM')
    expect(box().value).toBe('19:45')
    pick('hour', '12')
    expect(box().value).toBe('12:45')
    pick('half', 'AM')
    expect(box().value).toBe('00:45')
  })

  it('starts an empty box on the hour chosen', () => {
    render(<Field />)
    fireEvent.pointerDown(box(), { pointerType: 'mouse' })
    pick('hour', '8')
    expect(box().value).toBe('08:00')
  })

  it('closes on Escape, keeping the value, and when the box loses the focus', () => {
    render(<Field start="09:30" />)
    fireEvent.pointerDown(box(), { pointerType: 'mouse' })
    fireEvent.keyDown(box(), { key: 'Escape' })
    expect(document.querySelector('.time-pop')).toBeNull()
    expect(box().value).toBe('09:30')
    fireEvent.pointerDown(box(), { pointerType: 'mouse' })
    fireEvent.blur(box())
    expect(document.querySelector('.time-pop')).toBeNull()
  })

  it('shows 24 hours and no AM or PM to a 24-hour reader', () => {
    clock.hour12 = false
    render(<Field start="09:30" />)
    fireEvent.pointerDown(box(), { pointerType: 'mouse' })
    expect(document.querySelector('.time-pop [data-part="half"]')).toBeNull()
    pick('hour', '17')
    expect(box().value).toBe('17:30')
  })
})
