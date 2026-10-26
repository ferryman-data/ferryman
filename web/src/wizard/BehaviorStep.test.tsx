import { fireEvent, render, screen } from '@testing-library/react'
import { describe, expect, it, vi } from 'vitest'
import BehaviorStep from './BehaviorStep'
import type { CatalogOptions } from '../api/client'

const options = {
  read_strategies: [
    { value: 'FULL_LOAD', description: 'whole table' },
    { value: 'INCREMENTAL', description: 'past a cursor' },
  ],
  write_modes: [
    { value: 'APPEND', description: 'insert only' },
    { value: 'MERGE', description: 'upsert' },
  ],
  delete_strategies: [
    { value: 'HARD_DELETE', description: 'remove' },
    { value: 'IGNORE', description: 'keep' },
  ],
} as CatalogOptions

function setup(over: Partial<Parameters<typeof BehaviorStep>[0]> = {}) {
  const props = {
    options,
    readStrategy: 'FULL_LOAD',
    writeMode: 'MERGE',
    deleteStrategy: 'IGNORE',
    cursorColumn: '',
    cursorColumns: ['id', 'updated_at'],
    columns: { id: 'integer', updated_at: 'timestamp' },
    primaryKey: [] as string[],
    readReason: () => null,
    writeReason: () => null,
    deleteReason: () => null,
    onRead: vi.fn(),
    onWrite: vi.fn(),
    onDelete: vi.fn(),
    onCursor: vi.fn(),
    onTogglePk: vi.fn(),
    primaryKeyLocked: false,
    ...over,
  }
  render(<BehaviorStep {...props} />)
  return props
}

const offered = (group: string) =>
  [...document.querySelectorAll<HTMLInputElement>('.option-card input')]
    .filter((i) => i.name === group)
    .map((i) => i.closest('label')?.querySelector('.t')?.textContent)

describe('BehaviorStep option filtering', () => {
  it('offers every option when nothing is disallowed', () => {
    setup()
    expect(offered('read')).toEqual(['FULL_LOAD', 'INCREMENTAL'])
    expect(offered('write')).toEqual(['APPEND', 'MERGE'])
    expect(offered('delete')).toEqual(['HARD_DELETE', 'IGNORE'])
  })

  it('omits an option whose reason function returns a string', () => {
    setup({ writeReason: (v: string) => (v === 'APPEND' ? 'nope' : null) })
    expect(offered('write')).toEqual(['MERGE'])
  })

  it('never renders a disabled card — invalid options are absent, not greyed', () => {
    setup({ deleteReason: (v: string) => (v === 'HARD_DELETE' ? 'needs FULL_LOAD' : null) })
    expect(screen.queryByText('needs FULL_LOAD')).toBeNull()
    expect(document.querySelectorAll('.option-card input[disabled]').length).toBe(0)
  })

  it('explains itself when a section has nothing left to offer', () => {
    setup({ deleteReason: () => 'nothing works' })
    expect(offered('delete')).toEqual([])
    expect(screen.getByText('No option here works with the choices above.')).toBeInTheDocument()
  })
})

describe('BehaviorStep interaction', () => {
  it('marks the selected option and reports a change', () => {
    const p = setup()
    const merge = document.querySelector<HTMLInputElement>('.option-card input[name=write]:checked')
    expect(merge?.closest('label')?.querySelector('.t')?.textContent).toBe('MERGE')

    fireEvent.click(screen.getByText('APPEND'))
    expect(p.onWrite).toHaveBeenCalledWith('APPEND')
  })

  it('does not ask for a cursor column outside INCREMENTAL', () => {
    setup()
    expect(screen.queryByText('Cursor column')).toBeNull()
  })

  it('shows the cursor picker for INCREMENTAL', () => {
    setup({ readStrategy: 'INCREMENTAL' })
    expect(screen.getByText('Cursor column')).toBeInTheDocument()
  })

  // A folder of files is read again by when each file changed, so that is the only cursor.
  it('offers only the cursor columns it is given', () => {
    setup({
      readStrategy: 'INCREMENTAL',
      columns: { id: 'text', _file_modified_at: 'timestamp with time zone' },
      cursorColumns: ['_file_modified_at'],
    })
    fireEvent.click(screen.getByRole('combobox'))
    expect(screen.getAllByRole('option').map((o) => o.textContent)).toEqual(['_file_modified_at'])
  })

  // UX-18: Next stayed dim with nothing marking the primary key (or the cursor) as required.
  it('marks the primary key and the cursor as required', () => {
    setup({ readStrategy: 'INCREMENTAL' })
    const tags = [...document.querySelectorAll('.req')].map((t) => t.parentElement?.textContent)
    expect(tags).toEqual([expect.stringMatching(/^Cursor column/), expect.stringMatching(/^Primary key/)])
    expect(screen.getAllByText('Required')).toHaveLength(2)
  })

  // UX-19: CDC was offered with nothing about what the source database must provide.
  it('lists the source prerequisites while CDC is picked', () => {
    const cdcPrerequisites = ['wal_level = logical', 'A REPLICATION user']
    setup({ readStrategy: 'CDC', cdcPrerequisites })
    const note = screen.getByRole('note')
    expect(note).toHaveTextContent('CDC needs')
    expect([...note.querySelectorAll('li')].map((l) => l.textContent)).toEqual(cdcPrerequisites)
  })

  it('shows no prerequisites for other strategies', () => {
    setup({ readStrategy: 'FULL_LOAD', cdcPrerequisites: ['wal_level = logical'] })
    expect(screen.queryByRole('note')).toBeNull()
  })

  it('reports primary key toggles', () => {
    const p = setup()
    fireEvent.click(document.querySelector('table input[type=checkbox]') as HTMLElement)
    expect(p.onTogglePk).toHaveBeenCalledWith('id')
  })
})

describe('BehaviorStep primary key', () => {
  it('lets the user pick the key when the source has none', () => {
    const props = setup({ primaryKey: [] })
    fireEvent.click(screen.getAllByRole('checkbox')[0])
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
