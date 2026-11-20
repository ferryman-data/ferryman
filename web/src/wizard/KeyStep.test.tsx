import { fireEvent, render, screen } from '@testing-library/react'
import { describe, expect, it, vi } from 'vitest'
import KeyStep from './KeyStep'

function setup(over: Partial<Parameters<typeof KeyStep>[0]> = {}) {
  const props = {
    columns: { id: 'integer', updated_at: 'timestamp' },
    primaryKey: [] as string[],
    primaryKeyLocked: false,
    onTogglePk: vi.fn(),
    copied: ['id', 'updated_at'],
    copyLocked: [] as string[],
    onToggleCopy: vi.fn(),
    everyColumn: true,
    ...over,
  }
  render(<KeyStep {...props} />)
  return props
}

describe('KeyStep', () => {
  // UX-18: Next stayed dim with nothing marking the primary key as required.
  it('marks the primary key as required', () => {
    setup()
    // The asterisk is hidden from assistive tech, and no one box can take `required`: said in words.
    expect(screen.getByText(/^Primary key/)).toHaveTextContent('Primary key — the dedup key * (required)')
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
    const boxes = screen.getAllByRole('checkbox', { name: /in primary key$/ }) as HTMLInputElement[]
    expect(boxes.map((b) => b.checked)).toEqual([true, false])
    expect(boxes.every((b) => b.disabled)).toBe(true)
    expect(screen.getByText(/taken from the source/i)).toBeInTheDocument()
    fireEvent.click(screen.getByText('updated_at'))
    expect(props.onTogglePk).not.toHaveBeenCalled()
  })

  it('copies every column until one is unticked, and says one added later is copied too', () => {
    const props = setup()
    expect(screen.getByRole('status')).toHaveTextContent(
      /Every column is copied, and any the source adds later/,
    )
    fireEvent.click(screen.getByRole('checkbox', { name: 'copy updated_at' }))
    expect(props.onToggleCopy).toHaveBeenCalledWith('updated_at')
    expect(props.onTogglePk).not.toHaveBeenCalled()
  })

  it('says how many are copied once one is left out', () => {
    setup({ copied: ['id'], everyColumn: false })
    expect(screen.getByRole('status')).toHaveTextContent(
      /1 of 2 columns are copied; one the source adds later isn't/,
    )
    expect((screen.getByRole('checkbox', { name: 'copy updated_at' }) as HTMLInputElement).checked).toBe(
      false,
    )
  })

  // A saved list can hold every column the source has now and still leave a later one out.
  it('says a later column is left out when the list names every column there is now', () => {
    setup({ everyColumn: false })
    expect(screen.getByRole('status')).toHaveTextContent(
      /2 of 2 columns are copied; one the source adds later isn't/,
    )
  })

  it('offers no Copy boxes where nothing can be left out', () => {
    setup({ copied: undefined })
    expect(screen.queryByRole('checkbox', { name: /^copy / })).toBeNull()
    expect(screen.queryByRole('status')).toBeNull()
    expect(screen.getAllByRole('checkbox', { name: /in primary key$/ })).toHaveLength(2)
  })

  it('keeps the key and the cursor copied', () => {
    const props = setup({ primaryKey: ['id'], copyLocked: ['id', 'updated_at'] })
    const id = screen.getByRole('checkbox', { name: 'copy id' }) as HTMLInputElement
    expect(id.checked && id.disabled).toBe(true)
    fireEvent.click(id)
    expect(props.onToggleCopy).not.toHaveBeenCalled()
  })
})
