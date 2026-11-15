import { act, render, screen } from '@testing-library/react'
import { describe, expect, it } from 'vitest'
import { useSettled } from './settled'

function Probe({ active }: { active: boolean }) {
  return <output>{useSettled(active)}</output>
}

describe('useSettled', () => {
  it('changes when an animation ends anywhere on the page, only while active', () => {
    const { rerender } = render(<Probe active={false} />)
    act(() => void document.body.dispatchEvent(new Event('animationend', { bubbles: true })))
    expect(screen.getByRole('status')).toHaveTextContent('0')

    rerender(<Probe active />)
    act(() => void document.body.dispatchEvent(new Event('animationend', { bubbles: true })))
    expect(screen.getByRole('status')).toHaveTextContent('1')
  })
})
