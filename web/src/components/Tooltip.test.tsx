import { act, fireEvent, render, screen } from '@testing-library/react'
import { afterEach, describe, expect, it, vi } from 'vitest'
import Tooltip from './Tooltip'

const bubble = () => document.body.querySelector('.tip-bubble')

describe('Tooltip', () => {
  afterEach(() => {
    vi.useRealTimers()
    vi.restoreAllMocks()
  })

  it('describes the trigger whether or not the bubble shows', () => {
    render(
      <Tooltip text="Delete pipeline">
        <button aria-label="Delete orders">x</button>
      </Tooltip>,
    )
    const button = screen.getByRole('button', { name: 'Delete orders' })
    expect(button).toHaveAccessibleDescription('Delete pipeline')
    expect(bubble()).toBeNull()
  })

  it('describes a disabled trigger with the reason', () => {
    render(
      <Tooltip text="This pipeline is disabled">
        <button aria-label="Run orders now" disabled>
          x
        </button>
      </Tooltip>,
    )
    expect(screen.getByRole('button', { name: 'Run orders now' })).toHaveAccessibleDescription(
      'This pipeline is disabled',
    )
  })

  it('shows on hover and hides shortly after the pointer leaves', () => {
    vi.useFakeTimers()
    render(
      <Tooltip text="Run now">
        <button aria-label="Run orders now">x</button>
      </Tooltip>,
    )
    const wrap = screen.getByRole('button').parentElement!
    fireEvent.mouseEnter(wrap)
    expect(bubble()).toHaveTextContent('Run now')
    expect(bubble()).toHaveAttribute('aria-hidden', 'true')

    fireEvent.mouseLeave(wrap)
    expect(bubble()).not.toBeNull()
    act(() => vi.advanceTimersByTime(100))
    expect(bubble()).toBeNull()
  })

  it('stays open while the pointer is on the bubble', () => {
    vi.useFakeTimers()
    render(
      <Tooltip text="Run now">
        <button aria-label="Run orders now">x</button>
      </Tooltip>,
    )
    const wrap = screen.getByRole('button').parentElement!
    fireEvent.mouseEnter(wrap)
    fireEvent.mouseLeave(wrap)
    fireEvent.mouseEnter(bubble()!)
    act(() => vi.advanceTimersByTime(500))
    expect(bubble()).not.toBeNull()
  })

  // jsdom never matches :focus-visible, so keyboard focus is stubbed; a real browser is checked in e2e.
  const keyboardFocus = () => {
    const matches = Element.prototype.matches
    vi.spyOn(Element.prototype, 'matches').mockImplementation(function (this: Element, sel: string) {
      return sel === ':focus-visible' ? true : matches.call(this, sel)
    })
  }

  it('does not open on a focus that is not keyboard focus, such as a click', () => {
    render(
      <Tooltip text="Edit pipeline">
        <button aria-label="Edit pipeline">x</button>
      </Tooltip>,
    )
    act(() => screen.getByRole('button').focus())
    expect(bubble()).toBeNull()
  })

  it('shows on keyboard focus and closes on Escape', () => {
    keyboardFocus()
    render(
      <Tooltip text="Edit pipeline">
        <button aria-label="Edit pipeline">x</button>
      </Tooltip>,
    )
    const button = screen.getByRole('button')
    act(() => button.focus())
    expect(bubble()).toHaveTextContent('Edit pipeline')

    fireEvent.keyDown(document, { key: 'Escape' })
    expect(bubble()).toBeNull()
  })

  it('closes on blur', () => {
    keyboardFocus()
    render(
      <Tooltip text="Edit pipeline">
        <button aria-label="Edit pipeline">x</button>
      </Tooltip>,
    )
    const button = screen.getByRole('button')
    act(() => button.focus())
    expect(bubble()).not.toBeNull()
    act(() => button.blur())
    expect(bubble()).toBeNull()
  })

  it('shows one bubble at a time', () => {
    keyboardFocus()
    render(
      <>
        <Tooltip text="Run now">
          <button aria-label="Run orders now">x</button>
        </Tooltip>
        <Tooltip text="Delete pipeline">
          <button aria-label="Delete orders">x</button>
        </Tooltip>
      </>,
    )
    act(() => screen.getByRole('button', { name: 'Run orders now' }).focus())
    fireEvent.mouseEnter(screen.getByRole('button', { name: 'Delete orders' }).parentElement!)
    const shown = document.body.querySelectorAll('.tip-bubble')
    expect(shown).toHaveLength(1)
    expect(shown[0]).toHaveTextContent('Delete pipeline')
  })
})
