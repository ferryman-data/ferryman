import { fireEvent, render, screen } from '@testing-library/react'
import { describe, expect, it, vi } from 'vitest'
import KeyStep from './KeyStep'

function setup(over: Partial<Parameters<typeof KeyStep>[0]> = {}) {
  const props = {
    columns: { id: 'integer', updated_at: 'timestamp' },
    primaryKey: [] as string[],
    primaryKeyLocked: false,
    onTogglePk: vi.fn(),
    ...over,
  }
  render(<KeyStep {...props} />)
  return props
}

describe('KeyStep', () => {
  // UX-18: Next stayed dim with nothing marking the primary key as required.
  it('marks the primary key as required', () => {
    setup()
    const tags = [...document.querySelectorAll('.req')].map((t) => t.parentElement?.textContent)
    expect(tags).toEqual([expect.stringMatching(/^Primary key/)])
  })

  it('lists every column with its type', () => {
    setup()
    expect(screen.getByText('updated_at')).toBeInTheDocument()
    expect(screen.getByText('timestamp')).toBeInTheDocument()
  })

  it('lets the user pick the key when the source has none', () => {
    const props = setup()
    fireEvent.click(screen.getByRole('checkbox', { name: 'use id in primary key' }))
    expect(props.onTogglePk).toHaveBeenCalledWith('id')
    expect(screen.queryByText(/taken from the source/i)).toBeNull()
  })

  it("shows the source's key as fixed and says where it came from", () => {
    const props = setup({ primaryKey: ['id'], primaryKeyLocked: true })
    const boxes = screen.getAllByRole('checkbox') as HTMLInputElement[]
    expect(boxes.map((b) => b.checked)).toEqual([true, false])
    expect(boxes.every((b) => b.disabled)).toBe(true)
    expect(screen.getByText(/taken from the source/i)).toBeInTheDocument()
    fireEvent.click(screen.getByText('updated_at'))
    expect(props.onTogglePk).not.toHaveBeenCalled()
  })
})
