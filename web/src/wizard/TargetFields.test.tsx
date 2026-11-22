import { act, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { describe, expect, it, vi } from 'vitest'
import type { TargetSchema } from '../api/client'
import TargetFields from './TargetFields'
import { ToastProvider } from '../toast/ToastContext'
import { byteLength, type NameLimit } from '../lib/bytes'

const bytesLimit = (max: number): NameLimit => ({ max, unit: 'bytes', size: byteLength })

const schema: TargetSchema = {
  properties: {
    namespace: { type: 'string', title: 'Schema', examples: ['sales'], 'x-default-from': 'source.namespace' },
    table: { type: 'string', title: 'Table', examples: ['orders'], 'x-default-from': 'source.stream' },
  },
}

function setup(over: Partial<React.ComponentProps<typeof TargetFields>> = {}) {
  const props = {
    schema,
    namespaceLabel: 'Schema',
    namespace: 'sales',
    namespaceLocked: false,
    nameLimit: null as NameLimit | null,
    namespaces: ['public', 'sales'],
    creatable: true,
    table: 'orders',
    takenBy: null as string | null,
    missing: false,
    creating: false,
    createError: null as string | null,
    onNamespace: vi.fn(),
    onTable: vi.fn(),
    destinationName: 'pg-dst',
    onCreateNamespace: vi.fn(async () => true),
    options: {} as Record<string, string>,
    onOption: vi.fn(),
    ...over,
  }
  render(
    <ToastProvider>
      <TargetFields {...props} />
    </ToastProvider>,
  )
  return props
}

const trigger = (text: string) =>
  [...document.querySelectorAll('label')]
    .find((l) => l.textContent?.startsWith(text))
    ?.querySelector('button[role=combobox]') as HTMLButtonElement | undefined

const options = () => [...document.querySelectorAll<HTMLElement>('[role=option]')].map((o) => o.textContent)

describe('TargetFields', () => {
  it("offers the destination's own choices, with their help, and says which is chosen", () => {
    const props = setup({
      schema: {
        properties: {
          names: {
            type: 'string',
            title: 'Names',
            enum: ['upper_snake', 'as_source'],
            'x-enum-titles': { upper_snake: 'Upper snake case', as_source: 'As in the source' },
            description: 'How the names are written.',
          },
          ...schema.properties,
        },
      },
      options: { names: 'upper_snake' },
    })
    const group = screen.getByRole('group', { name: 'Names' })
    expect(group).toHaveAccessibleDescription('How the names are written.')
    expect(screen.getByLabelText('Upper snake case')).toBeChecked()
    fireEvent.click(screen.getByLabelText('As in the source'))
    expect(props.onOption).toHaveBeenCalledWith('names', 'as_source')
  })

  it('shows the fields the destination declares, in its order, with its titles', () => {
    setup()
    const labels = [...document.querySelectorAll('label')].map((l) => l.textContent ?? '')
    expect(labels[0]).toMatch(/^Schema/)
    expect(labels[1]).toMatch(/^Table/)
  })

  it('shows the current schema and table', () => {
    setup()
    expect(trigger('Schema')?.textContent).toContain('sales')
    expect((screen.getByLabelText('Table') as HTMLInputElement).value).toBe('orders')
  })

  it("uses the destination's example as the table placeholder", () => {
    setup({ table: '' })
    expect((screen.getByLabelText('Table') as HTMLInputElement).placeholder).toBe('orders')
  })

  it('reports an edited table', () => {
    const props = setup()
    fireEvent.change(screen.getByLabelText('Table'), { target: { value: 'orders_copy' } })
    expect(props.onTable).toHaveBeenCalledWith('orders_copy')
  })

  it('offers the destination schemas and an option to create one', () => {
    setup()
    fireEvent.click(trigger('Schema') as HTMLElement)
    expect(options()).toEqual(['public', 'sales', 'Create a schema…'])
  })

  it('offers no create option when the destination cannot create one', () => {
    setup({ creatable: false })
    fireEvent.click(trigger('Schema') as HTMLElement)
    expect(options()).toEqual(['public', 'sales'])
  })

  it('reports the schema chosen', () => {
    const props = setup()
    fireEvent.click(trigger('Schema') as HTMLElement)
    fireEvent.click(
      [...document.querySelectorAll<HTMLElement>('[role=option]')].find(
        (o) => o.textContent === 'public',
      ) as HTMLElement,
    )
    expect(props.onNamespace).toHaveBeenCalledWith('public')
  })

  it('locks the schema a connection sets', () => {
    setup({ namespaceLocked: true, namespaces: null })
    expect(trigger('Schema')?.disabled).toBe(true)
    expect(trigger('Schema')?.textContent).toContain('sales')
  })

  it('asks for a name to create, and creates it', async () => {
    const props = setup()
    fireEvent.click(trigger('Schema') as HTMLElement)
    fireEvent.click(
      [...document.querySelectorAll<HTMLElement>('[role=option]')].find(
        (o) => o.textContent === 'Create a schema…',
      ) as HTMLElement,
    )

    const name = (await screen.findByLabelText('New schema name')) as HTMLInputElement
    const create = screen.getByRole('button', { name: 'Create schema' }) as HTMLButtonElement
    expect(create.disabled).toBe(true)
    fireEvent.change(name, { target: { value: 'warehouse' } })
    expect(create.disabled).toBe(false)
    fireEvent.click(create)

    expect(props.onCreateNamespace).toHaveBeenCalledWith('warehouse')
  })

  // Inside the wizard's form, Enter here created nothing and submitted the step instead.
  it('creates it on Enter in the name field, and only with a name', async () => {
    const props = setup()
    fireEvent.click(trigger('Schema') as HTMLElement)
    fireEvent.click(await screen.findByRole('option', { name: 'Create a schema…' }))
    const name = screen.getByLabelText('New schema name')
    // Handled here (the default prevented), so the form around it is never submitted.
    expect(fireEvent.keyDown(name, { key: 'Enter' })).toBe(false)
    expect(props.onCreateNamespace).not.toHaveBeenCalled()
    fireEvent.change(name, { target: { value: 'warehouse' } })
    expect(fireEvent.keyDown(name, { key: 'Enter' })).toBe(false)
    expect(props.onCreateNamespace).toHaveBeenCalledWith('warehouse')
  })

  // Enter also confirms an input method's candidate: half a Japanese or Chinese name was created.
  it('leaves an Enter that confirms an input method candidate alone', async () => {
    const props = setup()
    fireEvent.click(trigger('Schema') as HTMLElement)
    fireEvent.click(await screen.findByRole('option', { name: 'Create a schema…' }))
    const name = screen.getByLabelText('New schema name')
    fireEvent.change(name, { target: { value: 'ウェア' } })
    fireEvent.keyDown(name, { key: 'Enter', isComposing: true })
    // Safari ends the composition first, and gives its Enter the composition key code.
    fireEvent.keyDown(name, { key: 'Enter', keyCode: 229 })
    expect(props.onCreateNamespace).not.toHaveBeenCalled()
    expect(screen.getByLabelText('New schema name')).toBeInTheDocument()
  })

  it('keeps the name field while the name typed passes through the chosen one', async () => {
    // On the way from `sales` to `sales_staging` the typed name equals the chosen schema; the
    // field and its button vanished there, and choosing "Create a schema…" again did nothing (#307).
    setup()
    fireEvent.click(trigger('Schema') as HTMLElement)
    fireEvent.click(await screen.findByRole('option', { name: 'Create a schema…' }))
    const input = screen.getByLabelText('New schema name') as HTMLInputElement
    fireEvent.change(input, { target: { value: 'sales' } })
    expect(screen.getByLabelText('New schema name')).toBe(input)
    fireEvent.change(input, { target: { value: 'sales_staging' } })
    expect(screen.getByRole('button', { name: 'Create schema' })).toBeEnabled()
  })

  it('closes the name field once the schema is created, and opens it empty for another', async () => {
    const props = setup()
    fireEvent.click(trigger('Schema') as HTMLElement)
    fireEvent.click(await screen.findByRole('option', { name: 'Create a schema…' }))
    fireEvent.change(screen.getByLabelText('New schema name'), { target: { value: 'staging' } })
    fireEvent.click(screen.getByRole('button', { name: 'Create schema' }))
    await waitFor(() => expect(props.onCreateNamespace).toHaveBeenCalledWith('staging'))
    await waitFor(() => expect(screen.queryByLabelText('New schema name')).toBeNull())

    fireEvent.click(trigger('Schema') as HTMLElement)
    fireEvent.click(await screen.findByRole('option', { name: 'Create a schema…' }))
    expect((screen.getByLabelText('New schema name') as HTMLInputElement).value).toBe('')
  })

  it('does not allow creating while a create is in flight', async () => {
    setup({ creating: true })
    fireEvent.click(trigger('Schema') as HTMLElement)
    fireEvent.click(
      [...document.querySelectorAll<HTMLElement>('[role=option]')].find(
        (o) => o.textContent === 'Create a schema…',
      ) as HTMLElement,
    )
    fireEvent.change(await screen.findByLabelText('New schema name'), { target: { value: 'x' } })
    expect((screen.getByRole('button', { name: 'Creating…' }) as HTMLButtonElement).disabled).toBe(true)
  })

  it('says it is creating a missing schema while the request is out', () => {
    setup({ missing: true, namespace: 'archive', creating: true })
    expect((screen.getByRole('button', { name: 'Creating…' }) as HTMLButtonElement).disabled).toBe(true)
  })

  it('says when the schema is not on the destination and offers to create it', () => {
    const props = setup({ missing: true, namespace: 'archive' })
    expect(screen.getByText(/Schema 'archive' doesn't exist on the destination/)).toBeInTheDocument()

    fireEvent.click(screen.getByRole('button', { name: 'Create it' }))

    expect(props.onCreateNamespace).toHaveBeenCalledWith('archive')
  })

  it('confirms a created schema', async () => {
    setup({ missing: true, namespace: 'archive' })
    fireEvent.click(screen.getByRole('button', { name: 'Create it' }))
    expect(await screen.findByText("Schema 'archive' created on pg-dst")).toBeInTheDocument()
  })

  it('does not confirm a create that failed', async () => {
    const failed = vi.fn(async () => false)
    setup({ missing: true, namespace: 'archive', onCreateNamespace: failed })
    fireEvent.click(screen.getByRole('button', { name: 'Create it' }))
    // Let the create settle first, or the absence below is checked before anything could appear.
    await act(async () => {
      await failed.mock.results[0].value
    })
    expect(screen.queryByText(/created on/)).toBeNull()
  })

  it('says nothing about a missing schema when it is there', () => {
    setup({ missing: false })
    expect(screen.queryByText(/doesn't exist/)).toBeNull()
  })

  it('does not offer to create a missing schema when the destination cannot', () => {
    setup({ missing: true, creatable: false })
    expect(screen.queryByRole('button', { name: 'Create it' })).toBeNull()
  })

  it('names the pipeline that already writes the table', () => {
    setup({ takenBy: 'sales-orders' })
    expect(screen.getByText(/sales-orders already writes this table/)).toBeInTheDocument()
  })

  it('shows why a create failed', () => {
    setup({ createError: 'permission denied for database' })
    expect(screen.getByRole('alert')).toHaveTextContent(
      'Could not create the schema: permission denied for database',
    )
  })

  it('shows only the table for a destination without a namespace', () => {
    setup({
      schema: { properties: { table: { type: 'string', title: 'Table', examples: ['orders'] } } },
      namespaceLabel: '',
    })
    expect(trigger('Schema')).toBeUndefined()
    expect(screen.getByLabelText('Table')).toBeInTheDocument()
  })

  it('waits for the list of schemas before offering any', async () => {
    setup({ namespaces: null })
    fireEvent.click(trigger('Schema') as HTMLElement)
    await waitFor(() => expect(options()).toContain('sales'))
  })

  it('says when the table name is longer than the destination allows, counting bytes', () => {
    setup({ nameLimit: bytesLimit(63), table: 'é'.repeat(32) })
    expect(screen.getByText(/Table name is 64 bytes; this destination allows 63/)).toBeInTheDocument()
  })

  it('says nothing about a name that fits, or when there is no limit', () => {
    setup({ nameLimit: bytesLimit(63), table: 't'.repeat(63) })
    expect(screen.queryByText(/allows/)).toBeNull()
  })

  it('says why a folder the destination declares a pattern for cannot be used', () => {
    const folder: TargetSchema = {
      properties: {
        namespace: { type: 'string', title: 'Container', examples: ['lake'] },
        table: {
          type: 'string',
          title: 'Folder',
          examples: ['sales/orders'],
          pattern: '^[A-Za-z0-9][A-Za-z0-9._-]*(/[A-Za-z0-9][A-Za-z0-9._-]*)*$',
          'x-pattern-hint': 'use letters and digits.',
        },
      },
    }
    setup({ schema: folder, namespaceLabel: 'Container', table: 'my orders' })
    expect(screen.getByText("Folder 'my orders' can't be used: use letters and digits.")).toBeInTheDocument()
  })

  it('names a taken place in the words the destination uses', () => {
    const folder: TargetSchema = {
      properties: {
        namespace: { type: 'string', title: 'Container', examples: ['lake'] },
        table: { type: 'string', title: 'Folder', examples: ['sales/orders'] },
      },
    }
    setup({ schema: folder, namespaceLabel: 'Container', table: 'orders', takenBy: 'one' })
    expect(
      screen.getByText('one already writes this folder. Choose another folder or container.'),
    ).toBeInTheDocument()
  })

  it('has no opinion on length when the destination gives no limit', () => {
    setup({ nameLimit: null, table: 't'.repeat(500) })
    expect(screen.queryByText(/bytes/)).toBeNull()
  })

  it('says when the schema name is too long and does not offer to create it', () => {
    const props = setup({ nameLimit: bytesLimit(63), namespace: 'n'.repeat(64), missing: true })
    expect(screen.getByText(/Schema name is 64 bytes; this destination allows 63/)).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'Create it' })).toBeNull()
    expect(props.onCreateNamespace).not.toHaveBeenCalled()
  })

  it('will not create a new schema whose name is too long', async () => {
    setup({ nameLimit: bytesLimit(63) })
    fireEvent.click(trigger('Schema') as HTMLElement)
    fireEvent.click(
      [...document.querySelectorAll<HTMLElement>('[role=option]')].find(
        (o) => o.textContent === 'Create a schema…',
      ) as HTMLElement,
    )
    fireEvent.change(await screen.findByLabelText('New schema name'), { target: { value: 'x'.repeat(64) } })

    expect((screen.getByRole('button', { name: 'Create schema' }) as HTMLButtonElement).disabled).toBe(true)
    expect(screen.getByText(/64 bytes; this destination allows 63/)).toBeInTheDocument()
  })
})

describe('TargetFields without a table', () => {
  it('asks for the namespace and no table name', () => {
    setup({ noTable: true, table: undefined, onTable: undefined, takenBy: 'nightly' })
    expect(trigger('Schema')).toBeDefined()
    expect(screen.queryByLabelText('Table')).toBeNull()
    expect(screen.queryByText(/already writes/)).toBeNull()
  })

  it('still asks for the table by default', () => {
    setup({ takenBy: 'nightly' })
    expect(screen.getByLabelText('Table')).toHaveValue('orders')
    expect(screen.getByText(/nightly already writes/)).toBeInTheDocument()
  })
})
