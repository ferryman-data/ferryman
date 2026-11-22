import { fireEvent, render, screen } from '@testing-library/react'
import { describe, expect, it, vi } from 'vitest'
import BehaviorStep from './BehaviorStep'
import { withheldText } from './matrix'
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
  type_change_policies: [
    { value: 'STOP', description: 'stop' },
    { value: 'REBUILD', description: 'rebuild' },
  ],
} as CatalogOptions

function setup(over: Partial<Parameters<typeof BehaviorStep>[0]> = {}) {
  const props = {
    options,
    readStrategy: 'FULL_LOAD',
    writeMode: 'MERGE',
    deleteStrategy: 'IGNORE',
    typeChange: 'STOP',
    cursorColumn: '',
    cursorColumns: ['id', 'updated_at'],
    readReason: () => null,
    writeReason: () => null,
    deleteReason: () => null,
    onRead: vi.fn(),
    onWrite: vi.fn(),
    onDelete: vi.fn(),
    onTypeChange: vi.fn(),
    onCursor: vi.fn(),
    maxRowsPerRun: null as number | null,
    onMaxRowsPerRun: vi.fn(),
    lineage: [] as string[],
    onLineage: vi.fn(),
    ...over,
  }
  render(<BehaviorStep {...props} />)
  return props
}

const offered = (group: string) =>
  [...document.querySelectorAll<HTMLInputElement>('.option-card input')]
    .filter((i) => i.name === group)
    .map((i) => i.closest('label')?.querySelector('.t')?.textContent)

describe('BehaviorStep lineage columns', () => {
  it('offers each lineage column as its own switch, off by default, and keeps one order', () => {
    const props = setup({ lineage: ['first_seen_at'] })
    const run = screen.getByRole('switch', { name: 'Run that wrote each row' })
    const seen = screen.getByRole('switch', { name: 'When each row first arrived' })
    expect(run).not.toBeChecked()
    expect(seen).toBeChecked()
    expect(run).toHaveAccessibleDescription(/Adds _run_id/)
    fireEvent.click(run)
    expect(props.onLineage).toHaveBeenLastCalledWith(['run_id', 'first_seen_at'])
    fireEvent.click(seen)
    expect(props.onLineage).toHaveBeenLastCalledWith([])
  })

  it('says on an existing pipeline what turning one on or off does to the rows there', () => {
    setup({ existing: true })
    expect(screen.getByRole('group', { name: 'Lineage columns' })).toHaveAccessibleDescription(
      /Rows already in the table have no value in a column turned on now/,
    )
  })
})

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

  it('never renders a disabled card — invalid options are absent, not grayed', () => {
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
      cursorColumns: ['_file_modified_at'],
    })
    fireEvent.click(screen.getByRole('combobox'))
    expect(screen.getAllByRole('option').map((o) => o.textContent)).toEqual(['_file_modified_at'])
  })

  // UX-18: Next stayed dim with nothing marking the cursor (or the primary key) as required.
  it('marks the cursor as required', () => {
    setup({ readStrategy: 'INCREMENTAL' })
    expect(screen.getByText(/^Cursor column/)).toHaveTextContent('Cursor column *')
    // The asterisk is hidden from assistive tech: the control says it.
    expect(screen.getByRole('combobox', { name: 'Cursor column' })).toBeRequired()
  })

  // UX-19: CDC was offered with nothing about what the source database must provide.
  it('lists the source prerequisites while CDC is picked', () => {
    const cdcPrerequisites = ['wal_level = logical', 'A REPLICATION user']
    setup({ readStrategy: 'CDC', cdcPrerequisites })
    const note = screen.getByRole('note')
    expect(note).toHaveTextContent('CDC needs')
    expect([...note.querySelectorAll('li')].map((l) => l.textContent)).toEqual(cdcPrerequisites)
  })

  it('lists them under its own name while CHANGE_TRACKING is picked', () => {
    const cdcPrerequisites = ['Change tracking on for the database: ALTER DATABASE [database] …']
    setup({ readStrategy: 'CHANGE_TRACKING', cdcPrerequisites })
    const note = screen.getByRole('note')
    expect(note).toHaveTextContent('CHANGE_TRACKING needs, on the source:')
    expect([...note.querySelectorAll('li')].map((l) => l.textContent)).toEqual(cdcPrerequisites)
  })

  it('shows no prerequisites for other strategies', () => {
    setup({ readStrategy: 'FULL_LOAD', cdcPrerequisites: ['wal_level = logical'] })
    expect(screen.queryByRole('note')).toBeNull()
  })
})

describe('BehaviorStep type changes', () => {
  it('offers both type-change policies under their own heading and reports the pick', () => {
    const props = setup()
    expect(screen.getByText("If a column's type changes")).toBeInTheDocument()
    expect(offered('type-change')).toEqual(['STOP', 'REBUILD'])
    fireEvent.click(screen.getByText('REBUILD'))
    expect(props.onTypeChange).toHaveBeenCalledWith('REBUILD')
  })
})

describe('BehaviorStep rows per run', () => {
  const field = () => screen.queryByRole('spinbutton', { name: 'Rows per run' }) as HTMLInputElement | null

  it('is offered for an INCREMENTAL read only', () => {
    setup({ readStrategy: 'FULL_LOAD' })
    expect(field()).toBeNull()
  })

  it('reports a whole number, and empty as no cap', () => {
    const p = setup({ readStrategy: 'INCREMENTAL', maxRowsPerRun: 500 })
    expect(field()!.value).toBe('500')
    fireEvent.change(field()!, { target: { value: '1000000' } })
    expect(p.onMaxRowsPerRun).toHaveBeenLastCalledWith(1000000)
    fireEvent.change(field()!, { target: { value: '' } })
    expect(p.onMaxRowsPerRun).toHaveBeenLastCalledWith(null)
  })

  it.each(['0', '2.5', '-3', String(2 ** 31)])('does not apply %s, and says so on blur', (value) => {
    const p = setup({ readStrategy: 'INCREMENTAL' })
    fireEvent.change(field()!, { target: { value } })
    expect(p.onMaxRowsPerRun).not.toHaveBeenCalled()
    expect(screen.queryByRole('alert')).toBeNull()
    fireEvent.blur(field()!)
    expect(screen.getByRole('alert')).toHaveTextContent("this value isn't applied")
    fireEvent.change(field()!, { target: { value: '10' } })
    expect(screen.queryByRole('alert')).toBeNull()
  })

  it.each(['0', String(2 ** 31)])(
    'tells the wizard at once that %s is not a cap, and when it is one again',
    (value) => {
      // The cap in the wizard's state stayed the earlier one while the field showed this, and
      // Next went on with it (#310).
      const onRowCapInvalid = vi.fn()
      setup({ readStrategy: 'INCREMENTAL', maxRowsPerRun: 1000, onRowCapInvalid })
      fireEvent.change(field()!, { target: { value } })
      expect(onRowCapInvalid).toHaveBeenLastCalledWith(true)
      fireEvent.change(field()!, { target: { value: '10' } })
      expect(onRowCapInvalid).toHaveBeenLastCalledWith(false)
    },
  )

  it('writes the limit the same way in every locale', () => {
    setup({ readStrategy: 'INCREMENTAL' })
    fireEvent.change(field()!, { target: { value: '0' } })
    fireEvent.blur(field()!)
    expect(screen.getByRole('alert')).toHaveTextContent('2,147,483,647')
  })
})

describe('BehaviorStep groups', () => {
  it.each(['Read strategy', 'Write mode', 'Delete handling', "If a column's type changes"])(
    'names the radios of "%s" with their question',
    (name) => {
      // A radio was announced as "MERGE, 1 of 2" with no word for which question it answered (#310).
      setup()
      const group = screen.getByRole('group', { name })
      expect(group.querySelectorAll('input[type=radio]').length).toBeGreaterThan(0)
    },
  )

  it('says which options are not offered, and why', () => {
    // Hidden options are the rule; that they are hidden, and why, was said nowhere (#311).
    setup({
      readReason: (v) => (v === 'INCREMENTAL' ? "this table can't be read incrementally" : null),
      writeReason: (v) => (v === 'APPEND' ? "destination doesn't support APPEND" : null),
    })
    const read = screen.getByRole('group', { name: 'Read strategy' })
    // The option is named once; a reason that names it too is reworded.
    expect(read).toHaveTextContent("Not offered here: INCREMENTAL: this table can't be read incrementally.")
    expect(screen.getByRole('group', { name: 'Write mode' })).toHaveTextContent(
      "Not offered here: APPEND: the destination doesn't support it.",
    )
    expect(screen.getByRole('group', { name: 'Delete handling' })).not.toHaveTextContent('Not offered')
    expect(offered('read')).toEqual(['FULL_LOAD'])
  })
})

describe('withheldText', () => {
  it('names a hidden option once, whatever its reason says', () => {
    expect(withheldText('REPLACE', 'REPLACE requires read strategy FULL_LOAD')).toBe(
      'REPLACE needs read strategy FULL_LOAD.',
    )
    expect(
      withheldText('HARD_DELETE', 'HARD_DELETE requires read strategy FULL_LOAD or CDC or CHANGE_TRACKING'),
    ).toBe('HARD_DELETE needs read strategy FULL_LOAD, CDC or CHANGE_TRACKING.')
    expect(withheldText('CHANGE_TRACKING', "source doesn't support CHANGE_TRACKING")).toBe(
      "CHANGE_TRACKING: the source doesn't support it.",
    )
    expect(withheldText('CDC', 'this table has no change feed to read')).toBe(
      'CDC: this table has no change feed to read.',
    )
  })
})

describe('BehaviorStep cursor for several tables', () => {
  const cursorBox = () =>
    [...document.querySelectorAll('label')]
      .find((l) => l.textContent?.startsWith('Cursor column'))
      ?.querySelector('button[role=combobox]') as HTMLButtonElement

  it('labels a cursor choice when given a label, else by its name', () => {
    setup({
      readStrategy: 'INCREMENTAL',
      cursorColumns: ['updated_at', 'id'],
      cursorLabels: { updated_at: 'updated_at: 31 of 40 tables' },
    })
    fireEvent.click(cursorBox())
    expect([...document.querySelectorAll('[role=option]')].map((o) => o.textContent)).toEqual([
      'updated_at: 31 of 40 tables',
      'id',
    ])
  })

  it('says its choices are still being read', () => {
    setup({ readStrategy: 'INCREMENTAL', cursorLoading: 'Reading 12 of 40 tables…' })
    expect(cursorBox()).toBeDisabled()
    expect(cursorBox()).toHaveTextContent('Reading 12 of 40 tables…')
  })
})
