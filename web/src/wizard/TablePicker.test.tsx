import { fireEvent, render, screen } from '@testing-library/react'
import { useState } from 'react'
import { describe, expect, it, vi } from 'vitest'
import TablePicker from './TablePicker'

const TABLES = ['customers', 'order_items', 'orders', 'regions']

type Props = React.ComponentProps<typeof TablePicker>

// The picker is controlled: this holds its selection as the wizard does.
function Harness({
  initial = [],
  seen,
  ...rest
}: Partial<Props> & { initial?: string[]; seen?: Props['onChange'] }) {
  const [selected, setSelected] = useState(initial)
  return (
    <TablePicker
      tables={TABLES}
      error={null}
      taken={{}}
      max={200}
      where="schema"
      {...rest}
      selected={selected}
      onChange={(next) => {
        seen?.(next)
        setSelected(next)
      }}
    />
  )
}

const box = (name: string | RegExp) => screen.getByRole('checkbox', { name })
const filter = () => screen.getByRole('searchbox', { name: 'Table name contains' })

describe('TablePicker', () => {
  it('ticks and unticks a table', () => {
    const seen = vi.fn()
    render(<Harness seen={seen} />)
    fireEvent.click(box('orders'))
    expect(seen).toHaveBeenLastCalledWith(['orders'])
    fireEvent.click(box('regions'))
    expect(seen).toHaveBeenLastCalledWith(['orders', 'regions'])
    fireEvent.click(box('orders'))
    expect(seen).toHaveBeenLastCalledWith(['regions'])
  })

  it('is a group named Tables', () => {
    render(<Harness />)
    expect(screen.getByRole('group', { name: /^Tables/ })).toBeInTheDocument()
  })

  it('lists a table that has a pipeline, disabled, with whose it is', () => {
    render(<Harness taken={{ customers: { id: 'p1', name: 'customers → dwh' } }} />)
    expect(box(/^customers/)).toBeDisabled()
    expect(screen.getByText('Pipeline already configured: customers → dwh')).toBeInTheDocument()
  })

  it('selects all the tables the filter shows, and keeps the ones it hides', () => {
    const seen = vi.fn()
    render(<Harness initial={['regions']} seen={seen} />)
    fireEvent.change(filter(), { target: { value: 'ord' } })
    expect(screen.getAllByRole('checkbox').map((c) => c.closest('label')?.textContent)).toEqual([
      'Select all 2 shown',
      'order_items',
      'orders',
    ])
    fireEvent.click(box('Select all 2 shown'))
    expect(seen).toHaveBeenLastCalledWith(['regions', 'order_items', 'orders'])
    expect(screen.getByRole('status')).toHaveTextContent('3 selected, 1 not shown')
  })

  it('unticks all the tables shown when they are all ticked', () => {
    const seen = vi.fn()
    render(<Harness initial={['regions', 'orders', 'order_items']} seen={seen} />)
    fireEvent.change(filter(), { target: { value: 'ord' } })
    expect(box('Select all 2 shown')).toBeChecked()
    fireEvent.click(box('Select all 2 shown'))
    expect(seen).toHaveBeenLastCalledWith(['regions'])
  })

  it('marks select all as partly ticked', () => {
    render(<Harness initial={['orders']} />)
    expect((box('Select all 4 shown') as HTMLInputElement).indeterminate).toBe(true)
  })

  it('never counts a table with a pipeline among those select all takes', () => {
    const seen = vi.fn()
    render(<Harness taken={{ customers: { id: 'p1', name: 'x' } }} seen={seen} />)
    fireEvent.click(box('Select all 3 shown'))
    expect(seen).toHaveBeenLastCalledWith(['order_items', 'orders', 'regions'])
  })

  it('takes no more tables than fit, and says the limit', () => {
    const seen = vi.fn()
    render(<Harness initial={['regions']} max={2} seen={seen} />)
    fireEvent.click(box('Select all 4 shown'))
    expect(seen).toHaveBeenLastCalledWith(['regions', 'customers'])
    expect(screen.getByText('Up to 2 tables at a time.')).toBeInTheDocument()
    expect(box('orders')).toBeDisabled()
    expect(box('regions')).toBeEnabled()
  })

  it('shows a skeleton until the tables are listed', () => {
    render(<Harness tables={null} />)
    expect(screen.queryByRole('checkbox')).toBeNull()
    expect(screen.getByText('Loading tables…')).toBeInTheDocument()
  })

  it('says a schema has nothing to read', () => {
    render(<Harness tables={[]} />)
    expect(screen.getByText('Nothing to read in this schema.')).toBeInTheDocument()
    expect(screen.queryByRole('checkbox')).toBeNull()
  })

  it('shows neither a skeleton nor an empty line when the list failed', () => {
    render(<Harness tables={null} error="boom" />)
    expect(screen.queryByText('Loading tables…')).toBeNull()
    expect(screen.queryByText(/Nothing to read/)).toBeNull()
  })

  it('says when the filter leaves nothing', () => {
    render(<Harness />)
    fireEvent.change(filter(), { target: { value: 'zzz' } })
    expect(screen.getByText('No table name contains “zzz”.')).toBeInTheDocument()
  })
})
