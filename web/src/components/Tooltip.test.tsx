import { act, fireEvent, render, screen } from '@testing-library/react'
import { afterEach, describe, expect, it, vi } from 'vitest'
import Tooltip, { FullText } from './Tooltip'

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

  // What the pointer rested on was removed (a skeleton its content replaced), so no mouseout
  // comes from it: the browser sends only a mouseover whose relatedTarget is another element
  // React drew. React makes no mouseenter from that, and the bubble never showed.
  it('shows when the pointer arrives from an element that was removed', () => {
    render(
      <div data-testid="page">
        <Tooltip text="Run now">
          <button aria-label="Run orders now">x</button>
        </Tooltip>
      </div>,
    )
    fireEvent.mouseOver(screen.getByRole('button'), { relatedTarget: screen.getByTestId('page') })
    expect(bubble()).toHaveTextContent('Run now')
  })

  // mouseover fires again as the pointer crosses from the button to the icon in it.
  it('stays away after Escape while the pointer moves within its button', () => {
    render(
      <Tooltip text="Run now">
        <button aria-label="Run orders now">
          <svg data-testid="icon" />
        </button>
      </Tooltip>,
    )
    const button = screen.getByRole('button')
    fireEvent.mouseOver(button)
    fireEvent.keyDown(document, { key: 'Escape' })
    expect(bubble()).toBeNull()

    fireEvent.mouseOver(screen.getByTestId('icon'), { relatedTarget: button })
    expect(bubble()).toBeNull()
  })

  // The bubble takes no pointer events (checked in e2e: jsdom loads no CSS), so it follows the
  // pointer by position. jsdom lays nothing out, so both boxes are stubbed.
  const placeBubble = (wrap: HTMLElement) => {
    wrap.getBoundingClientRect = () =>
      ({ top: 100, bottom: 128, left: 100, right: 128, width: 28, height: 28 }) as DOMRect
    bubble()!.getBoundingClientRect = () =>
      ({ top: 70, bottom: 94, left: 90, right: 150, width: 60, height: 24 }) as DOMRect
  }

  it('stays open while the pointer is on the bubble, and closes once it leaves', () => {
    vi.useFakeTimers()
    render(
      <Tooltip text="Run now">
        <button aria-label="Run orders now">x</button>
      </Tooltip>,
    )
    const wrap = screen.getByRole('button').parentElement!
    fireEvent.mouseEnter(wrap)
    placeBubble(wrap)
    fireEvent.mouseLeave(wrap)
    fireEvent.mouseMove(document, { clientX: 95, clientY: 80 })
    act(() => vi.advanceTimersByTime(500))
    expect(bubble()).not.toBeNull()

    fireEvent.mouseMove(document, { clientX: 300, clientY: 300 })
    act(() => vi.advanceTimersByTime(50))
    // Moving on doesn't postpone the close.
    fireEvent.mouseMove(document, { clientX: 310, clientY: 300 })
    act(() => vi.advanceTimersByTime(50))
    expect(bubble()).toBeNull()
  })

  // jsdom can't tell keyboard focus from a click's: up to jsdom 29 :focus-visible never matched,
  // and from 31 it matches whatever has focus. So how focus came is stubbed, both ways; a real
  // browser is checked in e2e.
  const focusVisible = (visible: boolean) => {
    const matches = Element.prototype.matches
    vi.spyOn(Element.prototype, 'matches').mockImplementation(function (this: Element, sel: string) {
      return sel === ':focus-visible' ? visible : matches.call(this, sel)
    })
  }
  const keyboardFocus = () => focusVisible(true)
  const pointerFocus = () => focusVisible(false)

  it('does not open on a focus that is not keyboard focus, such as a click', () => {
    pointerFocus()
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

  it('keeps a bubble opened by keyboard focus open wherever the pointer goes', () => {
    vi.useFakeTimers()
    keyboardFocus()
    render(
      <Tooltip text="Edit pipeline">
        <button aria-label="Edit pipeline">x</button>
      </Tooltip>,
    )
    const button = screen.getByRole('button')
    act(() => button.focus())
    placeBubble(button.parentElement!)
    fireEvent.mouseMove(document, { clientX: 300, clientY: 300 })
    act(() => vi.advanceTimersByTime(500))
    expect(bubble()).not.toBeNull()
  })

  // jsdom lays nothing out, so the button's place is stubbed.
  const at = (el: HTMLElement, top: number) => {
    el.getBoundingClientRect = () =>
      ({ top, left: 40, bottom: top + 28, right: 68, width: 28, height: 28 }) as DOMRect
  }

  it('closes when a scroll moves its button', () => {
    render(
      <Tooltip text="Run now">
        <button aria-label="Run orders now">x</button>
      </Tooltip>,
    )
    const wrap = screen.getByRole('button').parentElement!
    at(wrap, 300)
    fireEvent.mouseOver(wrap)
    expect(bubble()).not.toBeNull()

    at(wrap, 260)
    fireEvent.scroll(document)
    expect(bubble()).toBeNull()
  })

  // Tab scrolls a button into view as it focuses it, and that scroll's event arrives a frame
  // later, after the focus opened the bubble: it closed the bubble at once.
  it('stays open for a scroll that left its button where it was', () => {
    render(
      <Tooltip text="Run now">
        <button aria-label="Run orders now">x</button>
      </Tooltip>,
    )
    const wrap = screen.getByRole('button').parentElement!
    at(wrap, 300)
    fireEvent.mouseOver(wrap)

    fireEvent.scroll(document)
    expect(bubble()).toHaveTextContent('Run now')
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

  it('adds no description when the text is already the trigger s name', () => {
    render(
      <Tooltip text="Pipelines" names>
        <a href="/pipelines">Pipelines</a>
      </Tooltip>,
    )
    expect(screen.getByRole('link', { name: 'Pipelines' })).not.toHaveAccessibleDescription()
  })

  it('sits beside the trigger on the right when asked, for a column of them', () => {
    render(
      <Tooltip text="Pipelines" side="right" names>
        <a href="/pipelines">P</a>
      </Tooltip>,
    )
    const wrap = screen.getByRole('link').parentElement!
    wrap.getBoundingClientRect = () =>
      ({ top: 100, bottom: 132, left: 8, right: 48, width: 40, height: 32 }) as DOMRect
    fireEvent.mouseEnter(wrap)
    expect(bubble()).toHaveStyle({ left: '54px' })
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

describe('FullText', () => {
  afterEach(() => vi.useRealTimers())

  // jsdom lays nothing out, so a cut is stubbed: text-overflow leaves scrollWidth at the full width.
  const cut = (el: HTMLElement, full: number, shown: number) => {
    Object.defineProperty(el, 'scrollWidth', { configurable: true, value: full })
    Object.defineProperty(el, 'clientWidth', { configurable: true, value: shown })
  }

  it('shows the whole value on hover when it is cut, and hides it after', () => {
    vi.useFakeTimers()
    render(
      <FullText text="a-very-long-host.example.com">
        <span className="cap">a-very-long-host.example.com</span>
      </FullText>,
    )
    const value = screen.getByText('a-very-long-host.example.com')
    cut(value, 300, 120)
    fireEvent.mouseEnter(value)
    expect(bubble()).toHaveTextContent('a-very-long-host.example.com')
    fireEvent.mouseLeave(value)
    act(() => vi.advanceTimersByTime(100))
    expect(bubble()).toBeNull()
  })

  it("shows the whole value on the keyboard's focus of a child that takes it, when it is cut", () => {
    render(
      <FullText text="a-very-long-pipeline-name">
        <a href="/x" className="cap">
          a-very-long-pipeline-name
        </a>
      </FullText>,
    )
    const link = screen.getByRole('link')
    act(() => link.focus())
    expect(bubble()).toBeNull()
    act(() => link.blur())
    cut(link, 300, 120)
    act(() => link.focus())
    expect(bubble()).toHaveTextContent('a-very-long-pipeline-name')
    // The pointer crossing it doesn't take the bubble from the focus.
    vi.useFakeTimers()
    fireEvent.mouseEnter(link)
    fireEvent.mouseLeave(link)
    act(() => vi.advanceTimersByTime(1000))
    expect(bubble()).toHaveTextContent('a-very-long-pipeline-name')
    act(() => link.blur())
    expect(bubble()).toBeNull()
  })

  it('shows nothing when the value fits', () => {
    render(
      <FullText text="db1">
        <span className="cap">db1</span>
      </FullText>,
    )
    const value = screen.getByText('db1')
    cut(value, 30, 120)
    fireEvent.mouseEnter(value)
    expect(bubble()).toBeNull()
  })

  it('wraps a table cell without adding an element, and finds a cut inside it', () => {
    render(
      <table>
        <tbody>
          <tr>
            <FullText text="orders → order_lines">
              <td>
                <span className="cap">orders</span> <span className="cap">order_lines</span>
              </td>
            </FullText>
          </tr>
        </tbody>
      </table>,
    )
    const cell = screen.getByRole('cell')
    expect(cell.parentElement?.tagName).toBe('TR')
    cut(screen.getByText('order_lines'), 200, 80)
    fireEvent.mouseEnter(cell)
    expect(bubble()).toHaveTextContent('orders → order_lines')
  })

  it('adds no tab stop and no description', () => {
    render(
      <FullText text="orders">
        <span className="cap">orders</span>
      </FullText>,
    )
    const value = screen.getByText('orders')
    expect(value).not.toHaveAttribute('tabindex')
    expect(value).not.toHaveAttribute('aria-describedby')
    expect(value).not.toHaveAttribute('title')
  })

  // #309 ---------------------------------------------------------------------------------------

  afterEach(() => {
    vi.restoreAllMocks()
  })

  // jsdom never matches :focus-visible, so keyboard focus is stubbed, as above.
  const keyboardFocus = () => {
    const matches = Element.prototype.matches
    vi.spyOn(Element.prototype, 'matches').mockImplementation(function (this: Element, sel: string) {
      return sel === ':focus-visible' ? true : matches.call(this, sel)
    })
  }

  it('keeps a button with a reason in the tab order, shows the reason on focus, and ignores its click', () => {
    // A disabled button takes no focus, so its reason reached only a mouse.
    const onClick = vi.fn()
    render(
      <Tooltip text="Run now" reason="Pipeline is disabled">
        <button aria-label="Run orders now" disabled={false} onClick={onClick}>
          run
        </button>
      </Tooltip>,
    )
    const button = screen.getByRole('button', { name: 'Run orders now' })

    expect(button).toHaveAttribute('aria-disabled', 'true')
    expect(button).not.toBeDisabled()
    expect(button).toHaveAccessibleDescription('Pipeline is disabled')
    keyboardFocus()
    act(() => button.focus())
    expect(screen.getByTestId('tooltip').textContent).toBe('Pipeline is disabled')
    fireEvent.click(button)
    expect(onClick).not.toHaveBeenCalled()
    // A tap is how touch reads the reason: the bubble stays.
    expect(screen.getByTestId('tooltip')).toBeInTheDocument()
  })

  it('keeps a bubble opened by focus when the pointer crosses the button and leaves', () => {
    vi.useFakeTimers()
    try {
      render(
        <Tooltip text="Run now">
          <button aria-label="Run orders now">run</button>
        </Tooltip>,
      )
      const button = screen.getByRole('button', { name: 'Run orders now' })
      keyboardFocus()
      act(() => button.focus())
      fireEvent.mouseEnter(button.parentElement!)
      fireEvent.mouseLeave(button.parentElement!)
      act(() => {
        vi.advanceTimersByTime(500)
      })
      expect(screen.getByTestId('tooltip')).toBeInTheDocument()
      act(() => button.blur())
      expect(screen.queryByTestId('tooltip')).toBeNull()
    } finally {
      vi.useRealTimers()
    }
  })

  it('puts the bubble away when its button is acted on', () => {
    // On touch the tap that opened a dialog also opened the bubble, which then sat above it.
    const onClick = vi.fn()
    render(
      <Tooltip text="Delete">
        <button aria-label="Delete orders" onClick={onClick}>
          x
        </button>
      </Tooltip>,
    )
    const button = screen.getByRole('button', { name: 'Delete orders' })
    fireEvent.mouseEnter(button.parentElement!)
    expect(screen.getByTestId('tooltip')).toBeInTheDocument()
    fireEvent.click(button)
    expect(onClick).toHaveBeenCalled()
    expect(screen.queryByTestId('tooltip')).toBeNull()
  })
})
