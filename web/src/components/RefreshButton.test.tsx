import { describe, expect, it } from 'vitest'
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
})
