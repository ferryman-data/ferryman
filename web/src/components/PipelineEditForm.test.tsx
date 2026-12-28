import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import PipelineEditForm from './PipelineEditForm'
import { api, ApiError, type CatalogOptions, type Pipeline, type StreamSchema } from '../api/client'
import { ToastProvider } from '../toast/ToastContext'
import { BLOB_READ_SCHEMA } from '../test/readSchema'
import { signInAs } from '../test/signIn'

afterEach(() => vi.restoreAllMocks())
// Whether it reads the table's columns is the user's connections:use (useCan).
beforeEach(() => {
  signInAs('ADMIN')
})

const options: CatalogOptions = {
  read_strategies: [
    { value: 'FULL_LOAD', description: 'whole table' },
    { value: 'INCREMENTAL', description: 'past a cursor' },
  ],
  write_modes: [
    { value: 'MERGE', description: 'upsert' },
    { value: 'REPLACE', description: 'truncate and load' },
  ],
  delete_strategies: [{ value: 'IGNORE', description: 'keep deletes' }],
  type_change_policies: [
    { value: 'STOP', description: 'stop' },
    { value: 'REBUILD', description: 'rebuild' },
  ],
  schedule_types: [
    { value: 'FIXED_INTERVAL', description: 'every N seconds' },
    { value: 'SLA_DRIVEN', description: 'keep data fresh' },
    { value: 'TIME_OF_DAY', description: 'at set times' },
    { value: 'MANUAL', description: 'on demand' },
  ],
  run_statuses: [{ value: 'SUCCEEDED', description: 'ok' }],
  run_timeout_default_seconds: 86400,
  constraints: {
    read_strategy_forces_write_mode: {},
    write_mode_requires_read_strategy: { REPLACE: ['FULL_LOAD'] },
    delete_strategy_requires_read_strategy: {},
    delete_strategy_requires_write_mode: {},
    primary_key_required: true,
  },
}

function pipeline(over: Partial<Pipeline> = {}): Pipeline {
  return {
    id: 'p1',
    name: 'Demo',
    description: null,
    source_connection_id: 's1',
    destination_connection_id: 'd1',
    source_connector: 'postgres',
    destination_connector: 'postgres',
    source_connection_name: 'src-db',
    destination_connection_name: 'warehouse',
    stream: 'orders',
    read_strategy: 'INCREMENTAL',
    write_mode: 'MERGE',
    delete_strategy: 'IGNORE',
    primary_key_columns: ['id'],
    read_config: { cursor_column: 'updated_at' },
    schedule_type: 'FIXED_INTERVAL',
    schedule_config: { interval_seconds: 900 },
    max_retries: 3,
    retry_delay_seconds: 60,
    type_change: 'STOP',
    columns_not_in_source: [],
    lineage_columns: [],
    columns_not_written: [],
    data_loss_acknowledged: [],
    data_loss_unacknowledged: [],
    status: 'ACTIVE',
    ...over,
  }
}

// A schema answer as the server sends one: every field, its defaults filled in.
const schemaOf = (over: Partial<StreamSchema>): StreamSchema => ({
  stream: 'orders',
  columns: {},
  not_null: [],
  primary_key: [],
  sampled: false,
  cdc: true,
  ...over,
})

function stubCatalog() {
  vi.spyOn(api, 'catalogOptions').mockResolvedValue(options)
  vi.spyOn(api, 'catalogConnectors').mockResolvedValue([])
  vi.spyOn(api, 'streamSchema').mockResolvedValue(
    schemaOf({
      columns: { id: 'integer', updated_at: 'timestamp without time zone' },
    }),
  )
  // What a changed key or column list is asked before it is saved: nothing lost, unless a test says so.
  vi.spyOn(api, 'validatePipeline').mockResolvedValue({ valid: true, errors: [], data_loss: [] })
}

// Save once the check a changed key or column list waits for has answered.
const enabled = async (button: HTMLElement) => {
  await waitFor(() => expect(button).toBeEnabled())
  return button
}

const renderForm = (p: Pipeline, onSaved = () => {}) =>
  render(
    <ToastProvider>
      <PipelineEditForm pipeline={p} onSaved={onSaved} onCancel={() => {}} />
    </ToastProvider>,
  )

describe('PipelineEditForm', () => {
  it("reads the table's columns from the namespace the pipeline was made with", async () => {
    stubCatalog()
    renderForm(pipeline({ read_config: { cursor_column: 'updated_at', namespace: 'sales' } }))

    await waitFor(() =>
      expect(api.streamSchema).toHaveBeenCalledWith('s1', 'orders', 'sales', undefined, 'p1'),
    )
  })

  it('will not save while a number box shows something it has not applied', async () => {
    stubCatalog()
    renderForm(pipeline())
    const save = await enabled(await screen.findByRole('button', { name: 'Save changes' }))
    const every = screen.getByRole('group', { name: 'Run every' })
    fireEvent.click(within(every).getByRole('button', { name: 'Custom…' }))
    fireEvent.change(within(every).getByLabelText('Custom'), { target: { value: '0' } })
    expect(save).toBeDisabled()
    expect(save).toHaveAccessibleDescription(/“Run every”/)
    fireEvent.click(within(every).getByRole('button', { name: '1h' }))
    expect(save).toBeEnabled()
    fireEvent.change(screen.getByLabelText('Rows per run'), { target: { value: '0' } })
    expect(save).toBeDisabled()
    expect(save).toHaveAccessibleDescription(/Rows per run takes a whole number/)
  })

  it('asks for no namespace when the pipeline has none', async () => {
    stubCatalog()
    renderForm(pipeline())

    await waitFor(() =>
      expect(api.streamSchema).toHaveBeenCalledWith('s1', 'orders', undefined, undefined, 'p1'),
    )
  })

  it('shows the locked route as read-only context', async () => {
    stubCatalog()
    renderForm(pipeline())
    await waitFor(() => expect(screen.getByText(/can't be changed/i)).toBeTruthy())
    // The same route label as the detail page: connection, then where inside it.
    const ends = [...document.querySelectorAll('.spec .route-end')].map((e) => e.textContent)
    expect(ends[0]).toMatch(/^src-db·/)
    expect(ends[1]).toMatch(/^warehouse/)
    // the stream is context, not an editable field
    expect(screen.queryByDisplayValue('orders')).toBeNull()
  })

  it('names the route from the pipeline, without listing connections', async () => {
    // #138: pipelines:update doesn't imply connections:view, so the list failed for such a role.
    stubCatalog()
    const list = vi.spyOn(api, 'listConnections')
    renderForm(pipeline())
    await waitFor(() => expect(screen.getByText(/can't be changed/i)).toBeTruthy())
    expect(list).not.toHaveBeenCalled()
  })

  it('hides a write mode the read strategy forbids', async () => {
    stubCatalog()
    renderForm(pipeline())
    // The fixture is INCREMENTAL and REPLACE requires FULL_LOAD, so it is not offered at
    // all — the form shows only what is available rather than disabling with a reason.
    await waitFor(() => expect(screen.getByText('Merge')).toBeTruthy())
    expect(screen.queryByText('Replace')).toBeNull()
  })

  it('deselects a saved primary key the table no longer has and blocks Save until a new one is picked', async () => {
    // The form only checked that a key was non-empty, so a key naming a dropped or renamed
    // column saved fine and every later run ended CONFIG_ERROR.
    stubCatalog()
    vi.spyOn(api, 'streamSchema').mockResolvedValue(
      schemaOf({
        columns: { order_id: 'integer', updated_at: 'timestamp without time zone' },
      }),
    )
    const { container } = renderForm(pipeline())
    await waitFor(() => expect(screen.getByText(/no longer exist/i)).toBeTruthy())
    expect(screen.getByText(/no longer exist/i).textContent).toContain('id')
    const boxes = [
      ...container.querySelectorAll<HTMLInputElement>('table input[aria-label$="in primary key"]'),
    ]
    expect(boxes.some((b) => b.checked)).toBe(false)
    expect((screen.getByText('Save changes') as HTMLButtonElement).disabled).toBe(true)

    const row = [...container.querySelectorAll('table tbody tr')].find((r) =>
      r.textContent?.includes('order_id'),
    ) as HTMLElement
    fireEvent.click(row.querySelector('input[type=checkbox]')!)
    await enabled(screen.getByText('Save changes'))
  })

  it('says under Save why it is disabled, and saves on Enter once nothing is', async () => {
    // #279: Save went dim with no reason given, and the form was a div, so Enter did nothing.
    stubCatalog()
    vi.spyOn(api, 'streamSchema').mockResolvedValue(
      schemaOf({
        columns: { id: 'integer', updated_at: 'timestamp without time zone' },
      }),
    )
    const update = vi.spyOn(api, 'updatePipeline').mockResolvedValue({} as never)
    renderForm(pipeline())
    await waitFor(() => expect(screen.getByText('Save changes')).toBeEnabled())
    const name = screen.getByLabelText('Name')

    fireEvent.change(name, { target: { value: ' ' } })
    const save = screen.getByText('Save changes')
    expect(save).toBeDisabled()
    expect(save).toHaveAccessibleDescription('Give the pipeline a name.')
    // Enter submits a form whatever its button's state.
    fireEvent.submit(name.closest('form')!)
    expect(update).not.toHaveBeenCalled()

    fireEvent.change(name, { target: { value: 'renamed' } })
    expect(save).not.toHaveAccessibleDescription()
    fireEvent.submit(name.closest('form')!)
    await waitFor(() =>
      expect(update).toHaveBeenCalledWith('p1', expect.objectContaining({ name: 'renamed' })),
    )
  })

  it('does not take an inherited property name for a column of the table', async () => {
    // `in` also matches inherited names, so a saved key named `constructor` was kept as if
    // the table had that column.
    stubCatalog()
    renderForm(pipeline({ primary_key_columns: ['constructor'] }))
    await waitFor(() => expect(screen.getByText(/no longer exist/i)).toBeTruthy())
    expect((screen.getByText('Save changes') as HTMLButtonElement).disabled).toBe(true)
  })

  it('clears a saved cursor column the table no longer has and blocks Save', async () => {
    stubCatalog()
    vi.spyOn(api, 'streamSchema').mockResolvedValue(
      schemaOf({
        columns: { id: 'integer', modified_at: 'timestamp without time zone' },
      }),
    )
    renderForm(pipeline())
    await waitFor(() => expect(screen.getByText(/cursor column .*no longer exists/i)).toBeTruthy())
    expect((screen.getByText('Save changes') as HTMLButtonElement).disabled).toBe(true)
  })

  it('moves a cursor the source cannot follow to the one it can', async () => {
    stubCatalog()
    vi.spyOn(api, 'streamSchema').mockResolvedValue(
      schemaOf({
        columns: { id: 'text', updated_at: 'text', _file_modified_at: 'timestamp with time zone' },
        cursor_columns: ['_file_modified_at'],
      }),
    )
    const update = vi.spyOn(api, 'updatePipeline').mockResolvedValue(pipeline())
    renderForm(pipeline())
    await waitFor(() =>
      expect(screen.getByText(/only by _file_modified_at, so cursor column updated_at/)).toBeTruthy(),
    )
    const save = screen.getByText('Save changes') as HTMLButtonElement
    await waitFor(() => expect(save.disabled).toBe(false))
    fireEvent.click(save)
    await waitFor(() => expect(update).toHaveBeenCalled())
    expect(update.mock.calls[0][1].read_config).toEqual({ cursor_column: '_file_modified_at' })
  })

  it('clears the cursor of a table that can no longer be read incrementally and blocks Save', async () => {
    stubCatalog()
    vi.spyOn(api, 'streamSchema').mockResolvedValue(
      schemaOf({
        columns: { id: 'text', updated_at: 'text', _delta_version: 'bigint' },
        cursor_columns: [],
      }),
    )
    renderForm(pipeline())
    await waitFor(() =>
      expect(
        screen.getByText(/can no longer be read incrementally, so cursor column updated_at/),
      ).toBeTruthy(),
    )
    expect((screen.getByText('Save changes') as HTMLButtonElement).disabled).toBe(true)
  })

  it('does not offer CDC for a table the server says has no change feed (#108)', async () => {
    stubCatalog()
    vi.spyOn(api, 'catalogOptions').mockResolvedValue({
      ...options,
      read_strategies: [...options.read_strategies, { value: 'CDC', description: 'the change feed' }],
    })
    const schema = vi.spyOn(api, 'streamSchema').mockResolvedValue(schemaOf({ columns: { id: 'integer' } }))
    const { unmount } = renderForm(pipeline({ read_strategy: 'FULL_LOAD', read_config: null }))
    // Offered while the server says nothing against it, so the check below isn't vacuous.
    expect(await screen.findByRole('radio', { name: /^CDC/ })).toBeTruthy()
    unmount()

    schema.mockResolvedValue(schemaOf({ columns: { id: 'integer' }, cdc: false }))
    renderForm(pipeline({ read_strategy: 'FULL_LOAD', read_config: null }))
    await waitFor(() => expect(screen.getByRole('radio', { name: /^Full load/ })).toBeTruthy())
    await waitFor(() => expect(screen.queryByRole('radio', { name: /^CDC/ })).toBeNull())
  })

  it('offers no other read strategy until the schema has loaded, nor if it fails to', async () => {
    // A pick made before the schema said the table has no change feed was saved, and the next
    // run failed (Copilot's review of #179).
    stubCatalog()
    vi.spyOn(api, 'catalogOptions').mockResolvedValue({
      ...options,
      read_strategies: [...options.read_strategies, { value: 'CDC', description: 'the change feed' }],
    })
    let answer: (v: unknown) => void = () => {}
    vi.spyOn(api, 'streamSchema').mockImplementation(() => new Promise((r) => (answer = r)) as never)
    const { unmount } = renderForm(pipeline({ read_strategy: 'FULL_LOAD', read_config: null }))
    expect(await screen.findByRole('radio', { name: /^Full load/ })).toBeChecked()
    expect(screen.queryByRole('radio', { name: /^CDC/ })).toBeNull()

    await act(async () => answer(schemaOf({ columns: { id: 'integer' } })))
    expect(await screen.findByRole('radio', { name: /^CDC/ })).toBeTruthy()
    unmount()

    vi.mocked(api.streamSchema).mockRejectedValue(new Error('unreachable'))
    renderForm(pipeline({ read_strategy: 'FULL_LOAD', read_config: null }))
    expect(await screen.findByText(/unreachable/)).toBeTruthy()
    expect(screen.queryByRole('radio', { name: /^CDC/ })).toBeNull()
  })

  it('says why a pipeline saved with CDC on a table without a change feed must change strategy', async () => {
    // The edit form used to offer CDC there; such a pipeline's strategy is now hidden and blocks Save.
    stubCatalog()
    vi.spyOn(api, 'streamSchema').mockResolvedValue(schemaOf({ columns: { id: 'integer' }, cdc: false }))
    renderForm(pipeline({ read_strategy: 'CDC', read_config: null }))
    expect(await screen.findByText(/orders has no change feed .* Pick another read strategy/)).toBeTruthy()
    expect((screen.getByText('Save changes') as HTMLButtonElement).disabled).toBe(true)
  })

  // #177: pipelines:update doesn't imply connections:use, which reading the columns needs.
  describe('for a role that may update pipelines but not read their sources', () => {
    beforeEach(() => {
      signInAs(['pipelines:view', 'pipelines:update', 'runs:view'])
    })

    it('reads no columns, shows the saved key, and says why', async () => {
      stubCatalog()
      renderForm(pipeline())
      expect(await screen.findByText(/Your role can't read the columns of orders/)).toBeTruthy()
      expect(api.streamSchema).not.toHaveBeenCalled()
      expect(screen.getByText('id', { selector: 'p.mono' })).toBeTruthy()
      expect(screen.queryByText(/Couldn't load/)).toBeNull()
    })

    it('offers only the saved read strategy, since no other can be checked without the schema', async () => {
      // CDC on a folder of files, or INCREMENTAL without a cursor, would be saved and fail the run.
      stubCatalog()
      vi.spyOn(api, 'catalogOptions').mockResolvedValue({
        ...options,
        read_strategies: [...options.read_strategies, { value: 'CDC', description: 'the change feed' }],
      })
      renderForm(pipeline())
      expect(await screen.findByRole('radio', { name: /^Incremental/ })).toBeChecked()
      expect(screen.queryByRole('radio', { name: /^CDC/ })).toBeNull()
      expect(screen.queryByRole('radio', { name: /^Full load/ })).toBeNull()
    })

    it('saves a change to the rest with the key and cursor as they were', async () => {
      stubCatalog()
      const update = vi.spyOn(api, 'updatePipeline').mockResolvedValue(pipeline())
      renderForm(pipeline())
      fireEvent.change(await screen.findByDisplayValue('Demo'), { target: { value: 'Renamed' } })
      const save = screen.getByText('Save changes') as HTMLButtonElement
      await waitFor(() => expect(save.disabled).toBe(false))
      fireEvent.click(save)
      await waitFor(() => expect(update).toHaveBeenCalled())
      expect(update.mock.calls[0][1]).toMatchObject({
        name: 'Renamed',
        primary_key_columns: ['id'],
        read_config: { cursor_column: 'updated_at' },
      })
    })
  })

  // A folder's file settings are fixed once the pipeline exists: shown, read with, never sent.
  it('shows the saved file settings and reads the columns with them', async () => {
    stubCatalog()
    vi.spyOn(api, 'catalogConnectors').mockResolvedValue([
      {
        name: 'postgres',
        display_name: 'PostgreSQL',
        role: 'source',
        config_schema: {},
        read_schema: BLOB_READ_SCHEMA,
      },
    ])
    const options = { file_format: 'csv', csv_delimiter: 'semicolon', csv_header: false }
    const update = vi.spyOn(api, 'updatePipeline').mockResolvedValue(pipeline())
    renderForm(pipeline({ read_strategy: 'FULL_LOAD', read_config: { options } }))
    expect(
      await screen.findByText(
        'File format: CSV · Delimiter: Semicolon (;) · First row names the columns: no',
      ),
    ).toBeInTheDocument()
    expect(api.streamSchema).toHaveBeenCalledWith('s1', 'orders', undefined, options, 'p1')
    const save = screen.getByText('Save changes') as HTMLButtonElement
    await waitFor(() => expect(save.disabled).toBe(false))
    fireEvent.click(save)
    await waitFor(() => expect(update).toHaveBeenCalled())
    expect(update.mock.calls[0][1].read_config).toBeNull()
  })

  // How new files are found decides no columns, so it is the one file setting that can change.
  it('offers how new files are found and sends only that change', async () => {
    stubCatalog()
    vi.spyOn(api, 'catalogConnectors').mockResolvedValue([
      {
        name: 'postgres',
        display_name: 'PostgreSQL',
        role: 'source',
        config_schema: {},
        read_schema: BLOB_READ_SCHEMA,
      },
    ])
    const update = vi.spyOn(api, 'updatePipeline').mockResolvedValue(pipeline())
    renderForm(
      pipeline({ read_config: { cursor_column: 'updated_at', options: { file_format: 'parquet' } } }),
    )
    // A pipeline saved before the setting existed lists its folder, the default.
    expect(await screen.findByRole('radio', { name: 'Listing the folder' })).toBeChecked()
    expect(screen.getByText('File format: Parquet')).toBeInTheDocument()
    fireEvent.click(screen.getByRole('radio', { name: "The account's change feed" }))
    expect(screen.getByRole('radio', { name: "The account's change feed" })).toBeChecked()
    const save = screen.getByText('Save changes') as HTMLButtonElement
    await waitFor(() => expect(save.disabled).toBe(false))
    fireEvent.click(save)
    await waitFor(() => expect(update).toHaveBeenCalled())
    expect(update.mock.calls[0][1].read_config).toEqual({
      cursor_column: 'updated_at',
      options: { file_discovery: 'change_feed' },
    })
    expect(api.streamSchema).toHaveBeenCalledTimes(1)
  })

  // SQL Server's lock: a destination's choice an existing pipeline may change.
  it("offers the destination's editable choice, and sends it only when it changed", async () => {
    stubCatalog()
    vi.spyOn(api, 'catalogConnectors').mockResolvedValue([
      {
        name: 'postgres',
        display_name: 'PostgreSQL',
        role: 'destination',
        config_schema: {},
        supported_write_modes: ['APPEND', 'MERGE', 'REPLACE'],
        supported_delete_strategies: ['IGNORE', 'HARD_DELETE', 'SOFT_DELETE'],
        target_schema: {
          properties: {
            table: { type: 'string', title: 'Table' },
            names: { type: 'string', title: 'Names', enum: ['a', 'b'], default: 'a' },
            lock: {
              type: 'string',
              title: 'Lock',
              enum: ['automatic', 'table'],
              default: 'automatic',
              'x-enum-titles': { automatic: 'Automatic', table: 'Whole table' },
              'x-editable': true,
              description: 'What each write locks.',
            },
          },
        },
      },
    ])
    const update = vi.spyOn(api, 'updatePipeline').mockResolvedValue(pipeline())
    // A pipeline saved before the choice existed shows the default, which its runs use.
    renderForm(pipeline({ target_config: { table: 'orders_copy' } }))
    expect(await screen.findByRole('radio', { name: 'Automatic' })).toBeChecked()
    expect(screen.getByText('What each write locks.')).toBeInTheDocument()
    // A choice fixed once the pipeline exists is not offered.
    expect(screen.queryByRole('group', { name: 'Names' })).toBeNull()
    const save = screen.getByText('Save changes') as HTMLButtonElement
    await waitFor(() => expect(save.disabled).toBe(false))

    fireEvent.click(save)
    await waitFor(() => expect(update).toHaveBeenCalledTimes(1))
    expect(update.mock.calls[0][1]).not.toHaveProperty('target_config')

    fireEvent.click(screen.getByRole('radio', { name: 'Whole table' }))
    fireEvent.click(save)
    await waitFor(() => expect(update).toHaveBeenCalledTimes(2))
    expect(update.mock.calls[1][1].target_config).toEqual({ lock: 'table' })
  })

  // Cosmos DB's documents per request: a number an existing pipeline may change.
  it('offers a number setting to a pipeline saved with none, and never sends it blank', async () => {
    stubCatalog()
    vi.spyOn(api, 'catalogConnectors').mockResolvedValue([
      {
        name: 'postgres',
        display_name: 'PostgreSQL',
        role: 'source',
        config_schema: {},
        read_schema: {
          properties: {
            page_size: {
              type: 'integer',
              title: 'Documents per request',
              minimum: 1,
              maximum: 1000,
              default: 1000,
              'x-editable': true,
            },
          },
        },
      },
    ])
    const update = vi.spyOn(api, 'updatePipeline').mockResolvedValue(pipeline())
    renderForm(pipeline({ read_strategy: 'FULL_LOAD', read_config: null }))
    const field = await screen.findByRole('spinbutton', { name: 'Documents per request' })
    expect(field).toHaveValue(1000)
    const save = screen.getByText('Save changes') as HTMLButtonElement

    fireEvent.change(field, { target: { value: '5000' } })
    await waitFor(() => expect(save.disabled).toBe(true))
    expect(screen.getByText('Give documents per request a whole number from 1 to 1,000.')).toBeInTheDocument()

    // Blank keeps what the pipeline has: nothing is sent for it.
    fireEvent.change(field, { target: { value: '' } })
    await waitFor(() => expect(save.disabled).toBe(false))
    fireEvent.click(save)
    await waitFor(() => expect(update).toHaveBeenCalledTimes(1))
    expect(update.mock.calls[0][1].read_config).toBeNull()

    fireEvent.change(field, { target: { value: '250' } })
    fireEvent.click(save)
    await waitFor(() => expect(update).toHaveBeenCalledTimes(2))
    expect(update.mock.calls[1][1].read_config).toEqual({ options: { page_size: 250 } })
  })

  it('still lets unrelated edits save when the source schema cannot be read', async () => {
    // Blocking on an unloaded schema would stop renaming a pipeline whose source is down.
    stubCatalog()
    vi.spyOn(api, 'streamSchema').mockRejectedValue(new Error('unreachable'))
    renderForm(pipeline())
    await waitFor(() => expect(screen.getByText(/source schema/i)).toBeTruthy())
    expect((screen.getByText('Save changes') as HTMLButtonElement).disabled).toBe(false)
  })

  it('moves a write mode the destination rejects once the connector catalog arrives', async () => {
    // The correction depended on the destination connector but not on the catalog that
    // supplies it, so when the catalog came last the form stayed on a hidden mode and Save
    // stayed disabled with nothing visible to explain it.
    stubCatalog()
    let release: (v: never) => void = () => {}
    vi.spyOn(api, 'catalogConnectors').mockImplementation(() => new Promise((r) => (release = r as never)))
    const update = vi.spyOn(api, 'updatePipeline').mockResolvedValue(pipeline())
    const onSaved = vi.fn()
    renderForm(pipeline({ read_strategy: 'FULL_LOAD', read_config: null, write_mode: 'REPLACE' }), onSaved)
    await waitFor(() => expect(screen.getByText('Save changes')).toBeTruthy())

    await act(async () =>
      release([
        { name: 'postgres', role: 'source', config_schema: {}, supported_strategies: ['FULL_LOAD'] },
        {
          name: 'postgres',
          role: 'destination',
          config_schema: {},
          supported_write_modes: ['MERGE'],
          supported_delete_strategies: ['IGNORE'],
        },
      ] as never),
    )
    await waitFor(() => expect((screen.getByText('Save changes') as HTMLButtonElement).disabled).toBe(false))
    fireEvent.click(screen.getByText('Save changes'))
    await waitFor(() => expect(onSaved).toHaveBeenCalled())
    expect(update).toHaveBeenCalledWith('p1', expect.objectContaining({ write_mode: 'MERGE' }))
  })

  it('warns only once the primary key actually changes', async () => {
    stubCatalog()
    const { container } = renderForm(pipeline())
    // The PK picker is the shared ColumnTable, same as the create wizard.
    await waitFor(() =>
      expect(container.querySelectorAll('table input[aria-label$="in primary key"]').length).toBe(2),
    )
    expect(screen.queryByText(/unique index on the new key/i)).toBeNull()

    const rows = [...container.querySelectorAll('table tbody tr')] as HTMLElement[]
    const updatedAtRow = rows.find((r) => r.textContent?.includes('updated_at'))!
    fireEvent.click(updatedAtRow.querySelector('input[type=checkbox]')!)

    expect(screen.getByText(/unique index on the new key/i)).toBeTruthy()
  })

  it('sets the SLA and its floor when SLA_DRIVEN is chosen', async () => {
    stubCatalog()
    const update = vi.spyOn(api, 'updatePipeline').mockResolvedValue(pipeline())
    const onSaved = vi.fn()
    renderForm(pipeline(), onSaved)
    await waitFor(() => expect(screen.getByText('Freshness SLA')).toBeTruthy())

    fireEvent.click(screen.getByText('Freshness SLA').closest('label')!.querySelector('input')!)
    // Both durations are settable — omitting them silently used the scheduler defaults.
    expect(screen.getByText(/no staler than/i)).toBeTruthy()
    fireEvent.click(screen.getByRole('button', { name: '4h' }))
    fireEvent.click(
      within(screen.getByRole('group', { name: 'But no more often than every' })).getByRole('button', {
        name: '5m',
      }),
    )
    fireEvent.click(screen.getByRole('button', { name: /save changes/i }))

    await waitFor(() => expect(onSaved).toHaveBeenCalled())
    expect(update).toHaveBeenCalledWith(
      'p1',
      expect.objectContaining({
        schedule_type: 'SLA_DRIVEN',
        schedule_config: { sla_seconds: 14400, min_interval_seconds: 300 },
      }),
    )
  })

  it('saves a schedule of set times as it was stored, and refuses one with a time left empty', async () => {
    stubCatalog()
    const update = vi.spyOn(api, 'updatePipeline').mockResolvedValue(pipeline())
    const onSaved = vi.fn()
    const stored = { times: ['02:00', '14:30'], time_zone: 'America/Chicago', days: ['mon', 'fri'] }
    renderForm(pipeline({ schedule_type: 'TIME_OF_DAY', schedule_config: stored }), onSaved)
    await waitFor(() => expect(screen.getByLabelText('Time 2')).toHaveValue('14:30'))

    fireEvent.click(screen.getByRole('button', { name: 'Add time' }))
    const save = screen.getByRole('button', { name: /save changes/i })
    expect(save).toBeDisabled()
    expect(screen.getByText('Enter each time to run at, or remove the empty one.')).toBeTruthy()
    fireEvent.click(screen.getByRole('button', { name: 'Remove time 3' }))
    fireEvent.click(save)

    await waitFor(() => expect(onSaved).toHaveBeenCalled())
    expect(update).toHaveBeenCalledWith(
      'p1',
      expect.objectContaining({ schedule_type: 'TIME_OF_DAY', schedule_config: stored }),
    )
  })

  it('submits the edited configuration', async () => {
    stubCatalog()
    const update = vi.spyOn(api, 'updatePipeline').mockResolvedValue(pipeline())
    const onSaved = vi.fn()
    renderForm(pipeline(), onSaved)
    await waitFor(() => expect(screen.getByDisplayValue('Demo')).toBeTruthy())

    fireEvent.change(screen.getByDisplayValue('Demo'), { target: { value: '  Renamed ' } })
    fireEvent.click(
      within(screen.getByRole('group', { name: 'Run every' })).getByRole('button', { name: '1h' }),
    )
    fireEvent.click(screen.getByRole('button', { name: /save changes/i }))

    await waitFor(() => expect(onSaved).toHaveBeenCalled())
    expect(update).toHaveBeenCalledWith(
      'p1',
      expect.objectContaining({
        name: 'Renamed',
        schedule_config: { interval_seconds: 3600 },
        read_config: { cursor_column: 'updated_at' },
        primary_key_columns: ['id'],
      }),
    )
  })

  describe('time limit', () => {
    const limit = () => within(screen.getByRole('group', { name: 'Stop a run after' }))

    it('keeps the deployment default unless one is picked, and sends it as null', async () => {
      stubCatalog()
      const update = vi.spyOn(api, 'updatePipeline').mockResolvedValue(pipeline())
      renderForm(pipeline())
      await waitFor(() => expect(screen.getByDisplayValue('Demo')).toBeTruthy())
      expect(limit().getByRole('button', { name: 'Default (24h)' }).className).toContain('on')
      fireEvent.click(screen.getByRole('button', { name: /save changes/i }))
      await waitFor(() => expect(update).toHaveBeenCalled())
      expect(update.mock.calls[0][1]).toMatchObject({ run_timeout_seconds: null })
    })

    it('sends the limit picked, and null to go back to the default', async () => {
      stubCatalog()
      const update = vi.spyOn(api, 'updatePipeline').mockResolvedValue(pipeline())
      renderForm(pipeline({ run_timeout_seconds: 21600 }))
      await waitFor(() => expect(screen.getByDisplayValue('Demo')).toBeTruthy())
      expect(limit().getByRole('button', { name: '6h' }).className).toContain('on')
      fireEvent.click(limit().getByRole('button', { name: '12h' }))
      fireEvent.click(screen.getByRole('button', { name: /save changes/i }))
      await waitFor(() => expect(update).toHaveBeenCalledTimes(1))
      expect(update.mock.calls[0][1]).toMatchObject({ run_timeout_seconds: 43200 })

      fireEvent.click(limit().getByRole('button', { name: 'Default (24h)' }))
      fireEvent.click(screen.getByRole('button', { name: /save changes/i }))
      await waitFor(() => expect(update).toHaveBeenCalledTimes(2))
      expect(update.mock.calls[1][1]).toMatchObject({ run_timeout_seconds: null })
    })
  })

  describe('retries', () => {
    it('shows the saved retries and sends the ones changed', async () => {
      stubCatalog()
      const update = vi.spyOn(api, 'updatePipeline').mockResolvedValue(pipeline())
      renderForm(pipeline({ max_retries: 2, retry_delay_seconds: 300 }))
      await waitFor(() => expect(screen.getByDisplayValue('Demo')).toBeTruthy())
      const count = screen.getByLabelText('Retries after a failure') as HTMLInputElement
      expect(count.value).toBe('2')
      fireEvent.change(count, { target: { value: '0' } })
      fireEvent.click(screen.getByRole('button', { name: /save changes/i }))
      await waitFor(() => expect(update).toHaveBeenCalled())
      expect(update.mock.calls[0][1]).toMatchObject({ max_retries: 0, retry_delay_seconds: 300 })
    })

    it('refuses to save a last retry waiting over a day', async () => {
      stubCatalog()
      renderForm(pipeline({ max_retries: 10, retry_delay_seconds: 3600 }))
      await waitFor(() => expect(screen.getByDisplayValue('Demo')).toBeTruthy())
      expect((screen.getByRole('button', { name: /save changes/i }) as HTMLButtonElement).disabled).toBe(true)
    })
  })

  describe('rows per run', () => {
    const field = () => screen.getByRole('spinbutton', { name: 'Rows per run' }) as HTMLInputElement

    it('shows the cap, sends the one typed, and clears it with a change of strategy', async () => {
      stubCatalog()
      const update = vi.spyOn(api, 'updatePipeline').mockResolvedValue(pipeline())
      renderForm(pipeline({ max_rows_per_run: 5000 }))
      await waitFor(() => expect(screen.getByDisplayValue('Demo')).toBeTruthy())
      expect(field().value).toBe('5000')
      fireEvent.change(field(), { target: { value: '250000' } })
      fireEvent.click(screen.getByRole('button', { name: /save changes/i }))
      await waitFor(() => expect(update).toHaveBeenCalledTimes(1))
      expect(update.mock.calls[0][1]).toMatchObject({ max_rows_per_run: 250000 })

      fireEvent.click(screen.getByRole('radio', { name: /Full load/ }))
      expect(screen.queryByRole('spinbutton', { name: 'Rows per run' })).toBeNull()
      fireEvent.click(screen.getByRole('button', { name: /save changes/i }))
      await waitFor(() => expect(update).toHaveBeenCalledTimes(2))
      expect(update.mock.calls[1][1]).toMatchObject({ read_strategy: 'FULL_LOAD', max_rows_per_run: null })
    })
  })

  describe('source primary key', () => {
    const schemaWith = (primary_key: string[] = []) =>
      vi.spyOn(api, 'streamSchema').mockResolvedValue(
        schemaOf({
          columns: { id: 'integer', region: 'text', updated_at: 'timestamp without time zone' },
          primary_key,
        }),
      )
    const boxes = (container: HTMLElement) => [
      ...container.querySelectorAll<HTMLInputElement>('table input[aria-label$="in primary key"]'),
    ]

    it("locks the key when it is the source's own", async () => {
      stubCatalog()
      schemaWith(['id'])
      const { container } = renderForm(pipeline({ primary_key_columns: ['id'] }))

      await waitFor(() => expect(screen.getByText(/taken from the source/i)).toBeTruthy())
      expect(boxes(container).map((b) => b.checked)).toEqual([true, false, false])
      expect(boxes(container).every((b) => b.disabled)).toBe(true)
    })

    it('treats the same columns in another order as the same key', async () => {
      stubCatalog()
      schemaWith(['region', 'id'])
      const { container } = renderForm(pipeline({ primary_key_columns: ['id', 'region'] }))

      await waitFor(() => expect(screen.getByText(/taken from the source/i)).toBeTruthy())
      expect(boxes(container).every((b) => b.disabled)).toBe(true)
    })

    it('a rename on a locked pipeline saves the same key', async () => {
      stubCatalog()
      schemaWith(['id'])
      const update = vi.spyOn(api, 'updatePipeline').mockResolvedValue(pipeline())
      renderForm(pipeline({ primary_key_columns: ['id'] }))
      await waitFor(() => expect(screen.getByText(/taken from the source/i)).toBeTruthy())

      fireEvent.change(screen.getByDisplayValue('Demo'), { target: { value: 'Renamed' } })
      fireEvent.click(screen.getByRole('button', { name: /save changes/i }))

      await waitFor(() => expect(update).toHaveBeenCalled())
      expect(update.mock.calls[0][1]).toMatchObject({ name: 'Renamed', primary_key_columns: ['id'] })
    })

    it("leaves a different key editable and says how it differs from the source's", async () => {
      stubCatalog()
      schemaWith(['id'])
      const { container } = renderForm(pipeline({ primary_key_columns: ['region'] }))

      await waitFor(() => expect(screen.getByText(/differs from the source's primary key/i)).toBeTruthy())
      const note = screen.getByText(/differs from the source's primary key/i).textContent ?? ''
      expect(note).toContain('region')
      expect(note).toContain('id')
      expect(boxes(container).every((b) => !b.disabled)).toBe(true)
      expect(boxes(container).map((b) => b.checked)).toEqual([false, true, false])
      expect((screen.getByText('Save changes') as HTMLButtonElement).disabled).toBe(false)
    })

    it('a different key is not rewritten by an unrelated save', async () => {
      stubCatalog()
      schemaWith(['id'])
      const update = vi.spyOn(api, 'updatePipeline').mockResolvedValue(pipeline())
      renderForm(pipeline({ primary_key_columns: ['region'] }))
      await waitFor(() => expect(screen.getByText(/differs from the source's primary key/i)).toBeTruthy())

      fireEvent.change(screen.getByDisplayValue('Demo'), { target: { value: 'Renamed' } })
      fireEvent.click(screen.getByRole('button', { name: /save changes/i }))

      await waitFor(() => expect(update).toHaveBeenCalled())
      expect(update.mock.calls[0][1]).toMatchObject({ primary_key_columns: ['region'] })
    })

    describe('on a source that declares its keys (#580, #581)', () => {
      const declaring = (unique_keys: { columns: string[]; primary: boolean }[], view = false) =>
        vi.mocked(api.streamSchema).mockResolvedValue(
          schemaOf({
            columns: { id: 'integer', region: 'text', updated_at: 'timestamp' },
            not_null: unique_keys.flatMap((k) => k.columns),
            primary_key: unique_keys.find((k) => k.primary)?.columns ?? [],
            unique_keys,
            view,
          }),
        )
      const pk = { columns: ['id'], primary: true }
      const accepted = {
        kind: 'NO_SOURCE_KEY' as const,
        columns: ['region'],
        by: 'ada@example.com',
        at: '2026-12-01T10:00:00+00:00',
      }
      const save = () => screen.getByText('Save changes') as HTMLButtonElement

      it('says who accepted the key it has, and saves an unrelated edit without accepting again', async () => {
        stubCatalog()
        declaring([], true)
        const update = vi.spyOn(api, 'updatePipeline').mockResolvedValue(pipeline())
        renderForm(pipeline({ primary_key_columns: ['region'], unverified_key: accepted }))

        expect(await screen.findByText(/Accepted by ada@example.com/)).toHaveTextContent(
          'a view declares no key',
        )
        expect(screen.queryByRole('switch', { name: 'Accept the unverified key' })).toBeNull()
        fireEvent.change(screen.getByDisplayValue('Demo'), { target: { value: 'Renamed' } })
        fireEvent.click(save())
        await waitFor(() => expect(update).toHaveBeenCalled())
        expect(update.mock.calls[0][1]).not.toHaveProperty('accept_unverified_key')
      })

      it('withdraws an acceptance once the table declares the key it was given for', async () => {
        // Left in place, the record went on refusing the change reads the form now offers.
        stubCatalog()
        declaring([{ columns: ['region'], primary: true }])
        const update = vi.spyOn(api, 'updatePipeline').mockResolvedValue(pipeline())
        renderForm(pipeline({ primary_key_columns: ['region'], unverified_key: accepted }))

        await waitFor(() => expect(api.streamSchema).toHaveBeenCalled())
        expect(screen.queryByRole('switch', { name: 'Accept the unverified key' })).toBeNull()
        fireEvent.change(screen.getByDisplayValue('Demo'), { target: { value: 'Renamed' } })
        fireEvent.click(save())
        await waitFor(() => expect(update).toHaveBeenCalled())
        expect(update.mock.calls[0][1]).toMatchObject({ accept_unverified_key: null })
      })

      it('offers no row cap with a key the source cannot prove, and sends none', async () => {
        stubCatalog()
        declaring([], true)
        const update = vi.spyOn(api, 'updatePipeline').mockResolvedValue(pipeline())
        renderForm(
          pipeline({
            primary_key_columns: ['region'],
            unverified_key: accepted,
            read_strategy: 'INCREMENTAL',
            read_config: { cursor_column: 'updated_at' },
            max_rows_per_run: 500,
          }),
        )

        expect(
          await screen.findByText(
            'Rows per run is not offered here: it needs a key the source table declares.',
          ),
        ).toBeInTheDocument()
        fireEvent.change(screen.getByDisplayValue('Demo'), { target: { value: 'Renamed' } })
        fireEvent.click(save())
        await waitFor(() => expect(update).toHaveBeenCalled())
        expect(update.mock.calls[0][1]).toMatchObject({ max_rows_per_run: null })
      })

      it('goes by the stored acceptance while the schema cannot be read', async () => {
        // Else the form offered a cap the server refuses beside the acceptance it keeps.
        stubCatalog()
        vi.mocked(api.streamSchema).mockRejectedValue(new Error('unreachable'))
        const update = vi.spyOn(api, 'updatePipeline').mockResolvedValue(pipeline())
        renderForm(
          pipeline({
            primary_key_columns: ['region'],
            unverified_key: accepted,
            read_strategy: 'INCREMENTAL',
            read_config: { cursor_column: 'updated_at' },
          }),
        )

        expect(
          await screen.findByText(
            'Rows per run is not offered here: it needs a key the source table declares.',
          ),
        ).toBeInTheDocument()
        fireEvent.change(screen.getByDisplayValue('Demo'), { target: { value: 'Renamed' } })
        fireEvent.click(save())
        await waitFor(() => expect(update).toHaveBeenCalled())
        expect(update.mock.calls[0][1]).not.toHaveProperty('accept_unverified_key')
        expect(update.mock.calls[0][1]).toMatchObject({ max_rows_per_run: null })
      })

      it('blocks Save on a view key nobody accepted until it is, then sends the acceptance', async () => {
        stubCatalog()
        declaring([], true)
        const update = vi.spyOn(api, 'updatePipeline').mockResolvedValue(pipeline())
        renderForm(pipeline({ primary_key_columns: ['region'] }))

        const accept = await screen.findByRole('switch', { name: 'Accept the unverified key' })
        expect(save().disabled).toBe(true)
        expect(screen.getByText('Accept the unverified key to save.')).toBeInTheDocument()
        fireEvent.click(accept)
        fireEvent.click(save())
        await waitFor(() => expect(update).toHaveBeenCalled())
        expect(update.mock.calls[0][1]).toMatchObject({
          primary_key_columns: ['region'],
          accept_unverified_key: 'NO_SOURCE_KEY',
        })
      })

      it('asks again when the accepted key is changed', async () => {
        stubCatalog()
        declaring([])
        const { container } = renderForm(
          pipeline({ primary_key_columns: ['region'], unverified_key: accepted }),
        )
        await screen.findByText(/Accepted by ada@example.com/)
        fireEvent.click(boxes(container)[0])
        expect(screen.getByRole('switch', { name: 'Accept the unverified key' })).not.toBeChecked()
        expect(save().disabled).toBe(true)
      })

      it('lets someone who may override a key move off the declared one', async () => {
        stubCatalog()
        declaring([pk])
        const update = vi.spyOn(api, 'updatePipeline').mockResolvedValue(pipeline())
        const { container } = renderForm(pipeline({ primary_key_columns: ['id'] }))

        fireEvent.click(await screen.findByRole('radio', { name: 'Other columns' }))
        fireEvent.click(boxes(container)[0])
        fireEvent.click(boxes(container)[1])
        expect(screen.getByRole('note')).toHaveTextContent('it replaces the key the table declares')
        fireEvent.click(screen.getByRole('switch', { name: 'Accept the unverified key' }))
        fireEvent.click(await enabled(save()))
        await waitFor(() => expect(update).toHaveBeenCalled())
        expect(update.mock.calls[0][1]).toMatchObject({
          primary_key_columns: ['region'],
          accept_unverified_key: 'REPLACES_SOURCE_KEY',
        })
      })

      it('keeps the declared key locked for someone who may not override one', async () => {
        signInAs('MEMBER')
        stubCatalog()
        declaring([pk])
        const { container } = renderForm(pipeline({ primary_key_columns: ['id'] }))
        await waitFor(() => expect(boxes(container).map((b) => b.checked)).toEqual([true, false, false]))
        expect(boxes(container).every((b) => b.disabled)).toBe(true)
        expect(screen.queryByRole('radio', { name: 'Other columns' })).toBeNull()
      })

      it('refuses, without the permission, to save columns in place of a declared key nobody accepted', async () => {
        signInAs('MEMBER')
        stubCatalog()
        declaring([pk])
        renderForm(pipeline({ primary_key_columns: ['region'] }))
        expect(await screen.findByText(/needs the permission to override a declared key/)).toBeInTheDocument()
        expect(save().disabled).toBe(true)
        expect(screen.queryByRole('switch', { name: 'Accept the unverified key' })).toBeNull()
      })
    })

    it('leaves the key editable, with no note, when the source has none', async () => {
      stubCatalog()
      schemaWith([])
      const { container } = renderForm(pipeline())

      await waitFor(() => expect(boxes(container).length).toBe(3))
      expect(boxes(container).every((b) => !b.disabled)).toBe(true)
      expect(screen.queryByText(/taken from the source/i)).toBeNull()
      expect(screen.queryByText(/differs from the source/i)).toBeNull()
    })
  })
})

describe('PipelineEditForm type changes', () => {
  it('shows the saved type-change policy and saves a new one', async () => {
    stubCatalog()
    const update = vi.spyOn(api, 'updatePipeline').mockResolvedValue(pipeline())
    renderForm(pipeline({ type_change: 'STOP' }))
    const rebuild = await screen.findByText('Rebuild')
    fireEvent.click(rebuild)
    const save = screen.getByText('Save changes') as HTMLButtonElement
    await waitFor(() => expect(save.disabled).toBe(false))
    fireEvent.click(save)
    await waitFor(() => expect(update).toHaveBeenCalled())
    expect(update.mock.calls[0][1].type_change).toBe('REBUILD')
  })
})

describe('PipelineEditForm column choice (#210)', () => {
  const columns = { id: 'integer', name: 'text', secret: 'text', updated_at: 'timestamp' }
  async function saveAfter(p: Pipeline, act?: () => void) {
    stubCatalog()
    vi.spyOn(api, 'streamSchema').mockResolvedValue(schemaOf({ columns }))
    const update = vi.spyOn(api, 'updatePipeline').mockResolvedValue(p)
    const restart = vi.spyOn(api, 'setRestart').mockResolvedValue(p)
    renderForm(p)
    await screen.findByRole('checkbox', { name: 'copy secret' })
    act?.()
    const save = screen.getByText('Save changes') as HTMLButtonElement
    await waitFor(() => expect(save.disabled).toBe(false))
    fireEvent.click(save)
    await waitFor(() => expect(update).toHaveBeenCalled())
    return { body: update.mock.calls[0][1], restart }
  }
  const chosen = (cols: string[]) => pipeline({ read_config: { cursor_column: 'updated_at', columns: cols } })

  it('shows the saved choice and sends it back untouched', async () => {
    const { body } = await saveAfter(chosen(['id', 'name', 'updated_at']), () => {
      expect((screen.getByRole('checkbox', { name: 'copy secret' }) as HTMLInputElement).checked).toBe(false)
      expect((screen.getByRole('checkbox', { name: 'copy name' }) as HTMLInputElement).checked).toBe(true)
    })
    expect(body.read_config).toEqual({ cursor_column: 'updated_at', columns: ['id', 'name', 'updated_at'] })
  })

  it('keeps the saved list though the source no longer has the column left out', async () => {
    // Rebuilt from the table's columns it would be every column, a column added later included.
    stubCatalog()
    vi.spyOn(api, 'streamSchema').mockResolvedValue(
      schemaOf({
        columns: { id: 'integer', updated_at: 'timestamp' },
      }),
    )
    const p = chosen(['id', 'updated_at'])
    const update = vi.spyOn(api, 'updatePipeline').mockResolvedValue(p)
    renderForm(p)
    await screen.findByRole('checkbox', { name: 'copy id' })
    const save = screen.getByText('Save changes') as HTMLButtonElement
    await waitFor(() => expect(save.disabled).toBe(false))
    fireEvent.click(save)
    await waitFor(() => expect(update).toHaveBeenCalled())
    expect(update.mock.calls[0][1].read_config).toEqual({
      cursor_column: 'updated_at',
      columns: ['id', 'updated_at'],
    })
  })

  it('leaves a column out', async () => {
    const { body } = await saveAfter(pipeline(), () =>
      fireEvent.click(screen.getByRole('checkbox', { name: 'copy secret' })),
    )
    expect(body.read_config).toEqual({ cursor_column: 'updated_at', columns: ['id', 'name', 'updated_at'] })
  })

  it('copies every column again, any added later too, once none is left out', async () => {
    const { body, restart } = await saveAfter(chosen(['id', 'name', 'updated_at']), () =>
      fireEvent.click(screen.getByRole('checkbox', { name: 'copy secret' })),
    )
    expect(body.read_config).toEqual({ cursor_column: 'updated_at' })
    expect(restart).not.toHaveBeenCalled()
  })

  it('offers to restart from the beginning when a column is copied again, and restarts if asked', async () => {
    const { restart } = await saveAfter(chosen(['id', 'name', 'updated_at']), () => {
      fireEvent.click(screen.getByRole('checkbox', { name: 'copy secret' }))
      fireEvent.click(screen.getByRole('switch', { name: 'Restart from the beginning after saving' }))
      expect(
        screen.getByText(/so the rows already copied get secret\. Reads the whole table again\./),
      ).toBeInTheDocument()
    })
    expect(restart).toHaveBeenCalledWith('p1', { from: 'start' })
  })

  it('says the column is saved but the restart is not when a run started in between', async () => {
    stubCatalog()
    vi.spyOn(api, 'streamSchema').mockResolvedValue(schemaOf({ columns }))
    const p = chosen(['id', 'name', 'updated_at'])
    vi.spyOn(api, 'updatePipeline').mockResolvedValue(p)
    vi.spyOn(api, 'setRestart').mockRejectedValue(new ApiError(409, 'Pipeline has a run in progress'))
    const onSaved = vi.fn()
    renderForm(p, onSaved)
    fireEvent.click(await screen.findByRole('checkbox', { name: 'copy secret' }))
    fireEvent.click(screen.getByRole('switch', { name: 'Restart from the beginning after saving' }))
    fireEvent.click(await enabled(screen.getByText('Save changes')))
    expect(await screen.findByRole('alert')).toHaveTextContent(
      /saved, but not set to restart from the beginning: Pipeline has a run in progress/,
    )
    expect(onSaved).toHaveBeenCalled()
  })

  it('offers no restart under APPEND, which leaves a row it has alone, and says so', async () => {
    const p = { ...chosen(['id', 'name', 'updated_at']), write_mode: 'APPEND' } as Pipeline
    const { restart } = await saveAfter(p, () => {
      fireEvent.click(screen.getByRole('checkbox', { name: 'copy secret' }))
      expect(screen.queryByRole('switch', { name: 'Restart from the beginning after saving' })).toBeNull()
      expect(screen.getByText(/The rows already copied stay without secret/)).toBeInTheDocument()
    })
    expect(restart).not.toHaveBeenCalled()
  })

  it('says nothing of rows left without it under FULL_LOAD and REPLACE, which rewrites them', async () => {
    const p = {
      ...chosen(['id', 'name', 'updated_at']),
      read_strategy: 'FULL_LOAD',
      write_mode: 'REPLACE',
    } as Pipeline
    const { restart } = await saveAfter(p, () => {
      fireEvent.click(screen.getByRole('checkbox', { name: 'copy secret' }))
      expect(screen.queryByText(/stay without/)).toBeNull()
      expect(screen.queryByRole('switch', { name: 'Restart from the beginning after saving' })).toBeNull()
    })
    expect(restart).not.toHaveBeenCalled()
  })

  it('sends a column that becomes both the key and the cursor once', async () => {
    const p = pipeline({
      primary_key_columns: ['updated_at'],
      read_config: { cursor_column: 'updated_at', columns: ['id', 'name'] },
    })
    const { body } = await saveAfter(p)
    expect(body.read_config).toEqual({ cursor_column: 'updated_at', columns: ['id', 'name', 'updated_at'] })
  })

  it('keeps the key and the cursor copied', async () => {
    stubCatalog()
    vi.spyOn(api, 'streamSchema').mockResolvedValue(schemaOf({ columns }))
    renderForm(pipeline())
    for (const c of ['id', 'updated_at']) {
      const box = (await screen.findByRole('checkbox', { name: `copy ${c}` })) as HTMLInputElement
      expect(box.checked && box.disabled).toBe(true)
    }
  })
})

describe('PipelineEditForm data loss (#264)', () => {
  const columns = { id: 'integer', at: 'timestamp(7) without time zone', updated_at: 'timestamp' }
  const loss = {
    column: 'at',
    kind: 'FRACTION_CUT' as const,
    from: 'timestamp(7) without time zone',
    to: 'timestamp(6) without time zone',
    key: true,
  }
  const keyBox = (name: string) => screen.findByRole('checkbox', { name: `use ${name} in primary key` })

  it('asks what a changed key loses, and saves only once it is accepted', async () => {
    stubCatalog()
    vi.spyOn(api, 'streamSchema').mockResolvedValue(schemaOf({ columns }))
    const check = vi
      .spyOn(api, 'validatePipeline')
      .mockResolvedValue({ valid: true, errors: [], data_loss: [loss] })
    const update = vi.spyOn(api, 'updatePipeline').mockResolvedValue(pipeline())
    renderForm(pipeline())

    fireEvent.click(await keyBox('at'))
    expect(await screen.findByText('1 column will lose data at the destination')).toBeInTheDocument()
    expect(check.mock.calls[0][0]).toMatchObject({ pipeline_id: 'p1', primary_key_columns: ['id', 'at'] })
    expect(screen.getByText('Save changes')).toBeDisabled()
    expect(screen.getByText('Accept the data loss to save.')).toBeInTheDocument()

    fireEvent.click(screen.getByRole('switch', { name: 'Accept the data loss' }))
    fireEvent.click(await enabled(screen.getByText('Save changes')))
    await waitFor(() => expect(update).toHaveBeenCalled())
    expect(update.mock.calls[0][1]).toMatchObject({ acknowledged_data_loss: [loss] })
  })

  it('does not ask again for a loss the pipeline already has accepted', async () => {
    stubCatalog()
    vi.spyOn(api, 'streamSchema').mockResolvedValue(schemaOf({ columns }))
    vi.spyOn(api, 'validatePipeline').mockResolvedValue({ valid: true, errors: [], data_loss: [loss] })
    const update = vi.spyOn(api, 'updatePipeline').mockResolvedValue(pipeline())
    renderForm(
      pipeline({ data_loss_acknowledged: [{ ...loss, by: 'ada@example.com', at: '2026-12-01T00:00:00Z' }] }),
    )

    fireEvent.click(await keyBox('at'))
    fireEvent.click(await enabled(screen.getByText('Save changes')))
    await waitFor(() => expect(update).toHaveBeenCalled())
    expect(screen.queryByRole('switch', { name: 'Accept the data loss' })).toBeNull()
    expect(update.mock.calls[0][1]).not.toHaveProperty('acknowledged_data_loss')
  })

  it('asks nothing for an edit that changes neither the key nor the columns copied', async () => {
    stubCatalog()
    vi.spyOn(api, 'streamSchema').mockResolvedValue(schemaOf({ columns }))
    const check = vi.spyOn(api, 'validatePipeline')
    const update = vi.spyOn(api, 'updatePipeline').mockResolvedValue(pipeline())
    renderForm(pipeline())

    await keyBox('at')
    fireEvent.change(screen.getByLabelText(/^Name/), { target: { value: 'Renamed' } })
    fireEvent.click(screen.getByText('Save changes'))
    await waitFor(() => expect(update).toHaveBeenCalled())
    expect(check).not.toHaveBeenCalled()
  })

  it('saves when the check could not run, and says so', async () => {
    stubCatalog()
    vi.spyOn(api, 'streamSchema').mockResolvedValue(schemaOf({ columns }))
    vi.spyOn(api, 'validatePipeline').mockRejectedValue(new ApiError(502, 'no answer'))
    const update = vi.spyOn(api, 'updatePipeline').mockResolvedValue(pipeline())
    renderForm(pipeline())

    fireEvent.click(await keyBox('at'))
    expect(await screen.findByText(/The data-loss check could not run/)).toBeInTheDocument()
    fireEvent.click(await enabled(screen.getByText('Save changes')))
    await waitFor(() => expect(update).toHaveBeenCalled())
  })
})
