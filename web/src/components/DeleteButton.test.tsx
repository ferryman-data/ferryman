import { fireEvent, render, screen } from '@testing-library/react'
import { describe, expect, it, vi } from 'vitest'
import DeleteButton from './DeleteButton'

describe('DeleteButton', () => {
  it('is an icon button named after the row it deletes', () => {
    const onClick = vi.fn()
    render(<DeleteButton label="Delete orders" title="Delete pipeline" onClick={onClick} />)
    const button = screen.getByRole('button', { name: 'Delete orders' })
    expect(button).toHaveClass('btn-icon', 'danger')
    expect(button).toHaveAttribute('type', 'button')
    expect(button).not.toHaveAttribute('title')
    expect(button).toHaveAccessibleDescription('Delete pipeline')
    expect(button.querySelector('svg')).not.toBeNull()
    fireEvent.click(button)
    expect(onClick).toHaveBeenCalled()
  })

  it('can be disabled', () => {
    render(<DeleteButton label="Delete orders" title="Delete pipeline" disabled onClick={() => {}} />)
    expect(screen.getByRole('button', { name: 'Delete orders' })).toBeDisabled()
  })
})
