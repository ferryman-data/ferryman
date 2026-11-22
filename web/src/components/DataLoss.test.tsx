import { render, screen } from '@testing-library/react'
import { describe, expect, it } from 'vitest'
import type { DataLoss } from '../api/client'
import { DataLossByTable } from './DataLoss'

const loss = (column: string, key = false): DataLoss => ({
  column,
  kind: 'FRACTION_CUT',
  from: 'timestamp(7)',
  to: 'timestamp(6)',
  key,
})

describe('DataLossByTable', () => {
  it("lists each table's columns under its name, and counts them all in its title", () => {
    render(
      <DataLossByTable
        tables={[
          { table: 'orders', losses: [loss('placed_at'), loss('paid_at')] },
          { table: 'events', losses: [loss('at')] },
        ]}
      >
        <p>accept</p>
      </DataLossByTable>,
    )
    expect(screen.getByText('3 columns in 2 tables will lose data at the destination')).toBeInTheDocument()
    expect(screen.getAllByRole('heading', { level: 3 }).map((h) => h.textContent)).toEqual([
      'orders',
      'events',
    ])
    expect(screen.getByText('paid_at')).toBeInTheDocument()
    expect(screen.getByText('accept')).toBeInTheDocument()
  })

  it('says one table in the singular', () => {
    render(
      <DataLossByTable tables={[{ table: 'orders', losses: [loss('placed_at')] }]}>
        <p>accept</p>
      </DataLossByTable>,
    )
    expect(screen.getByText('1 column in 1 table will lose data at the destination')).toBeInTheDocument()
  })
})
