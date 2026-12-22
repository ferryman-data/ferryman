import { afterEach, describe, expect, it, vi } from 'vitest'
import { act, fireEvent, render, screen } from '@testing-library/react'
import RefreshButton from './RefreshButton'

describe('RefreshButton', () => {
  it('names what it reads again, and is busy until that answers', async () => {
    let answer: () => void = () => {}
    const asked: number[] = []
    render(
      <RefreshButton
        what="pipelines"
        onRefresh={() => {
          asked.push(1)
          return new Promise<void>((resolve) => {
            answer = resolve
          })
        }}
      />,
    )
    const button = screen.getByRole('button', { name: 'Refresh pipelines' })
    fireEvent.click(button)
    expect(asked).toHaveLength(1)
    expect(button).toBeDisabled()
    expect(button).toHaveAttribute('aria-busy', 'true')
    await act(async () => answer())
    expect(button).toBeEnabled()
    expect(button).toHaveAttribute('aria-busy', 'false')
  })

  it('is ready again after a refresh that failed', async () => {
    render(<RefreshButton what="runs" onRefresh={() => Promise.reject(new Error('down')).catch(() => {})} />)
    const button = screen.getByRole('button', { name: 'Refresh runs' })
    await act(async () => fireEvent.click(button))
    expect(button).toBeEnabled()
  })

  // jsdom answers no media query (test/setup.ts), so the turn is asked for by name.
  const motion = (reduced: boolean) =>
    vi.stubGlobal('matchMedia', (query: string) => ({
      matches: reduced && query === '(prefers-reduced-motion: reduce)',
    }))
  afterEach(() => vi.unstubAllGlobals())

  it('turns its arrow once on a press, and shows the spinner only once the turn is over', () => {
    motion(false)
    const { container } = render(<RefreshButton what="runs" onRefresh={() => new Promise(() => {})} />)
    const button = screen.getByRole('button', { name: 'Refresh runs' })
    fireEvent.click(button)
    const turn = container.querySelector('.refresh-turn')
    expect(turn).not.toBeNull()
    expect(container.querySelector('.spinner')).toBeNull()
    expect(button).toHaveAttribute('aria-busy', 'true')
    act(() => void turn!.dispatchEvent(new Event('animationend')))
    expect(container.querySelector('.refresh-turn')).toBeNull()
    expect(container.querySelector('.spinner')).not.toBeNull()
  })

  it('turns for a read that returns nothing, and is never busy', () => {
    motion(false)
    const { container } = render(<RefreshButton what="orders" onRefresh={() => {}} />)
    const button = screen.getByRole('button', { name: 'Refresh orders' })
    fireEvent.click(button)
    expect(container.querySelector('.refresh-turn')).not.toBeNull()
    expect(button).toBeEnabled()
  })

  it('does not turn with reduced motion: the spinner shows at once', () => {
    motion(true)
    const { container } = render(<RefreshButton what="runs" onRefresh={() => new Promise(() => {})} />)
    fireEvent.click(screen.getByRole('button', { name: 'Refresh runs' }))
    expect(container.querySelector('.refresh-turn')).toBeNull()
    expect(container.querySelector('.spinner')).not.toBeNull()
  })
})
