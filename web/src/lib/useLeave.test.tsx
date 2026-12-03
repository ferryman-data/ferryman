import { act, render } from '@testing-library/react'
import { useRef, useState } from 'react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { leaving, leavingLifted, useLeave } from './useLeave'

// jsdom runs no animations, so here the browser's part is stood in for: one `*-out` animation on
// whatever is asked, which ends when the test says.
let end: () => void
const out = () => {
  const animation = Object.create(CSSAnimation.prototype) as CSSAnimation
  Object.defineProperties(animation, {
    animationName: { value: 'list-out' },
    finished: { value: new Promise<void>((done) => (end = () => done())) },
  })
  return [animation]
}

function List() {
  const [open, setOpen] = useState(true)
  const ref = useRef<HTMLUListElement>(null)
  useLeave(open, ref)
  return (
    <>
      <button onClick={() => setOpen(false)}>close</button>
      {open && (
        <ul ref={ref} id="list" data-testid="list">
          <li>
            <input name="pick" defaultValue="a" />
          </li>
        </ul>
      )}
    </>
  )
}

function Rows() {
  const [open, setOpen] = useState(true)
  return (
    <table>
      <tbody>
        <tr data-row="1" />
        {open && <tr className="detail" ref={leaving} />}
        <tr data-row="2" onClick={() => setOpen(false)} />
      </tbody>
    </table>
  )
}

function Toast() {
  const [open, setOpen] = useState(true)
  return (
    <div className="stack">
      {open && (
        <div
          className="toast"
          ref={leavingLifted}
          style={{ overflowY: 'auto' }}
          onClick={() => setOpen(false)}
        />
      )}
    </div>
  )
}

const settle = () => act(async () => void (await Promise.resolve()))

describe('useLeave', () => {
  beforeEach(() => {
    vi.stubGlobal('CSSAnimation', class {})
    Element.prototype.getAnimations = out
  })
  afterEach(() => {
    vi.unstubAllGlobals()
    // @ts-expect-error jsdom has none: the stand-in goes with the test
    delete Element.prototype.getAnimations
  })

  it('leaves a picture of what was hidden, which nothing can reach, and removes it when it has gone', async () => {
    const { getByText, container } = render(<List />)
    act(() => getByText('close').click())
    await settle()
    const picture = container.querySelector('ul.leaving') as HTMLElement
    expect(picture).not.toBeNull()
    expect(picture.inert).toBe(true)
    expect(picture.getAttribute('aria-hidden')).toBe('true')
    expect(picture.id).toBe('')
    expect(picture.hasAttribute('data-testid')).toBe(false)
    expect(picture.querySelector('input')!.hasAttribute('name')).toBe(false)
    end()
    await settle()
    expect(container.querySelector('.leaving')).toBeNull()
  })

  it('keeps the picture scrolled as the list was, though the list is out of the page by then', async () => {
    const { getByText, container } = render(<List />)
    const list = container.querySelector('ul') as HTMLElement
    // jsdom lays nothing out: an element's scroll is what the test says, and nothing once it is out.
    const set = vi.fn()
    Object.defineProperty(list, 'scrollTop', { get: () => (list.isConnected ? 64 : 0) })
    const scrollTop = Object.getOwnPropertyDescriptor(Element.prototype, 'scrollTop')!
    Object.defineProperty(Element.prototype, 'scrollTop', { ...scrollTop, set })
    try {
      list.dispatchEvent(new Event('scroll'))
      act(() => getByText('close').click())
      await settle()
      expect(container.querySelector('ul.leaving')).not.toBeNull()
      expect(set).toHaveBeenCalledWith(64)
    } finally {
      Object.defineProperty(Element.prototype, 'scrollTop', scrollTop)
    }
  })

  it('puts the picture of a row where the row was', async () => {
    const { container } = render(<Rows />)
    act(() => (container.querySelector('[data-row="2"]') as HTMLElement).click())
    await settle()
    const rows = [...container.querySelectorAll('tr')].map((r) => r.className || r.dataset.row)
    expect(rows).toEqual(['1', 'detail leaving', '2'])
  })

  it('lifts the picture of a toast onto the page as it was drawn: its place, its size and its scroll', async () => {
    const { container } = render(<Toast />)
    const toast = container.querySelector('.toast') as HTMLElement
    toast.getBoundingClientRect = () => ({ left: 10, top: 20, width: 300, height: 120 }) as DOMRect
    act(() => toast.click())
    await settle()
    const picture = document.body.querySelector(':scope > .toast.leaving') as HTMLElement
    expect(picture.style.cssText).toContain('left: 10px')
    expect(picture.style.top).toBe('20px')
    expect(picture.style.width).toBe('300px')
    // Out of the stack that limited it, it keeps the height it had and still scrolls inside it.
    expect(picture.style.height).toBe('120px')
    expect(picture.style.overflowY).toBe('auto')
    end()
    await settle()
    expect(document.body.querySelector('.leaving')).toBeNull()
  })

  it('leaves nothing with reduced motion', async () => {
    vi.stubGlobal('matchMedia', (query: string) => ({ matches: query.includes('reduce') }))
    const { getByText, container } = render(<List />)
    act(() => getByText('close').click())
    await settle()
    expect(container.querySelector('.leaving')).toBeNull()
  })

  it('leaves nothing where the browser runs no animations', async () => {
    // @ts-expect-error as jsdom is
    delete Element.prototype.getAnimations
    const { getByText, container } = render(<List />)
    act(() => getByText('close').click())
    await settle()
    expect(container.querySelector('.leaving')).toBeNull()
  })
})
