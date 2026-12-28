import { fireEvent, render, screen } from '@testing-library/react'
import { useState } from 'react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import DateField from './DateField'

beforeEach(() => {
  vi.useFakeTimers({ toFake: ['Date'] })
  vi.setSystemTime(new Date(2026, 11, 11, 9, 0))
})
afterEach(() => {
  vi.useRealTimers()
})

function Field({ start = '', min, max }: { start?: string; min?: string; max?: string }) {
  const [value, setValue] = useState(start)
  return <DateField aria-label="From this day" value={value} min={min} max={max} onValue={setValue} />
}
const box = () => screen.getByLabelText('From this day') as HTMLInputElement
const open = () => fireEvent.pointerDown(box(), { pointerType: 'mouse' })
const month = () => document.querySelector('.date-head span')!.textContent
const days = () => [...document.querySelectorAll<HTMLButtonElement>('.date-grid button')]
const day = (text: string) => days().find((b) => b.textContent === text)!
const [back, on] = [0, 1].map((i) => () => document.querySelectorAll('.date-head button')[i])

describe('DateField', () => {
  it('is the browser’s own date box, and typing in it sets the value', () => {
    render(<Field />)
    expect(box()).toHaveAttribute('type', 'date')
    fireEvent.change(box(), { target: { value: '2026-12-03' } })
    expect(box().value).toBe('2026-12-03')
  })

  it('keeps a year as it is typed, and hands the day on once it is whole', () => {
    const given = vi.fn()
    // As the lists' address does: a day it can't read is none.
    const Strict = () => {
      const [value, setValue] = useState('')
      const take = (day: string) => {
        given(day)
        setValue(day < '1000' ? '' : day)
      }
      return <DateField aria-label="From this day" value={value} onValue={take} />
    }
    render(<Strict />)
    for (const typed of ['0002-12-03', '0020-12-03', '0202-12-03', '2026-12-03']) {
      fireEvent.change(box(), { target: { value: typed } })
      expect(box().value).toBe(typed)
    }
    expect(given.mock.calls).toEqual([['2026-12-03']])
  })

  it('shows the day it holds again when a year is left unfinished', () => {
    render(<Field start="2026-12-03" />)
    fireEvent.change(box(), { target: { value: '0002-12-03' } })
    fireEvent.blur(box())
    expect(box().value).toBe('2026-12-03')
  })

  it('opens its calendar for a mouse only, hidden from assistive tech and the keyboard', () => {
    render(<Field start="2026-12-03" />)
    fireEvent.pointerDown(box(), { pointerType: 'touch' })
    expect(document.querySelector('.date-pop')).toBeNull()
    open()
    const pop = document.querySelector('.date-pop')!
    expect(pop).toHaveAttribute('aria-hidden', 'true')
    for (const b of pop.querySelectorAll('button')) expect(b).toHaveAttribute('tabindex', '-1')
  })

  it('opens on the month of the day picked, each day under its weekday', () => {
    render(<Field start="2027-02-14" />)
    open()
    expect(month()).toBe('February 2027')
    expect(days()).toHaveLength(28)
    // February 1, 2027 is a Monday: the second column of a week that starts on Sunday.
    expect(day('1').style.gridColumnStart).toBe('2')
    expect(day('14')).toHaveClass('on')
  })

  it('opens an empty box on this month, with today marked', () => {
    render(<Field />)
    open()
    expect(month()).toBe('December 2026')
    expect(day('11')).toHaveClass('today')
    expect(document.querySelector('.date-grid .on')).toBeNull()
  })

  it('sets the day pressed and closes', () => {
    render(<Field start="2026-12-03" />)
    open()
    fireEvent.click(day('9'))
    expect(box().value).toBe('2026-12-09')
    expect(document.querySelector('.date-pop')).toBeNull()
  })

  it('turns to the months before and after, over a year’s end', () => {
    render(<Field start="2026-12-03" />)
    open()
    fireEvent.click(on())
    expect(month()).toBe('January 2027')
    expect(days()).toHaveLength(31)
    fireEvent.click(back())
    fireEvent.click(back())
    expect(month()).toBe('November 2026')
    fireEvent.click(day('30'))
    expect(box().value).toBe('2026-11-30')
  })

  it('offers no day before the earliest or after the latest, and no month past them', () => {
    render(<Field start="2026-12-08" min="2026-12-05" max="2027-01-10" />)
    open()
    expect(day('4')).toBeDisabled()
    expect(day('5')).toBeEnabled()
    expect(back()).toBeDisabled()
    fireEvent.click(on())
    expect(day('10')).toBeEnabled()
    expect(day('11')).toBeDisabled()
    expect(on()).toBeDisabled()
    expect(back()).toBeEnabled()
  })

  it('opens an empty box on the month of the latest day when today is past it', () => {
    render(<Field max="2026-10-20" />)
    open()
    expect(month()).toBe('October 2026')
  })

  it('stays inside the window beside its right edge, and no taller than the room under the box', () => {
    render(<Field start="2026-12-03" />)
    const at = {
      left: window.innerWidth - 100,
      right: window.innerWidth - 10,
      top: 40,
      bottom: 68,
      width: 90,
    }
    vi.spyOn(box(), 'getBoundingClientRect').mockReturnValue({
      ...at,
      height: 28,
      x: at.left,
      y: 40,
    } as DOMRect)
    vi.stubGlobal('innerHeight', 200)
    open()
    const pop = document.querySelector<HTMLElement>('.date-pop')!
    // The calendar is 234px wide whatever the box's width; the room under the box is 120px.
    expect(pop.style.left).toBe(`${window.innerWidth - 8 - 234}px`)
    expect(pop.style.maxHeight).toBe('120px')
    vi.unstubAllGlobals()
  })

  it('closes on Escape, keeping the value, and when the box loses the focus', () => {
    render(<Field start="2026-12-03" />)
    open()
    fireEvent.keyDown(box(), { key: 'Escape' })
    expect(document.querySelector('.date-pop')).toBeNull()
    expect(box().value).toBe('2026-12-03')
    open()
    fireEvent.blur(box())
    expect(document.querySelector('.date-pop')).toBeNull()
  })
})
