import { fireEvent, render, screen } from '@testing-library/react'
import { describe, expect, it, vi } from 'vitest'
import ColumnTable from './ColumnTable'

const columns = { id: 'integer', email: 'character varying(255)' }

describe('ColumnTable', () => {
  it('renders one row per column with its type', () => {
    render(<ColumnTable columns={columns} />)
    expect(screen.getByText('id')).toBeInTheDocument()
    expect(screen.getByText('character varying(255)')).toBeInTheDocument()
    expect(screen.queryByRole('checkbox')).not.toBeInTheDocument()
  })

  it('scrolls the table inside its own wrapper', () => {
    // UX-17: without a wrapper a wide table scrolled the whole content pane sideways at 375px.
    render(<ColumnTable columns={columns} />)
    expect(document.querySelector('table.grid')?.parentElement).toHaveClass('table-scroll')
  })

  it('renders nothing for an empty schema', () => {
    const { container } = render(<ColumnTable columns={{}} />)
    expect(container.firstChild).toBeNull()
  })

  it('selectable mode toggles via checkbox and row click', () => {
    const onToggle = vi.fn()
    render(<ColumnTable columns={columns} selectable selected={['id']} onToggle={onToggle} />)
    expect(screen.getByRole('checkbox', { name: 'use id in primary key' })).toBeChecked()
    fireEvent.click(screen.getByRole('checkbox', { name: 'use email in primary key' }))
    expect(onToggle).toHaveBeenCalledWith('email')
    fireEvent.click(screen.getByText('id'))
    expect(onToggle).toHaveBeenCalledWith('id')
  })

  it('a locked selection shows the columns ticked and cannot be changed', () => {
    const onToggle = vi.fn()
    render(
      <ColumnTable
        columns={{ id: 'integer', name: 'text' }}
        selectable
        locked
        selected={['id']}
        onToggle={onToggle}
      />,
    )
    const boxes = screen.getAllByRole('checkbox') as HTMLInputElement[]
    expect(boxes.map((b) => b.checked)).toEqual([true, false])
    expect(boxes.every((b) => b.disabled)).toBe(true)

    fireEvent.click(screen.getByText('name'))
    fireEvent.click(boxes[1])
    expect(onToggle).not.toHaveBeenCalled()
  })
})
