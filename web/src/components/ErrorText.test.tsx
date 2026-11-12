import { render, screen } from '@testing-library/react'
import { afterEach, describe, expect, it, vi } from 'vitest'
import ErrorText from './ErrorText'
import PageState from './PageState'
import { MemoryRouter } from 'react-router-dom'

describe('ErrorText', () => {
  const scrollIntoView = vi.fn()
  afterEach(() => {
    scrollIntoView.mockClear()
    delete (HTMLElement.prototype as { scrollIntoView?: unknown }).scrollIntoView
  })

  it('is an alert, and comes into view when it appears and when its reason changes', () => {
    // #276: a failed save's reason was a plain paragraph above the form's first field: unheard,
    // and off screen from the Save button at the bottom.
    HTMLElement.prototype.scrollIntoView = scrollIntoView
    const { rerender } = render(<ErrorText>A connection named dw already exists</ErrorText>)

    expect(screen.getByRole('alert').textContent).toBe('A connection named dw already exists')
    expect(scrollIntoView).toHaveBeenCalledWith({ block: 'nearest' })

    rerender(<ErrorText>A connection named dw already exists</ErrorText>)
    expect(scrollIntoView).toHaveBeenCalledTimes(1)
    rerender(<ErrorText>The host is required</ErrorText>)
    expect(scrollIntoView).toHaveBeenCalledTimes(2)
  })

  it('announces a page that could not load', () => {
    render(
      <MemoryRouter>
        <PageState section={{ label: 'Connections', to: '/connections' }} error="Connection not found" />
      </MemoryRouter>,
    )
    expect(screen.getByRole('alert').textContent).toBe('Connection not found')
  })
})
