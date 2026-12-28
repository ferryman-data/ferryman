import { behaviorName } from '../lib/behaviorTags'
import { act, cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { signInAs } from '../test/signIn'
import { useEffect } from 'react'
import { MemoryRouter, Route, Routes, useLocation } from 'react-router-dom'
import Wizard from './Wizard'
import { DRAFT_KEY } from './draft'
import { BLOB_READ_SCHEMA } from '../test/readSchema'
import { ToastProvider } from '../toast/ToastContext'
import { api, type CatalogOptions, type Connection, type ConnectorCatalogEntry } from '../api/client'

afterEach(() => {
  vi.restoreAllMocks()
  sessionStorage.clear()
})
beforeEach(() => {
  signInAs('ADMIN')
})

let location = ''
function LocationProbe() {
  const { pathname, search } = useLocation()
  useEffect(() => {
    location = pathname + search
  }, [pathname, search])
  return null
}

// A draft as the signed-in user (signInAs: u1) left it.
function seedDraft(draft: object) {
  sessionStorage.setItem(DRAFT_KEY, JSON.stringify({ ...draft, owner: 'u1:t1' }))
}

// What the wizard was given as onDone, for the tests that ask whether it was called.
const done = vi.fn()

function renderWizard(at = '/pipelines/new', onCancel = () => {}) {
  return render(
    <ToastProvider>
      <MemoryRouter initialEntries={[at]}>
        <Routes>
          <Route path="/pipelines/new" element={<Wizard onDone={done} onCancel={onCancel} />} />
        </Routes>
        <LocationProbe />
      </MemoryRouter>
    </ToastProvider>,
  )
}

const options: CatalogOptions = {
  read_strategies: [
    { value: 'FULL_LOAD', description: 'whole table' },
    { value: 'INCREMENTAL', description: 'past a cursor' },
    { value: 'CDC', description: 'change stream' },
  ],
  write_modes: [
    { value: 'APPEND', description: 'insert only' },
    { value: 'MERGE', description: 'upsert' },
    { value: 'REPLACE', description: 'truncate and load' },
  ],
  delete_strategies: [
    { value: 'HARD_DELETE', description: 'remove' },
    { value: 'SOFT_DELETE', description: 'mark' },
    { value: 'IGNORE', description: 'keep' },
  ],
  type_change_policies: [
    { value: 'STOP', description: 'stop' },
    { value: 'REBUILD', description: 'rebuild' },
  ],
  schedule_types: [{ value: 'MANUAL', description: 'on demand' }],
  run_statuses: [{ value: 'SUCCEEDED', description: 'ok' }],
  run_timeout_default_seconds: 86400,
  constraints: {
    read_strategy_forces_write_mode: { CDC: 'MERGE' },
    write_mode_requires_read_strategy: { REPLACE: ['FULL_LOAD'] },
    delete_strategy_requires_read_strategy: {
      HARD_DELETE: ['FULL_LOAD', 'CDC'],
      SOFT_DELETE: ['FULL_LOAD'],
    },
    delete_strategy_requires_write_mode: { SOFT_DELETE: ['MERGE'] },
    primary_key_required: true,
  },
}

const connections: Connection[] = [
  {
    id: 's1',
    name: 'pg-src',
    roles: ['source'],
    connector: 'postgres',
    database_key: 's1',
    config: {},
    access_teams: null,
    cloud_credential: null,
    usable: true,
  },
  {
    id: 's2',
    name: 'sql-src',
    roles: ['source'],
    connector: 'azuresql',
    database_key: 's2',
    config: {},
    access_teams: null,
    cloud_credential: null,
    usable: true,
  },
  {
    id: 'd1',
    name: 'pg-dst',
    roles: ['destination'],
    connector: 'postgres',
    database_key: 'd1',
    config: {},
    access_teams: null,
    cloud_credential: null,
    usable: true,
  },
]

const connectors: ConnectorCatalogEntry[] = [
  {
    name: 'postgres',
    display_name: 'PostgreSQL',
    role: 'source',
    config_schema: {},
    supported_strategies: ['FULL_LOAD', 'INCREMENTAL', 'CDC'],
    cdc_prerequisites: ['wal_level = logical on the source server.'],
  },
  // Azure SQL has no CDC — the read strategy must not be offered for it at all.
  {
    name: 'azuresql',
    display_name: 'SQL Server / Azure SQL',
    role: 'source',
    config_schema: {},
    supported_strategies: ['FULL_LOAD', 'INCREMENTAL'],
  },
  {
    name: 'postgres',
    display_name: 'PostgreSQL',
    role: 'destination',
    config_schema: {},
    supported_write_modes: ['APPEND', 'MERGE', 'REPLACE'],
    supported_delete_strategies: ['HARD_DELETE', 'SOFT_DELETE', 'IGNORE'],
  },
]

beforeEach(() => {
  vi.spyOn(api, 'listConnections').mockResolvedValue(connections)
  vi.spyOn(api, 'catalogConnectors').mockResolvedValue(connectors)
  vi.spyOn(api, 'catalogOptions').mockResolvedValue(options)
  vi.spyOn(api, 'listStreams').mockResolvedValue({ streams: ['orders'], pipelines: {} })
  vi.spyOn(api, 'streamSchema').mockResolvedValue({
    stream: 'orders',
    columns: { id: 'integer', name: 'text' },
    not_null: [],
    primary_key: [],
    sampled: false,
    cdc: true,
  })
  vi.spyOn(api, 'validatePipeline').mockResolvedValue({ valid: true, errors: [] })
})

// The Select is a custom listbox portaled to <body>. Target each one via its own label —
// matching triggers by their placeholder text is ambiguous, since source and destination
// share one — and wait for the options to arrive, because the trigger mounts before the
// data behind it has loaded.
async function choose(labelText: string, optionText: string) {
  let trigger: HTMLElement | undefined
  await waitFor(() => {
    const label = [...document.querySelectorAll('label')].find((l) => l.textContent?.startsWith(labelText))
    trigger = label?.querySelector('button[role=combobox]') as HTMLElement | undefined
    expect(trigger).toBeTruthy()
    // A Select whose choices are still loading is there, but can't be opened yet.
    expect(trigger).toBeEnabled()
  })
  fireEvent.click(trigger as HTMLElement)

  let opt: HTMLElement | undefined
  await waitFor(() => {
    opt = [...document.querySelectorAll<HTMLElement>('[role=option]')].find(
      (o) => o.textContent === optionText,
    )
    expect(opt).toBeTruthy()
  })
  fireEvent.click(opt as HTMLElement)
}

function offered(group: string): string[] {
  return [...document.querySelectorAll<HTMLInputElement>('.option-card input')]
    .filter((i) => i.name === group)
    .map((i) => i.closest('label')?.querySelector('.t')?.textContent ?? '')
}

function selected(group: string): string | undefined {
  return [...document.querySelectorAll<HTMLInputElement>('.option-card input:checked')]
    .filter((i) => i.name === group)
    .map((i) => i.closest('label')?.querySelector('.t')?.textContent ?? '')[0]
}

function pick(group: string, value: string) {
  const el = [...document.querySelectorAll<HTMLInputElement>('.option-card input')].find(
    (i) => i.name === group && i.closest('label')?.querySelector('.t')?.textContent === behaviorName(value),
  )
  fireEvent.click(el as HTMLElement)
}

const keyBox = () => document.querySelector('table input[aria-label$="in primary key"]') as HTMLInputElement
const nextButton = () => screen.getByText('Next') as HTMLButtonElement

async function toKeyStep(sourceName = 'pg-src') {
  renderWizard()
  await screen.findByRole('heading', { name: 'Route' })
  await choose(
    'Source connection',
    `${sourceName} (${sourceName === 'pg-src' ? 'PostgreSQL' : 'SQL Server / Azure SQL'})`,
  )
  await choose('Table / stream', 'orders')
  await choose('Destination connection', 'pg-dst (PostgreSQL)')
  fireEvent.click(nextButton())
  await screen.findByRole('heading', { name: 'Columns & key' })
}

// Ticks the table's first column as the key, then goes on to Behavior.
async function pickKeyAndGoOn() {
  await waitFor(() => expect(keyBox()).toBeTruthy())
  if (!keyBox().checked) fireEvent.click(keyBox())
  await waitFor(() => expect(nextButton().disabled).toBe(false))
  fireEvent.click(nextButton())
}

async function toBehaviorStep(sourceName = 'pg-src') {
  await toKeyStep(sourceName)
  await pickKeyAndGoOn()
  await screen.findByRole('heading', { name: 'Behavior' })
}

describe('Wizard behavior step — only available options are offered', () => {
  it('hides a read strategy the source does not support', async () => {
    await toBehaviorStep('sql-src')
    await waitFor(() => expect(offered('read')).toEqual(['Full load', 'Incremental']))
    expect(offered('read')).not.toContain('CDC')
  })

  it('offers CDC when the source supports it', async () => {
    await toBehaviorStep()
    await waitFor(() => expect(offered('read')).toContain('CDC'))
  })

  it('narrows write mode and delete handling to the read strategy', async () => {
    await toBehaviorStep()
    await waitFor(() => expect(offered('write').length).toBe(3))

    pick('read', 'INCREMENTAL')
    await waitFor(() => expect(offered('write')).toEqual(['Append', 'Merge']))
    // HARD_DELETE and SOFT_DELETE both need a complete snapshot.
    expect(offered('delete')).toEqual(['Ignore'])
  })

  it('moves a selection that is no longer offered', async () => {
    await toBehaviorStep()
    await waitFor(() => expect(offered('delete').length).toBe(3))

    pick('delete', 'HARD_DELETE')
    await waitFor(() => expect(selected('delete')).toBe('Hard delete'))

    pick('read', 'INCREMENTAL')
    await waitFor(() => expect(selected('delete')).toBe('Ignore'))
  })

  it('retires SOFT_DELETE when the write mode leaves MERGE, without hiding write modes', async () => {
    await toBehaviorStep()
    await waitFor(() => expect(offered('delete')).toContain('Soft delete'))

    pick('write', 'MERGE')
    pick('delete', 'SOFT_DELETE')
    await waitFor(() => expect(selected('delete')).toBe('Soft delete'))

    pick('write', 'APPEND')
    // The delete strategy adapts; every write mode stays reachable so there is no dead end.
    await waitFor(() => expect(offered('delete')).not.toContain('Soft delete'))
    expect(offered('write')).toEqual(['Append', 'Merge', 'Replace'])
    expect(selected('delete')).not.toBe('Soft delete')
  })

  it("shows the source connector's CDC prerequisites when CDC is picked", async () => {
    await toBehaviorStep()
    await waitFor(() => expect(offered('read')).toContain('CDC'))
    expect(screen.queryByRole('note')).toBeNull()
    pick('read', 'CDC')
    expect(await screen.findByRole('note')).toHaveTextContent('wal_level = logical on the source server.')
  })

  it('forces MERGE for CDC', async () => {
    await toBehaviorStep()
    await waitFor(() => expect(offered('read')).toContain('CDC'))

    pick('read', 'CDC')
    await waitFor(() => expect(offered('write')).toEqual(['Merge']))
  })
})

describe('Wizard gating', () => {
  it('says when the source has nothing to read, rather than appearing frozen', async () => {
    vi.spyOn(api, 'listStreams').mockResolvedValue({ streams: [], pipelines: {} })
    renderWizard()
    await choose('Source connection', 'pg-src (PostgreSQL)')
    expect(await screen.findByText('Nothing to read in this connection.')).toBeInTheDocument()
  })

  it('blocks Next on the route step until source, stream and destination are set', async () => {
    renderWizard()
    await screen.findByRole('heading', { name: 'Route' })
    expect((screen.getByText('Next') as HTMLButtonElement).disabled).toBe(true)

    await choose('Source connection', 'pg-src (PostgreSQL)')
    await choose('Table / stream', 'orders')
    expect((screen.getByText('Next') as HTMLButtonElement).disabled).toBe(true)

    await choose('Destination connection', 'pg-dst (PostgreSQL)')
    await waitFor(() => expect((screen.getByText('Next') as HTMLButtonElement).disabled).toBe(false))
  })

  // A real form, as every other: Enter in a field submits it, which moves on as Next does, and
  // only when Next could.
  it('is a form whose submit moves on only when Next could', async () => {
    renderWizard()
    await screen.findByRole('heading', { name: 'Route' })
    const next = screen.getByText('Next') as HTMLButtonElement
    expect(next.type).toBe('submit')
    const form = next.closest('form')!
    fireEvent.submit(form)
    expect(screen.getByRole('heading', { level: 2, name: 'Route' })).toBeInTheDocument()

    await choose('Source connection', 'pg-src (PostgreSQL)')
    await choose('Table / stream', 'orders')
    await choose('Destination connection', 'pg-dst (PostgreSQL)')
    await waitFor(() => expect(next.disabled).toBe(false))
    fireEvent.submit(form)
    expect(await screen.findByRole('heading', { level: 2, name: 'Columns & key' })).toBeInTheDocument()
  })

  it('blocks Next on the key step until a primary key is chosen', async () => {
    await toKeyStep()
    await waitFor(() => expect(keyBox()).toBeTruthy())
    expect(nextButton().disabled).toBe(true)

    fireEvent.click(keyBox())
    await waitFor(() => expect(nextButton().disabled).toBe(false))
  })

  it('says what is missing while Next is disabled', async () => {
    // UX-18: Next went dim with no word on why.
    await toKeyStep()
    await waitFor(() => expect(keyBox()).toBeTruthy())
    const why = await screen.findByText('Pick at least one primary-key column.')
    expect(nextButton()).toHaveAttribute('aria-describedby', why.id)
    fireEvent.click(keyBox())
    await waitFor(() => expect(nextButton()).not.toBeDisabled())
    expect(nextButton()).not.toHaveAttribute('aria-describedby')

    fireEvent.click(nextButton())
    await screen.findByRole('heading', { name: 'Behavior' })
    await waitFor(() => expect(offered('read').length).toBeGreaterThan(0))
    pick('read', 'INCREMENTAL')
    expect(await screen.findByText('Pick a cursor column for Incremental.')).toBeInTheDocument()

    pick('read', 'FULL_LOAD')
    await waitFor(() => expect(nextButton()).not.toBeDisabled())
    expect(screen.queryByText(/^Pick /)).toBeNull()
  })

  it('names the first missing route choice', async () => {
    renderWizard()
    expect(await screen.findByText('Pick a source connection.')).toBeInTheDocument()
    await choose('Source connection', 'pg-src (PostgreSQL)')
    expect(await screen.findByText('Pick a table.')).toBeInTheDocument()
  })

  it('requires a cursor column for INCREMENTAL', async () => {
    await toBehaviorStep()
    await waitFor(() => expect(offered('read').length).toBeGreaterThan(0))
    await waitFor(() => expect(nextButton().disabled).toBe(false))

    pick('read', 'INCREMENTAL')
    await waitFor(() => expect((screen.getByText('Next') as HTMLButtonElement).disabled).toBe(true))
  })
})

describe('Wizard going Back to change the route', () => {
  // H-12: after Back + a different source/table, the old read strategy, primary key and
  // cursor stayed selected (invisibly) and were submitted. CDC got a 400; a stale primary
  // key was accepted and every run ended CONFIG_ERROR.
  beforeEach(() => {
    vi.spyOn(api, 'listStreams').mockImplementation(async (id: string) => ({
      streams: id === 's1' ? ['orders'] : ['customers'],
      pipelines: {},
    }))
    vi.spyOn(api, 'streamSchema').mockImplementation(async (_id: string, s: string) => {
      const columns: Record<string, string> =
        s === 'orders' ? { id: 'integer', name: 'text' } : { cust_id: 'integer', email: 'text' }
      return { stream: s, columns, not_null: [], primary_key: [], sampled: false, cdc: true }
    })
  })

  // Lands on the new table's key step, after CDC and a key were chosen for the old one.
  async function chooseCdcThenSwitchToAzure() {
    await toBehaviorStep()
    await waitFor(() => expect(offered('read')).toContain('CDC'))
    pick('read', 'CDC')
    await waitFor(() => expect(nextButton().disabled).toBe(false))

    fireEvent.click(screen.getByText('Back'))
    await screen.findByRole('heading', { name: 'Columns & key' })
    fireEvent.click(screen.getByText('Back'))
    await screen.findByRole('heading', { name: 'Route' })
    await choose('Source connection', 'sql-src (SQL Server / Azure SQL)')
    await choose('Table / stream', 'customers')
    await waitFor(() => expect(nextButton().disabled).toBe(false))
    fireEvent.click(nextButton())
    await screen.findByRole('heading', { name: 'Columns & key' })
  }

  async function switchToAzureAndGoOn() {
    await chooseCdcThenSwitchToAzure()
    await pickKeyAndGoOn()
    await screen.findByRole('heading', { name: 'Behavior' })
    await waitFor(() => expect(offered('read')).toEqual(['Full load', 'Incremental']))
  }

  it("does not offer the previous table's columns while the new table's schema is unavailable", async () => {
    // Picking another table cleared the primary key and cursor but kept the old columns, so
    // when the new schema failed (or hadn't arrived) a key from the old table could be picked
    // and passed the "exists in this table" check; the server then ended every run CONFIG_ERROR.
    vi.spyOn(api, 'listStreams').mockResolvedValue({ streams: ['orders', 'customers'], pipelines: {} })
    vi.spyOn(api, 'streamSchema').mockImplementation(async (_id: string, s: string) => {
      if (s === 'customers') throw new Error('schema unavailable')
      return {
        stream: s,
        columns: { id: 'integer', name: 'text' },
        not_null: [],
        primary_key: [],
        sampled: false,
        cdc: true,
      }
    })
    await toKeyStep()
    await waitFor(() =>
      expect(document.querySelectorAll('table input[aria-label$="in primary key"]').length).toBe(2),
    )

    fireEvent.click(screen.getByText('Back'))
    await screen.findByRole('heading', { name: 'Route' })
    await choose('Table / stream', 'customers')
    fireEvent.click(nextButton())
    await screen.findByRole('heading', { name: 'Columns & key' })

    expect(document.querySelectorAll('table input[aria-label$="in primary key"]').length).toBe(0)
  })

  it('moves the read strategy to one the new source supports', async () => {
    await switchToAzureAndGoOn()
    expect(selected('read')).toBe('Full load')
  })

  it('clears the primary key chosen for the previous table', async () => {
    await chooseCdcThenSwitchToAzure()
    const boxes = [
      ...document.querySelectorAll<HTMLInputElement>('table input[aria-label$="in primary key"]'),
    ]
    expect(boxes.some((b) => b.checked)).toBe(false)
    expect(nextButton().disabled).toBe(true)
  })

  it('moves focus to the new step heading so the step change is announced', async () => {
    // L-27: changing step left focus on a button that no longer existed.
    await chooseCdcThenSwitchToAzure()
    expect(document.activeElement).toHaveTextContent('Columns & key')
    expect(document.activeElement?.tagName).toBe('H2')
  })

  it('sends the table to pre-flight so the source itself is checked', async () => {
    // UX-05: without the stream, pre-flight could only check the strategy matrix and said
    // "passed" for a primary key the first run then rejected.
    await switchToAzureAndGoOn()
    await waitFor(() => expect(nextButton().disabled).toBe(false))
    fireEvent.click(nextButton())
    await waitFor(() => expect(api.validatePipeline).toHaveBeenCalled())
    expect(vi.mocked(api.validatePipeline).mock.calls[0][0]).toMatchObject({
      stream: 'customers',
      read_config: null,
    })
  })

  it('does nothing with a create answered after the wizard was left', async () => {
    // A switch of organization remounts the shell: the old wizard's answer must not dismiss the
    // wizard opened since, nor clear a draft.
    let answer: (v: never) => void = () => {}
    const create = vi
      .spyOn(api, 'createPipeline')
      .mockReturnValue(new Promise((resolve) => (answer = resolve)))
    done.mockClear()
    await switchToAzureAndGoOn()
    await waitFor(() => expect(nextButton().disabled).toBe(false))
    fireEvent.click(nextButton())
    fireEvent.click(await screen.findByText('Create pipeline'))
    await waitFor(() => expect(create).toHaveBeenCalled())
    cleanup()
    await act(async () => answer({} as never))
    expect(done).not.toHaveBeenCalled()
    expect(sessionStorage.getItem(DRAFT_KEY)).not.toBeNull()
  })

  it('refuses a blank name and trims the one it sends', async () => {
    // L-26: the wizard checked !name, so "   " was accepted; the edit form trimmed.
    const create = vi.spyOn(api, 'createPipeline').mockResolvedValue({} as never)
    await switchToAzureAndGoOn()
    await waitFor(() => expect(nextButton().disabled).toBe(false))
    fireEvent.click(nextButton())
    const button = (await screen.findByText('Create pipeline')) as HTMLButtonElement
    fireEvent.change(screen.getByLabelText(/Pipeline name/), { target: { value: '   ' } })
    expect(button.disabled).toBe(true)
    fireEvent.change(screen.getByLabelText(/Pipeline name/), { target: { value: '  orders  ' } })
    fireEvent.click(button)
    await waitFor(() => expect(create).toHaveBeenCalled())
    expect(create.mock.calls[0][0].name).toBe('orders')
  })

  it('sends the lineage columns chosen on the Behavior step, to pre-flight and to create', async () => {
    // #451: opt-in, none unless a switch is turned on.
    const create = vi.spyOn(api, 'createPipeline').mockResolvedValue({} as never)
    await switchToAzureAndGoOn()
    fireEvent.click(screen.getByRole('switch', { name: 'When each row first arrived' }))
    await waitFor(() => expect(nextButton().disabled).toBe(false))
    fireEvent.click(nextButton())
    expect(await screen.findByText('_first_seen_at')).toBeInTheDocument()
    await waitFor(() => expect(api.validatePipeline).toHaveBeenCalled())
    expect(vi.mocked(api.validatePipeline).mock.lastCall?.[0]).toMatchObject({
      lineage_columns: ['first_seen_at'],
    })
    fireEvent.click(await screen.findByText('Create pipeline'))
    await waitFor(() => expect(create).toHaveBeenCalled())
    expect(create.mock.calls[0][0].lineage_columns).toEqual(['first_seen_at'])
  })

  it('submits only choices that belong to the current route', async () => {
    const create = vi.spyOn(api, 'createPipeline').mockResolvedValue({} as never)
    await switchToAzureAndGoOn()
    await waitFor(() => expect(nextButton().disabled).toBe(false))
    fireEvent.click(nextButton())
    fireEvent.click(await screen.findByText('Create pipeline'))
    await waitFor(() => expect(create).toHaveBeenCalled())
    const body = create.mock.calls[0][0]
    expect(body).toMatchObject({
      source_connection_id: 's2',
      stream: 'customers',
      read_strategy: 'FULL_LOAD',
      primary_key_columns: ['cust_id'],
      read_config: null,
    })
    // No limit picked: the pipeline follows the deployment's default.
    expect(body).not.toHaveProperty('run_timeout_seconds')
    expect(body.lineage_columns).toEqual([])
  })

  it('sends the time limit picked on the schedule step', async () => {
    const create = vi.spyOn(api, 'createPipeline').mockResolvedValue({} as never)
    await switchToAzureAndGoOn()
    await waitFor(() => expect(nextButton().disabled).toBe(false))
    fireEvent.click(nextButton())
    await screen.findByText('Create pipeline')
    fireEvent.click(
      within(screen.getByRole('group', { name: 'Stop a run after' })).getByRole('button', { name: '6h' }),
    )
    fireEvent.click(screen.getByText('Create pipeline'))
    await waitFor(() => expect(create).toHaveBeenCalled())
    expect(create.mock.calls[0][0]).toMatchObject({ run_timeout_seconds: 21600 })
  })

  it('sends the retries set on the schedule step, three a minute apart unless changed', async () => {
    const create = vi.spyOn(api, 'createPipeline').mockResolvedValue({} as never)
    await switchToAzureAndGoOn()
    await waitFor(() => expect(nextButton().disabled).toBe(false))
    fireEvent.click(nextButton())
    await screen.findByText('Create pipeline')
    fireEvent.change(screen.getByLabelText('Retries after a failure'), { target: { value: '5' } })
    fireEvent.click(
      within(screen.getByRole('group', { name: 'First retry after' })).getByRole('button', { name: '15m' }),
    )
    fireEvent.click(screen.getByText('Create pipeline'))
    await waitFor(() => expect(create).toHaveBeenCalled())
    expect(create.mock.calls[0][0]).toMatchObject({ max_retries: 5, retry_delay_seconds: 900 })
  })

  it('blocks Create while the last retry would wait over a day', async () => {
    await switchToAzureAndGoOn()
    await waitFor(() => expect(nextButton().disabled).toBe(false))
    fireEvent.click(nextButton())
    await screen.findByText('Create pipeline')
    fireEvent.change(screen.getByLabelText('Retries after a failure'), { target: { value: '10' } })
    fireEvent.click(
      within(screen.getByRole('group', { name: 'First retry after' })).getByRole('button', { name: '1h' }),
    )
    expect((screen.getByText('Create pipeline').closest('button') as HTMLButtonElement).disabled).toBe(true)
  })
})

describe('Wizard cursor column', () => {
  // A folder of files is read again by when each file changed: that is its only cursor, so it
  // is the cursor without being picked.
  it('takes the only cursor column a source can follow', async () => {
    vi.mocked(api.streamSchema).mockResolvedValue({
      stream: 'orders',
      columns: { id: 'text', _file_modified_at: 'timestamp with time zone' },
      not_null: [],
      primary_key: [],
      sampled: false,
      cdc: true,
      cursor_columns: ['_file_modified_at'],
    })
    const create = vi.spyOn(api, 'createPipeline').mockResolvedValue({} as never)
    await toBehaviorStep('sql-src')
    await waitFor(() => expect(offered('read')).toContain('Incremental'))
    pick('read', 'INCREMENTAL')
    expect(await screen.findByRole('combobox', { name: /Cursor column/ })).toHaveTextContent(
      '_file_modified_at',
    )
    await waitFor(() => expect((screen.getByText('Next') as HTMLButtonElement).disabled).toBe(false))
    fireEvent.click(screen.getByText('Next'))
    fireEvent.click(await screen.findByText('Create pipeline'))
    await waitFor(() => expect(create).toHaveBeenCalled())
    expect(create.mock.calls[0][0].read_config).toEqual({ cursor_column: '_file_modified_at' })
  })

  it('checks and sends the rows per run of an INCREMENTAL read, and drops it for another', async () => {
    vi.mocked(api.streamSchema).mockResolvedValue({
      stream: 'orders',
      columns: { id: 'text', updated_at: 'timestamp with time zone' },
      not_null: [],
      primary_key: [],
      sampled: false,
      cdc: true,
      cursor_columns: ['updated_at'],
    })
    const validate = vi.spyOn(api, 'validatePipeline').mockResolvedValue({ valid: true, errors: [] })
    const create = vi.spyOn(api, 'createPipeline').mockResolvedValue({} as never)
    await toBehaviorStep('sql-src')
    await waitFor(() => expect(offered('read')).toContain('Incremental'))
    pick('read', 'INCREMENTAL')
    fireEvent.change(await screen.findByRole('spinbutton', { name: 'Rows per run' }), {
      target: { value: '1000000' },
    })
    await waitFor(() => expect((screen.getByText('Next') as HTMLButtonElement).disabled).toBe(false))
    fireEvent.click(screen.getByText('Next'))
    await waitFor(() => expect(validate).toHaveBeenCalled())
    expect(validate.mock.calls.at(-1)?.[0]).toMatchObject({ max_rows_per_run: 1000000 })
    fireEvent.click(await screen.findByText('Create pipeline'))
    await waitFor(() => expect(create).toHaveBeenCalled())
    expect(create.mock.calls[0][0]).toMatchObject({ read_strategy: 'INCREMENTAL', max_rows_per_run: 1000000 })

    fireEvent.click(screen.getByText('Back'))
    pick('read', 'FULL_LOAD')
    await waitFor(() => expect((screen.getByText('Next') as HTMLButtonElement).disabled).toBe(false))
    fireEvent.click(screen.getByText('Next'))
    await waitFor(() => expect(validate).toHaveBeenCalledTimes(2))
    expect(validate.mock.calls[1][0]).not.toHaveProperty('max_rows_per_run')
  })

  it('creates only once the data loss pre-flight named is accepted, and sends it', async () => {
    // #264: a destination that holds less than the source, named before the pipeline exists.
    const loss = {
      column: 'id',
      kind: 'FRACTION_CUT' as const,
      from: 'timestamp(7) without time zone',
      to: 'timestamp without time zone',
      key: true,
    }
    vi.spyOn(api, 'validatePipeline').mockResolvedValue({ valid: true, errors: [], data_loss: [loss] })
    const create = vi.spyOn(api, 'createPipeline').mockResolvedValue({} as never)
    await toBehaviorStep('sql-src')
    await waitFor(() => expect((screen.getByText('Next') as HTMLButtonElement).disabled).toBe(false))
    fireEvent.click(screen.getByText('Next'))
    const accept = await screen.findByRole('switch', { name: 'Accept the data loss' })
    expect(screen.getByText('Accept the data loss to create the pipeline.')).toBeInTheDocument()
    fireEvent.click(screen.getByText('Create pipeline'))
    expect(create).not.toHaveBeenCalled()
    fireEvent.click(accept)
    fireEvent.click(screen.getByText('Create pipeline'))
    await waitFor(() => expect(create).toHaveBeenCalled())
    expect(create.mock.calls[0][0].acknowledged_data_loss).toEqual([loss])
  })

  it('waits for pre-flight before creating: what the destination loses is not known until then', async () => {
    let answer: (r: { valid: boolean; errors: string[] }) => void = () => {}
    vi.spyOn(api, 'validatePipeline').mockImplementation(() => new Promise((resolve) => (answer = resolve)))
    const create = vi.spyOn(api, 'createPipeline').mockResolvedValue({} as never)
    await toBehaviorStep('sql-src')
    await waitFor(() => expect((screen.getByText('Next') as HTMLButtonElement).disabled).toBe(false))
    fireEvent.click(screen.getByText('Next'))
    expect(await screen.findByText('Waiting for the pre-flight check.')).toBeInTheDocument()
    fireEvent.click(screen.getByText('Create pipeline'))
    expect(create).not.toHaveBeenCalled()
    await act(async () => answer({ valid: true, errors: [] }))
    fireEvent.click(screen.getByText('Create pipeline'))
    await waitFor(() => expect(create).toHaveBeenCalled())
  })

  it('asks again when a later answer to the same request names more data loss', async () => {
    const one = {
      column: 'id',
      kind: 'FRACTION_CUT' as const,
      from: 'timestamp(7) without time zone',
      to: 'timestamp without time zone',
      key: true,
    }
    const two = { ...one, column: 'amount', kind: 'NUMERIC_ROUNDED' as const, key: false }
    const validate = vi
      .spyOn(api, 'validatePipeline')
      .mockResolvedValueOnce({ valid: true, errors: [], data_loss: [one] })
      .mockResolvedValue({ valid: true, errors: [], data_loss: [one, two] })
    await toBehaviorStep('sql-src')
    await waitFor(() => expect((screen.getByText('Next') as HTMLButtonElement).disabled).toBe(false))
    fireEvent.click(screen.getByText('Next'))
    fireEvent.click(await screen.findByRole('switch', { name: 'Accept the data loss' }))
    expect(screen.queryByText('Accept the data loss to create the pipeline.')).not.toBeInTheDocument()
    fireEvent.click(screen.getByText('Back'))
    fireEvent.click(screen.getByText('Next'))
    await waitFor(() => expect(validate).toHaveBeenCalledTimes(2))
    expect(await screen.findByText('Accept the data loss to create the pipeline.')).toBeInTheDocument()
    expect(screen.getByRole('switch', { name: 'Accept the data loss' })).not.toBeChecked()
  })

  // A table with no cursor columns can't be followed (a Delta table with no
  // column that orders).
  it('does not offer INCREMENTAL for a table that has no cursor column', async () => {
    vi.mocked(api.streamSchema).mockResolvedValue({
      stream: 'orders',
      columns: { id: 'text', _delta_version: 'bigint' },
      not_null: [],
      primary_key: [],
      sampled: false,
      cdc: true,
      cursor_columns: [],
    })
    await toBehaviorStep('sql-src')
    await waitFor(() => expect(offered('read')).toContain('Full load'))
    expect(offered('read')).not.toContain('Incremental')
    expect(selected('read')).toBe('Full load')
  })
  // #108: a folder of files can't be read by CDC though its source can (a Delta table's change
  // feed), and pre-flight used to be the first to say so.
  it('does not offer CDC for a table the server says has no change feed, though the source can', async () => {
    vi.mocked(api.streamSchema).mockResolvedValue({
      stream: 'orders',
      columns: { id: 'text' },
      not_null: [],
      primary_key: [],
      sampled: false,
      cdc: false,
    })
    await toBehaviorStep('pg-src')
    await waitFor(() => expect(offered('read')).toContain('Incremental'))
    expect(offered('read')).not.toContain('CDC')
  })
})

describe('Wizard file settings', () => {
  // How a folder's files are read is the pipeline's choice, on the route step: the columns on
  // the next step depend on it.
  const blob: Connection = {
    id: 's3',
    name: 'blob-src',
    roles: ['source'],
    connector: 'azureblob',
    database_key: 's3',
    config: { container: 'data' },
    namespace: 'data',
    access_teams: null,
    cloud_credential: null,
    usable: true,
  }
  const lastOptions = () => vi.mocked(api.streamSchema).mock.calls.at(-1)?.[3]

  beforeEach(() => {
    vi.spyOn(api, 'listConnections').mockResolvedValue([...connections, blob])
    vi.spyOn(api, 'catalogConnectors').mockResolvedValue([
      ...connectors,
      {
        name: 'azureblob',
        display_name: 'Azure Blob Storage',
        role: 'source',
        config_schema: {},
        supported_strategies: ['FULL_LOAD', 'INCREMENTAL'],
        namespace: { key: 'container', label: 'Container', default: null },
        read_schema: BLOB_READ_SCHEMA,
      },
    ])
    // The server reads with what it is sent, and works out the format when sent nothing.
    vi.spyOn(api, 'streamSchema').mockImplementation(async (_id, stream, _ns, options) => ({
      stream,
      columns: { id: 'text' },
      not_null: [],
      primary_key: [],
      sampled: false,
      cdc: true,
      cursor_columns: ['_file_modified_at'],
      read_options: options ?? { file_format: 'csv', csv_delimiter: 'comma', csv_header: true },
    }))
  })

  it('offers the settings the folder was read with and reads the columns again when they change', async () => {
    const create = vi.spyOn(api, 'createPipeline').mockResolvedValue({} as never)
    renderWizard()
    await screen.findByRole('heading', { name: 'Route' })
    await choose('Source connection', 'blob-src (Azure Blob Storage)')
    await choose('Table / stream', 'orders')
    expect(await screen.findByRole('radio', { name: 'CSV' })).toBeChecked()
    expect(screen.getByRole('radio', { name: 'Comma (,)' })).toBeChecked()
    expect(screen.getByRole('switch', { name: 'First row names the columns' })).toBeChecked()

    fireEvent.click(screen.getByRole('radio', { name: 'Another character' }))
    expect(await screen.findByText('Enter a custom delimiter.')).toBeInTheDocument()
    fireEvent.change(screen.getByRole('textbox', { name: 'Custom delimiter' }), { target: { value: '~' } })
    await waitFor(() =>
      expect(lastOptions()).toEqual({
        file_format: 'csv',
        file_discovery: 'listing',
        csv_delimiter: 'custom',
        csv_custom_delimiter: '~',
        csv_header: true,
      }),
    )

    // Parquet has no CSV settings, and none are sent for it.
    fireEvent.click(screen.getByRole('radio', { name: 'Parquet' }))
    await waitFor(() => expect(lastOptions()).toEqual({ file_format: 'parquet', file_discovery: 'listing' }))
    expect(screen.queryByRole('radio', { name: 'Comma (,)' })).toBeNull()

    await choose('Destination connection', 'pg-dst (PostgreSQL)')
    fireEvent.click(nextButton())
    await screen.findByRole('heading', { name: 'Columns & key' })
    await pickKeyAndGoOn()
    await screen.findByRole('heading', { name: 'Behavior' })
    await waitFor(() => expect(nextButton().disabled).toBe(false))
    fireEvent.click(nextButton())
    expect(
      await screen.findByText('File format: Parquet · Find new files by: Listing the folder'),
    ).toBeInTheDocument()
    fireEvent.click(screen.getByText('Create pipeline'))
    await waitFor(() => expect(create).toHaveBeenCalled())
    expect(create.mock.calls[0][0].read_config).toEqual({
      options: { file_format: 'parquet', file_discovery: 'listing' },
    })
  })

  it('reads the columns once a setting that decides none is put right', async () => {
    renderWizard()
    await screen.findByRole('heading', { name: 'Route' })
    await choose('Source connection', 'blob-src (Azure Blob Storage)')
    await choose('Table / stream', 'orders')
    await screen.findByRole('radio', { name: 'CSV' })
    const files = () => screen.getByRole('spinbutton', { name: 'Files per run' })
    fireEvent.change(files(), { target: { value: '-1' } })
    // Its columns can't be read while another setting is refused.
    fireEvent.click(screen.getByRole('radio', { name: 'Parquet' }))
    const before = vi.mocked(api.streamSchema).mock.calls.length
    fireEvent.change(files(), { target: { value: '5' } })
    await waitFor(() => expect(vi.mocked(api.streamSchema).mock.calls.length).toBeGreaterThan(before))
    expect(lastOptions()).toMatchObject({ file_format: 'parquet', files_per_run: 5 })
  })

  it('reads again after a reload with the settings the server had found, not the defaults', async () => {
    seedDraft({
      sourceConnId: 's3',
      stream: 'orders',
      readOptions: { files_per_run: 5 },
      readOptionsRead: { file_format: 'csv', csv_delimiter: 'semicolon', csv_header: false },
    })
    renderWizard()
    await waitFor(() =>
      expect(lastOptions()).toMatchObject({
        file_format: 'csv',
        csv_delimiter: 'semicolon',
        csv_header: false,
        files_per_run: 5,
      }),
    )
  })

  it('offers no source until the connector catalog says what choosing one asks for', async () => {
    // Chosen before it, a folder source was read as a table list: the old whole-container listing.
    let answer: (c: Awaited<ReturnType<typeof api.catalogConnectors>>) => void = () => {}
    const loaded = await api.catalogConnectors()
    vi.mocked(api.catalogConnectors).mockReturnValue(new Promise((resolve) => (answer = resolve)))
    renderWizard()
    await screen.findByRole('heading', { name: 'Route' })
    const label = () =>
      [...document.querySelectorAll('label')].find((l) => l.textContent?.startsWith('Source'))
    const source = () => label()?.querySelector('button[role=combobox]') as HTMLButtonElement
    await waitFor(() => expect(api.listConnections).toHaveBeenCalled())
    expect(source()).toBeDisabled()
    await act(async () => answer(loaded))
    await waitFor(() => expect(source()).toBeEnabled())
  })

  it('takes a typed folder, and asks for folders only a level at a time when its list is opened', async () => {
    // A container can hold more folders than a list: its source says so (browsable_streams).
    const all = (await api.catalogConnectors()).map((c) =>
      c.name === 'azureblob' ? { ...c, browsable_streams: true } : c,
    )
    vi.mocked(api.catalogConnectors).mockResolvedValue(all)
    const streams = vi.mocked(api.listStreams)
    const before = streams.mock.calls.length
    const folders = vi.spyOn(api, 'listStreamFolders').mockResolvedValue({
      folders: ['sales'],
      table: false,
      whole: '*',
      cut: false,
      pipelines: {},
    })
    renderWizard()
    await screen.findByRole('heading', { name: 'Route' })
    await choose('Source connection', 'blob-src (Azure Blob Storage)')
    const field = await screen.findByRole('combobox', { name: 'Folder' })
    expect(screen.getByText('Pick a folder.')).toBeInTheDocument()
    expect(streams.mock.calls.length).toBe(before)
    expect(folders).not.toHaveBeenCalled()

    fireEvent.click(screen.getByRole('button', { name: 'Browse folders' }))
    await screen.findByRole('option', { name: 'sales/' })
    expect(folders).toHaveBeenCalledWith('s3', undefined, '', '')

    fireEvent.change(field, { target: { value: 'sales/2026/' } })
    fireEvent.blur(field)
    await waitFor(() => expect(vi.mocked(api.streamSchema).mock.calls.at(-1)?.[1]).toBe('sales/2026'))
    expect(await screen.findByRole('radio', { name: 'CSV' })).toBeChecked()
  })

  it('keeps the key from forming on columns read with other settings', async () => {
    renderWizard()
    await screen.findByRole('heading', { name: 'Route' })
    await choose('Source connection', 'blob-src (Azure Blob Storage)')
    await choose('Table / stream', 'orders')
    await choose('Destination connection', 'pg-dst (PostgreSQL)')
    fireEvent.click(nextButton())
    await screen.findByRole('heading', { name: 'Columns & key' })
    await waitFor(() => expect(keyBox()).toBeTruthy())
    fireEvent.click(keyBox())
    fireEvent.click(screen.getByText('Back'))
    await screen.findByRole('heading', { name: 'Route' })
    fireEvent.click(screen.getByRole('radio', { name: 'Semicolon (;)' }))
    await waitFor(() => expect(lastOptions()).toMatchObject({ csv_delimiter: 'semicolon' }))
    fireEvent.click(nextButton())
    await screen.findByRole('heading', { name: 'Columns & key' })
    await waitFor(() => expect(keyBox()).toBeTruthy())
    expect(keyBox().checked).toBe(false)
  })

  // A large folder is set up from a sample of its files, and the key step says so.
  it('says the columns come from a sample when the server sampled them', async () => {
    const sampled = vi.mocked(api.streamSchema).getMockImplementation()
    vi.mocked(api.streamSchema).mockImplementation(async (...args) => ({
      ...(await sampled!(...args)),
      sampled: true,
    }))
    renderWizard()
    await screen.findByRole('heading', { name: 'Route' })
    await choose('Source connection', 'blob-src (Azure Blob Storage)')
    await choose('Table / stream', 'orders')
    await choose('Destination connection', 'pg-dst (PostgreSQL)')
    fireEvent.click(nextButton())
    await screen.findByRole('heading', { name: 'Columns & key' })
    expect(await screen.findByText(/come from a sample of the folder's files/)).toBeInTheDocument()
  })

  // How new files are found decides no columns: the key stays, and the columns aren't read again.
  it('keeps the key when only how new files are found changes', async () => {
    const create = vi.spyOn(api, 'createPipeline').mockResolvedValue({} as never)
    renderWizard()
    await screen.findByRole('heading', { name: 'Route' })
    await choose('Source connection', 'blob-src (Azure Blob Storage)')
    await choose('Table / stream', 'orders')
    await choose('Destination connection', 'pg-dst (PostgreSQL)')
    fireEvent.click(nextButton())
    await screen.findByRole('heading', { name: 'Columns & key' })
    await waitFor(() => expect(keyBox()).toBeTruthy())
    fireEvent.click(keyBox())
    fireEvent.click(screen.getByText('Back'))
    await screen.findByRole('heading', { name: 'Route' })
    const reads = vi.mocked(api.streamSchema).mock.calls.length
    fireEvent.click(screen.getByRole('radio', { name: "The account's change feed" }))
    expect(screen.getByRole('radio', { name: "The account's change feed" })).toBeChecked()
    expect(vi.mocked(api.streamSchema).mock.calls.length).toBe(reads)
    fireEvent.click(nextButton())
    await screen.findByRole('heading', { name: 'Columns & key' })
    expect(keyBox().checked).toBe(true)
    fireEvent.click(nextButton())
    await screen.findByRole('heading', { name: 'Behavior' })
    await waitFor(() => expect(nextButton().disabled).toBe(false))
    fireEvent.click(nextButton())
    fireEvent.click(await screen.findByText('Create pipeline'))
    await waitFor(() => expect(create).toHaveBeenCalled())
    expect(create.mock.calls[0][0].read_config?.options).toMatchObject({ file_discovery: 'change_feed' })
  })
})

describe('Wizard request races', () => {
  it('ignores a slow table list for a source the user has already switched away from', async () => {
    // M-22: the first source's streams arrived after the second's and replaced them, so
    // picking a table then queried the wrong connection.
    let releaseFirst: (v: Awaited<ReturnType<typeof api.listStreams>>) => void = () => {}
    vi.spyOn(api, 'listStreams').mockImplementation((id: string) =>
      id === 's1'
        ? new Promise((resolve) => (releaseFirst = resolve))
        : Promise.resolve({ streams: ['customers'], pipelines: {} }),
    )
    renderWizard()
    await screen.findByRole('heading', { name: 'Route' })
    await choose('Source connection', 'pg-src (PostgreSQL)')
    await choose('Source connection', 'sql-src (SQL Server / Azure SQL)')
    await screen.findByText('Table / stream')
    await act(async () => releaseFirst({ streams: ['orders_from_pg'], pipelines: {} }))
    await choose('Table / stream', 'customers')
    expect(screen.queryByText('orders_from_pg')).toBeNull()
  })
})

describe('Wizard initial load', () => {
  it("drops one source's failure when another is picked, and shows the new one loading", async () => {
    // Every request shared one error: source A's failed table list stayed above every step
    // after B was picked, and hid "Loading tables…" while B's list was on its way (#275).
    let answer: (v: Awaited<ReturnType<typeof api.listStreams>>) => void = () => {}
    vi.spyOn(api, 'listStreams').mockImplementation((id: string) =>
      id === 's1'
        ? Promise.reject(new Error('Could not connect to pg-src'))
        : new Promise((r) => (answer = r)),
    )
    renderWizard()
    await screen.findByRole('heading', { name: 'Route' })
    await choose('Source connection', 'pg-src (PostgreSQL)')
    // The reason as written, not "Error: …".
    expect(await screen.findByText('Could not connect to pg-src')).toBeInTheDocument()

    await choose('Source connection', 'sql-src (SQL Server / Azure SQL)')
    await screen.findByText('Loading tables…')
    expect(screen.queryByText(/Could not connect to pg-src/)).toBeNull()
    await act(async () => answer({ streams: ['orders'], pipelines: {} }))
    await choose('Table / stream', 'orders')
  })

  it('reports a failed load instead of rendering an empty wizard', async () => {
    // M-25: the initial loads had no error handling: an unhandled rejection and a blank
    // Behavior step with Next permanently disabled, and no message.
    vi.spyOn(api, 'catalogOptions').mockRejectedValue(new Error('server down'))
    renderWizard()
    expect(await screen.findByText(/Could not load .*server down/)).toBeInTheDocument()
  })

  it('says why it cannot go on when the choices of the last steps could not be loaded', async () => {
    vi.spyOn(api, 'catalogOptions').mockRejectedValue(new Error('server down'))
    seedDraft({ sourceConnId: 's1', stream: 'orders', destConnId: 'd1', primaryKey: ['id'] })
    renderWizard('/pipelines/new?step=3')
    expect(await screen.findByText(/could not be loaded: reload the page/)).toBeInTheDocument()
    expect(nextButton().disabled).toBe(true)
  })

  it('explains that connections are needed when there are none', async () => {
    vi.spyOn(api, 'listConnections').mockResolvedValue([])
    renderWizard()
    const hint = await screen.findByText(/needs a source and a destination connection/)
    expect(hint.closest('p')?.querySelector('a')).toHaveAttribute('href', '/connections/new?from=wizard')
  })
})

describe('Wizard survives leaving the page', () => {
  // UX-07: the wizard was state inside /pipelines, so a reload, browser Back, or following
  // its own "Add a connection" link threw every choice away.
  it('keeps the step in the URL', async () => {
    await toKeyStep()
    expect(location).toBe('/pipelines/new?step=2')
    fireEvent.click(screen.getByText('Back'))
    await screen.findByRole('heading', { name: 'Route' })
    expect(location).toBe('/pipelines/new?step=1')
  })

  it('restores the draft and the step after a reload', async () => {
    await toKeyStep()
    await waitFor(() => expect(keyBox()).toBeTruthy())
    fireEvent.click(keyBox())
    cleanup()

    renderWizard('/pipelines/new?step=2')
    await screen.findByRole('heading', { name: 'Columns & key' })
    await waitFor(() => expect(keyBox()?.checked).toBe(true))
    // UX-29: "pg-src.orders" read as schema.table, a concept H-10 removed.
    expect(screen.getByText(/pg-src · orders → pg-dst/)).toBeInTheDocument()
    await waitFor(() => expect((screen.getByText('Next') as HTMLButtonElement).disabled).toBe(false))
  })

  it('caps a step the draft has not reached', async () => {
    renderWizard('/pipelines/new?step=4')
    await screen.findByRole('heading', { name: 'Route' })
    await waitFor(() => expect(location).toBe('/pipelines/new?step=1'))
  })

  it('discards the draft on cancel', async () => {
    const onCancel = vi.fn()
    renderWizard('/pipelines/new', onCancel)
    await choose('Source connection', 'pg-src (PostgreSQL)')
    expect(sessionStorage.getItem(DRAFT_KEY)).toContain('s1')
    fireEvent.click(screen.getByText('Cancel'))
    expect(onCancel).toHaveBeenCalled()
    expect(sessionStorage.getItem(DRAFT_KEY)).toBeNull()
  })

  it('drops a restored connection that no longer exists', async () => {
    seedDraft({ sourceConnId: 'gone', stream: 'orders', destConnId: 'd1', primaryKey: ['id'] })
    renderWizard('/pipelines/new?step=2')
    await screen.findByRole('heading', { name: 'Route' })
    await waitFor(() =>
      expect(JSON.parse(sessionStorage.getItem(DRAFT_KEY) ?? '{}')).toMatchObject({
        sourceConnId: '',
        stream: '',
        primaryKey: [],
        destConnId: 'd1',
      }),
    )
  })
})

describe('Wizard when the connector catalog arrives after everything else', () => {
  // The auto-correct effects read the source and destination connectors, which only exist
  // once the catalog has loaded, but did not depend on them: a choice restored from the
  // draft stayed on a mode the destination rejects, hidden from the cards, with Next blocked
  // and no card to pick.
  function deferCatalog(list: ConnectorCatalogEntry[]) {
    let resolve: (v: ConnectorCatalogEntry[]) => void = () => {}
    vi.spyOn(api, 'catalogConnectors').mockImplementation(() => new Promise((r) => (resolve = r)))
    return () => resolve(list)
  }
  const draft = () => JSON.parse(sessionStorage.getItem(DRAFT_KEY) ?? '{}')

  it('moves a restored write mode the destination does not support', async () => {
    const release = deferCatalog(
      connectors.map((c) =>
        c.role === 'destination' ? { ...c, supported_write_modes: ['APPEND', 'MERGE'] } : c,
      ),
    )
    seedDraft({
      sourceConnId: 's1',
      stream: 'orders',
      destConnId: 'd1',
      readStrategy: 'FULL_LOAD',
      writeMode: 'REPLACE',
      primaryKey: ['id'],
    })
    renderWizard('/pipelines/new?step=3')
    await screen.findByRole('heading', { name: 'Behavior' })
    await act(async () => release())
    await waitFor(() => expect(draft().writeMode).not.toBe('REPLACE'))
  })

  it('moves a restored read strategy the source does not support', async () => {
    const release = deferCatalog(connectors)
    seedDraft({
      sourceConnId: 's2',
      stream: 'orders',
      destConnId: 'd1',
      readStrategy: 'CDC',
      writeMode: 'MERGE',
      primaryKey: ['id'],
    })
    renderWizard('/pipelines/new?step=3')
    await screen.findByRole('heading', { name: 'Behavior' })
    await act(async () => release())
    await waitFor(() => expect(draft().readStrategy).toBe('FULL_LOAD'))
  })
})

describe('Wizard URL and pre-flight edge cases', () => {
  const fullDraft = {
    sourceConnId: 's1',
    stream: 'orders',
    destConnId: 'd1',
    readStrategy: 'FULL_LOAD',
    writeMode: 'MERGE',
    deleteStrategy: 'IGNORE',
    primaryKey: ['id'],
  }

  it('treats a non-integer ?step= as the first step, not a step that does not exist', async () => {
    // ?step=2.5 gave a fractional index that the clamp left alone: no step matched, so the
    // page was an empty card with Next and Create buttons.
    seedDraft(fullDraft)
    renderWizard('/pipelines/new?step=2.5')
    await screen.findByRole('heading', { name: 'Route' })
    await waitFor(() => expect(location).toBe('/pipelines/new?step=1'))
  })

  it('shows the newest pre-flight result when an older request answers last', async () => {
    // The validate request had no latest-wins guard: after Back, a change and Next, a slow
    // answer for the old configuration could replace the new one, so "Pre-flight passed"
    // sat over a configuration that had not been checked.
    seedDraft(fullDraft)
    const answers: ((v: { valid: boolean; errors: string[] }) => void)[] = []
    vi.spyOn(api, 'validatePipeline').mockImplementation(
      () => new Promise((resolve) => answers.push(resolve)),
    )
    renderWizard('/pipelines/new?step=4')
    await waitFor(() => expect(answers.length).toBe(1))
    fireEvent.click(screen.getByText('Back'))
    await screen.findByRole('heading', { name: 'Behavior' })
    await waitFor(() => expect((screen.getByText('Next') as HTMLButtonElement).disabled).toBe(false))
    fireEvent.click(screen.getByText('Next'))
    await waitFor(() => expect(answers.length).toBe(2))

    await act(async () => answers[1]({ valid: false, errors: ['key is not unique'] }))
    await act(async () => answers[0]({ valid: true, errors: [] }))

    expect(screen.getByText(/key is not unique/)).toBeInTheDocument()
    expect(screen.queryByText(/Pre-flight passed/)).toBeNull()
  })

  const createButton = () => screen.getByRole('button', { name: 'Create pipeline' }) as HTMLButtonElement

  it('does not create from a reloaded last step until the columns are read again, and then sends the list', async () => {
    // The draft restores the key and the columns left out; the columns themselves are read
    // again. Until they were, the column list sent was empty, so Create made a pipeline that
    // copied every column, the one left out included (#274).
    seedDraft({ ...fullDraft, leftOut: ['name'], name: 'p', nameTouched: true })
    let answer: (v: Awaited<ReturnType<typeof api.streamSchema>>) => void = () => {}
    const schema = vi
      .spyOn(api, 'streamSchema')
      .mockImplementation(() => new Promise((resolve) => (answer = resolve)))
    const validate = vi.spyOn(api, 'validatePipeline')
    const create = vi.spyOn(api, 'createPipeline').mockResolvedValue({ id: 'p1' } as never)
    renderWizard('/pipelines/new?step=4')

    await screen.findByRole('heading', { name: 'Schedule & review' })
    await screen.findByText("Reading the table's columns…")
    expect(createButton().disabled).toBe(true)
    // Pre-flight waits too: it would have checked a pipeline with no column list.
    expect(validate).not.toHaveBeenCalled()
    // The step says it is reading the columns from its first render, before the request is
    // made (it waits for the connections and the catalog). Answering before then answers
    // nothing: on a slow run the request went out afterwards and never came back.
    await waitFor(() => expect(schema).toHaveBeenCalled())

    await act(async () =>
      answer({
        stream: 'orders',
        columns: { id: 'integer', name: 'text' },
        not_null: [],
        primary_key: [],
        sampled: false,
        cdc: true,
      }),
    )
    await waitFor(() => expect(createButton().disabled).toBe(false))
    expect(validate.mock.calls[0][0].read_config).toEqual({ columns: ['id'] })
    fireEvent.click(createButton())
    await waitFor(() => expect(create).toHaveBeenCalled())
    expect(create.mock.calls[0][0].read_config).toEqual({ columns: ['id'] })
  })

  it('creates once however often Create is pressed, and says it is creating', async () => {
    // Nothing disabled the button while the request was out: a double-click sent two (#280).
    seedDraft({ ...fullDraft, name: 'p', nameTouched: true })
    let done: (v: never) => void = () => {}
    const create = vi.spyOn(api, 'createPipeline').mockImplementation(() => new Promise((r) => (done = r)))
    renderWizard('/pipelines/new?step=4')
    await waitFor(() => expect(createButton().disabled).toBe(false))
    fireEvent.click(createButton())
    fireEvent.click(screen.getByRole('button', { name: 'Creating…' }))
    expect(create).toHaveBeenCalledTimes(1)
    expect((screen.getByRole('button', { name: 'Creating…' }) as HTMLButtonElement).disabled).toBe(true)
    await act(async () => done({ id: 'p1' } as never))
  })

  it('lets Create be pressed again after a refusal', async () => {
    seedDraft({ ...fullDraft, name: 'p', nameTouched: true })
    const create = vi.spyOn(api, 'createPipeline').mockRejectedValueOnce(new Error('name already taken'))
    renderWizard('/pipelines/new?step=4')
    await waitFor(() => expect(createButton().disabled).toBe(false))
    fireEvent.click(createButton())
    await screen.findByText('name already taken')
    create.mockResolvedValue({ id: 'p1' } as never)
    fireEvent.click(createButton())
    await waitFor(() => expect(create).toHaveBeenCalledTimes(2))
  })

  it('does not create from a reloaded last step when the columns could not be read', async () => {
    seedDraft({ ...fullDraft, leftOut: ['name'] })
    vi.spyOn(api, 'streamSchema').mockRejectedValue(new Error('could not connect'))
    renderWizard('/pipelines/new?step=4')
    await screen.findByText("The table's columns could not be read: go back to Columns & key.")
    expect(createButton().disabled).toBe(true)
  })

  it('says the columns are loading, then offers to try again when the read failed', async () => {
    // The step was a "Primary key" label over nothing, in both cases (#284).
    seedDraft(fullDraft)
    let fail: (e: Error) => void = () => {}
    const schema = vi
      .spyOn(api, 'streamSchema')
      .mockImplementationOnce(() => new Promise((_, reject) => (fail = reject)))
    renderWizard('/pipelines/new?step=2')
    await screen.findByText('Loading columns…')
    // The draft says so from the first render; the request itself waits for the catalog.
    await waitFor(() => expect(schema).toHaveBeenCalledTimes(1))
    await act(async () => fail(new Error('could not connect')))
    await screen.findByText(/The columns could not be read\./)
    fireEvent.click(screen.getByRole('button', { name: 'Try again' }))
    await screen.findByText('id')
    expect(schema).toHaveBeenCalledTimes(2)
    expect(screen.queryByText(/could not be read/)).toBeNull()
  })

  it('says so when the table has nothing to read', async () => {
    seedDraft({ ...fullDraft, primaryKey: [] })
    vi.spyOn(api, 'streamSchema').mockResolvedValue({
      stream: 'orders',
      columns: {},
      not_null: [],
      primary_key: [],
      sampled: false,
      cdc: true,
    })
    renderWizard('/pipelines/new?step=2')
    await screen.findByText(/Nothing to read here: no columns were found\./)
    await screen.findByText('There are no columns to copy.')
  })
})

describe('Wizard rows per run', () => {
  it('does not go on from Behavior while the field holds something that is not a cap', async () => {
    seedDraft({
      sourceConnId: 's1',
      stream: 'orders',
      destConnId: 'd1',
      readStrategy: 'INCREMENTAL',
      cursorColumn: 'id',
      writeMode: 'MERGE',
      deleteStrategy: 'IGNORE',
      primaryKey: ['id'],
      maxRowsPerRun: 1000,
    })
    renderWizard('/pipelines/new?step=3')
    const field = (await screen.findByRole('spinbutton', { name: 'Rows per run' })) as HTMLInputElement
    await waitFor(() => expect(nextButton().disabled).toBe(false))
    fireEvent.change(field, { target: { value: '0' } })
    expect(nextButton().disabled).toBe(true)
    expect(
      screen.getByText(/Rows per run takes a whole number from 1 to 2,147,483,647, or nothing\./),
    ).toBeInTheDocument()
    fireEvent.change(field, { target: { value: '500' } })
    await waitFor(() => expect(nextButton().disabled).toBe(false))
  })

  it('hears text the browser cannot read typed into the empty box', async () => {
    seedDraft({
      sourceConnId: 's1',
      stream: 'orders',
      destConnId: 'd1',
      readStrategy: 'INCREMENTAL',
      cursorColumn: 'id',
      primaryKey: ['id'],
    })
    renderWizard('/pipelines/new?step=3')
    const field = await screen.findByRole('spinbutton', { name: 'Rows per run' })
    await waitFor(() => expect(nextButton().disabled).toBe(false))
    Object.defineProperty(field, 'validity', { value: { badInput: true }, configurable: true })
    fireEvent.input(field)
    expect(nextButton().disabled).toBe(true)
  })

  it('lets Next go again once the field with the bad row cap is gone', async () => {
    // The field comes back showing the cap in state, a valid one, after Back and Next or a
    // change of read strategy; the wizard still held Next on the text that went with it.
    seedDraft({
      sourceConnId: 's1',
      stream: 'orders',
      destConnId: 'd1',
      readStrategy: 'INCREMENTAL',
      cursorColumn: 'id',
      writeMode: 'MERGE',
      deleteStrategy: 'IGNORE',
      primaryKey: ['id'],
      maxRowsPerRun: 1000,
    })
    renderWizard('/pipelines/new?step=3')
    const rowCap = () =>
      screen.findByRole('spinbutton', { name: 'Rows per run' }) as Promise<HTMLInputElement>
    await waitFor(() => expect(nextButton().disabled).toBe(false))
    fireEvent.change(await rowCap(), { target: { value: '0' } })
    expect(nextButton().disabled).toBe(true)

    fireEvent.click(screen.getByText('Back'))
    await waitFor(() => expect(location).toBe('/pipelines/new?step=2'))
    fireEvent.click(nextButton())
    expect((await rowCap()).value).toBe('1000')
    expect(nextButton().disabled).toBe(false)

    fireEvent.change(await rowCap(), { target: { value: '0' } })
    expect(nextButton().disabled).toBe(true)
    fireEvent.click(screen.getByRole('radio', { name: /Full load/ }))
    await waitFor(() => expect(screen.queryByRole('spinbutton', { name: 'Rows per run' })).toBeNull())
    fireEvent.click(screen.getByRole('radio', { name: /Incremental/ }))
    expect((await rowCap()).value).toBe('1000')
    expect(nextButton().disabled).toBe(false)
  })
})

describe('Wizard column checks', () => {
  it('does not take an inherited property name for a column of the table', async () => {
    // `'constructor' in columns` is true for any object, so a key named like an inherited
    // property passed "exists in this table" and the pipeline was created with it.
    seedDraft({
      sourceConnId: 's1',
      stream: 'orders',
      destConnId: 'd1',
      readStrategy: 'FULL_LOAD',
      writeMode: 'MERGE',
      deleteStrategy: 'IGNORE',
      primaryKey: ['constructor'],
    })
    renderWizard('/pipelines/new?step=2')
    await screen.findByRole('heading', { name: 'Columns & key' })
    await waitFor(() =>
      expect(document.querySelectorAll('table input[aria-label$="in primary key"]').length).toBe(2),
    )
    expect((screen.getByText('Next') as HTMLButtonElement).disabled).toBe(true)
    expect(screen.getByText('Pick primary-key columns from this table.')).toBeInTheDocument()
  })
})

describe('Wizard source namespace', () => {
  const withNamespace = (label = 'Schema'): ConnectorCatalogEntry[] =>
    connectors.map((c) =>
      c.role === 'source' && c.name === 'postgres'
        ? { ...c, namespace: { key: 'schema', label, default: 'public' } }
        : c,
    )

  beforeEach(() => {
    vi.spyOn(api, 'catalogConnectors').mockResolvedValue(withNamespace())
    vi.spyOn(api, 'listNamespaces').mockResolvedValue({ namespaces: ['archive', 'public', 'sales'] })
  })

  const trigger = (labelText: string) => {
    const label = [...document.querySelectorAll('label')].find((l) => l.textContent?.startsWith(labelText))
    return (label?.querySelector('button[role=combobox]') as HTMLButtonElement | null) ?? null
  }

  async function sourceChosen() {
    renderWizard()
    await screen.findByRole('heading', { name: 'Route' })
    await choose('Source connection', 'pg-src (PostgreSQL)')
  }

  it('asks for the schema before it lists any table', async () => {
    await sourceChosen()

    await waitFor(() => expect(api.listNamespaces).toHaveBeenCalledWith('s1', 'source'))
    expect(api.listStreams).not.toHaveBeenCalled()
    expect(trigger('Table / stream')).toBeNull()
    expect(trigger('Schema')?.disabled).toBe(false)

    await choose('Schema', 'sales')

    await waitFor(() => expect(api.listStreams).toHaveBeenCalledWith('s1', 'sales'))
    await choose('Table / stream', 'orders')
    await waitFor(() => expect(api.streamSchema).toHaveBeenCalledWith('s1', 'orders', 'sales', undefined))
  })

  it('locks the schema a connection is set up with and lists its tables at once', async () => {
    vi.spyOn(api, 'listConnections').mockResolvedValue([
      { ...connections[0], config: {}, namespace: 'sales' },
      ...connections.slice(1),
    ])
    await sourceChosen()

    await waitFor(() => expect(api.listStreams).toHaveBeenCalledWith('s1', undefined))
    expect(api.listNamespaces).not.toHaveBeenCalled()
    expect(trigger('Schema')?.disabled).toBe(true)
    expect(trigger('Schema')?.textContent).toContain('sales')
    await waitFor(() => expect(trigger('Table / stream')).not.toBeNull())
  })

  it('has no selector for a source without a namespace', async () => {
    vi.spyOn(api, 'catalogConnectors').mockResolvedValue(connectors)
    await sourceChosen()

    await waitFor(() => expect(api.listStreams).toHaveBeenCalledWith('s1', undefined))
    expect(trigger('Schema')).toBeNull()
    expect(api.listNamespaces).not.toHaveBeenCalled()
  })

  it("uses the connector's own word for the level", async () => {
    vi.spyOn(api, 'catalogConnectors').mockResolvedValue(withNamespace('Database'))
    await sourceChosen()

    await waitFor(() => expect(trigger('Database')).not.toBeNull())
    expect(trigger('Schema')).toBeNull()
  })

  it('names the missing choice while no schema is picked', async () => {
    await sourceChosen()

    await waitFor(() => expect(trigger('Schema')).not.toBeNull())
    expect(screen.getByText('Pick a schema.')).toBeInTheDocument()
    expect((screen.getByText('Next') as HTMLButtonElement).disabled).toBe(true)
  })

  it('reloads the tables for another schema and forgets the table chosen under the old one', async () => {
    await sourceChosen()
    await choose('Schema', 'sales')
    await choose('Table / stream', 'orders')
    await waitFor(() => expect(api.streamSchema).toHaveBeenCalledWith('s1', 'orders', 'sales', undefined))

    vi.mocked(api.listStreams).mockResolvedValue({ streams: ['old_orders'], pipelines: {} })
    await choose('Schema', 'archive')

    await waitFor(() => expect(api.listStreams).toHaveBeenLastCalledWith('s1', 'archive'))
    await waitFor(() => expect(trigger('Table / stream')?.textContent).toContain('Select a table'))
    expect(screen.queryByText('Destination connection')).toBeNull()
  })

  it('clears the primary key chosen under the old schema', async () => {
    await toReview()
    fireEvent.click(screen.getByText('Back'))
    await screen.findByRole('heading', { name: 'Behavior' })
    fireEvent.click(screen.getByText('Back'))
    await screen.findByRole('heading', { name: 'Columns & key' })
    fireEvent.click(screen.getByText('Back'))
    await screen.findByRole('heading', { name: 'Route' })

    await choose('Schema', 'archive')
    await choose('Table / stream', 'orders')
    fireEvent.click(screen.getByText('Next'))
    await screen.findByRole('heading', { name: 'Columns & key' })

    expect(
      document.querySelector<HTMLInputElement>('table input[aria-label$="in primary key"]')?.checked,
    ).toBe(false)
    expect((screen.getByText('Next') as HTMLButtonElement).disabled).toBe(true)
  })

  it('grays out a table that already has a pipeline and says which', async () => {
    vi.mocked(api.listStreams).mockResolvedValue({
      streams: ['items', 'orders'],
      pipelines: { orders: { id: 'p1', name: 'sales-orders' } },
    })
    await sourceChosen()
    await choose('Schema', 'sales')
    await waitFor(() => expect(trigger('Table / stream')).not.toBeNull())

    fireEvent.click(trigger('Table / stream') as HTMLElement)
    const opts = [...document.querySelectorAll<HTMLElement>('[role=option]')]
    const orders = opts.find((o) => o.textContent?.startsWith('orders')) as HTMLElement
    const items = opts.find((o) => o.textContent?.startsWith('items')) as HTMLElement

    expect(orders.getAttribute('aria-disabled')).toBe('true')
    expect(orders.textContent).toContain('Pipeline already configured: sales-orders')
    expect(items.getAttribute('aria-disabled')).toBeNull()
    fireEvent.click(orders)
    expect(api.streamSchema).not.toHaveBeenCalled()
  })

  async function toReview() {
    await sourceChosen()
    await choose('Schema', 'sales')
    await choose('Table / stream', 'orders')
    await choose('Destination connection', 'pg-dst (PostgreSQL)')
    fireEvent.click(screen.getByText('Next'))
    await screen.findByRole('heading', { name: 'Columns & key' })
    await pickKeyAndGoOn()
    await screen.findByRole('heading', { name: 'Behavior' })
    await waitFor(() => expect(nextButton().disabled).toBe(false))
    fireEvent.click(screen.getByText('Next'))
    return screen.findByText('Create pipeline')
  }

  it('sends the chosen schema to pre-flight and on create', async () => {
    const create = vi.spyOn(api, 'createPipeline').mockResolvedValue({} as never)
    fireEvent.click(await toReview())

    await waitFor(() => expect(create).toHaveBeenCalled())
    expect(vi.mocked(api.validatePipeline).mock.calls[0][0].read_config).toEqual({ namespace: 'sales' })
    expect(create.mock.calls[0][0].read_config).toEqual({ namespace: 'sales' })
  })

  it('sends the schema beside the cursor for an incremental pipeline', async () => {
    const create = vi.spyOn(api, 'createPipeline').mockResolvedValue({} as never)
    await sourceChosen()
    await choose('Schema', 'sales')
    await choose('Table / stream', 'orders')
    await choose('Destination connection', 'pg-dst (PostgreSQL)')
    fireEvent.click(screen.getByText('Next'))
    await screen.findByRole('heading', { name: 'Columns & key' })
    await pickKeyAndGoOn()
    await screen.findByRole('heading', { name: 'Behavior' })
    await waitFor(() => expect(offered('read').length).toBeGreaterThan(0))
    pick('read', 'INCREMENTAL')
    await choose('Cursor column', 'id')
    await waitFor(() => expect((screen.getByText('Next') as HTMLButtonElement).disabled).toBe(false))
    fireEvent.click(screen.getByText('Next'))
    fireEvent.click(await screen.findByText('Create pipeline'))

    await waitFor(() => expect(create).toHaveBeenCalled())
    expect(create.mock.calls[0][0].read_config).toEqual({ cursor_column: 'id', namespace: 'sales' })
  })

  it('does not send a schema the connection already fixes', async () => {
    vi.spyOn(api, 'listConnections').mockResolvedValue([
      { ...connections[0], config: { schema: 'sales' }, namespace: 'sales' },
      ...connections.slice(1),
    ])
    const create = vi.spyOn(api, 'createPipeline').mockResolvedValue({} as never)
    renderWizard()
    await screen.findByRole('heading', { name: 'Route' })
    await choose('Source connection', 'pg-src (PostgreSQL)')
    await choose('Table / stream', 'orders')
    await choose('Destination connection', 'pg-dst (PostgreSQL)')
    fireEvent.click(screen.getByText('Next'))
    await screen.findByRole('heading', { name: 'Columns & key' })
    await pickKeyAndGoOn()
    await screen.findByRole('heading', { name: 'Behavior' })
    await waitFor(() => expect(nextButton().disabled).toBe(false))
    fireEvent.click(screen.getByText('Next'))
    fireEvent.click(await screen.findByText('Create pipeline'))

    await waitFor(() => expect(create).toHaveBeenCalled())
    expect(create.mock.calls[0][0].read_config).toBeNull()
  })

  it('restores the chosen schema, its tables and the table after a reload', async () => {
    seedDraft({ sourceConnId: 's1', namespace: 'sales', stream: 'orders' })
    renderWizard()

    await waitFor(() => expect(api.listStreams).toHaveBeenCalledWith('s1', 'sales'))
    await waitFor(() => expect(api.streamSchema).toHaveBeenCalledWith('s1', 'orders', 'sales', undefined))
    expect(trigger('Schema')?.textContent).toContain('sales')
  })

  it('does not list the default schema for a draft that never chose one', async () => {
    seedDraft({ sourceConnId: 's1' })
    renderWizard()

    await waitFor(() => expect(api.listNamespaces).toHaveBeenCalledWith('s1', 'source'))
    expect(api.listStreams).not.toHaveBeenCalled()
  })

  it('ignores a slow schema list for a source the user has already left', async () => {
    let release: (v: { namespaces: string[] }) => void = () => {}
    vi.mocked(api.listNamespaces).mockReturnValueOnce(new Promise((r) => (release = r)))
    await sourceChosen()
    await choose('Source connection', 'sql-src (SQL Server / Azure SQL)')
    await waitFor(() => expect(api.listStreams).toHaveBeenCalledWith('s2', undefined))

    release({ namespaces: ['stale'] })
    await new Promise((r) => setTimeout(r, 0))

    expect(trigger('Schema')).toBeNull()
  })
})

describe('Wizard destination target', () => {
  const sourceNs = { key: 'schema', label: 'Schema', default: 'public' }
  const targetSchema = {
    properties: {
      namespace: {
        type: 'string',
        title: 'Schema',
        examples: ['sales'],
        'x-default-from': 'source.namespace' as const,
      },
      table: {
        type: 'string',
        title: 'Table',
        examples: ['orders'],
        'x-default-from': 'source.stream' as const,
      },
    },
  }
  const catalog = (
    over: { destNs?: boolean; withTarget?: boolean; ignoreCase?: boolean } = {},
  ): ConnectorCatalogEntry[] =>
    connectors.map((c) => {
      if (c.role === 'source' && c.name === 'postgres') return { ...c, namespace: sourceNs }
      if (c.role === 'destination' && over.withTarget !== false)
        return {
          ...c,
          namespace: { key: 'schema', label: 'Schema', default: 'public', creatable: true },
          target_schema: targetSchema,
          max_name_bytes: 63,
          ...(over.ignoreCase ? { names_ignore_case: true } : {}),
        }
      return c
    })

  let destNamespaces: string[]

  beforeEach(() => {
    destNamespaces = ['public', 'sales']
    vi.spyOn(api, 'catalogConnectors').mockResolvedValue(catalog())
    vi.spyOn(api, 'listNamespaces').mockImplementation(async (id: string) => ({
      namespaces: id === 'd1' ? [...destNamespaces] : ['archive', 'public', 'sales'],
    }))
    vi.spyOn(api, 'listTargets').mockResolvedValue({ targets: [] })
    vi.spyOn(api, 'createNamespace').mockImplementation(async (_id: string, name: string) => {
      destNamespaces = [...destNamespaces, name]
      return { namespaces: [...destNamespaces] }
    })
  })

  const trigger = (labelText: string) =>
    ([...document.querySelectorAll('label')]
      .find((l) => l.textContent?.startsWith(labelText))
      ?.querySelector('button[role=combobox]') as HTMLButtonElement | undefined) ?? null
  const tableInput = () => screen.getByLabelText('Table') as HTMLInputElement
  // Two "Schema" selects exist once a destination is picked: the source's, then the target's.
  const targetSchemaTrigger = () =>
    [...document.querySelectorAll('label')]
      .filter((l) => l.textContent?.startsWith('Schema'))
      .map((l) => l.querySelector('button[role=combobox]') as HTMLButtonElement)[1]

  async function toDestination(sourceSchema = 'sales') {
    renderWizard()
    await screen.findByRole('heading', { name: 'Route' })
    await choose('Source connection', 'pg-src (PostgreSQL)')
    await choose('Schema', sourceSchema)
    await choose('Table / stream', 'orders')
    await choose('Destination connection', 'pg-dst (PostgreSQL)')
    await waitFor(() => expect(document.querySelector('input[placeholder="orders"]')).not.toBeNull())
  }

  it('lets the table name be emptied and typed afresh', async () => {
    // Empty meant "the default", so deleting the last character brought `orders` back under
    // the caret and typing went on the end of it: `orderscustomers` (#307).
    await toDestination()
    await waitFor(() => expect(tableInput().value).toBe('orders'))
    fireEvent.change(tableInput(), { target: { value: '' } })
    expect(tableInput().value).toBe('')
    expect(await screen.findByText('Give the destination table a name.')).toBeInTheDocument()
    expect(nextButton().disabled).toBe(true)
    fireEvent.change(tableInput(), { target: { value: 'customers' } })
    expect(tableInput().value).toBe('customers')
    await waitFor(() => expect(nextButton().disabled).toBe(false))
  })

  it('goes back to the default table name when the route changes', async () => {
    await toDestination()
    fireEvent.change(tableInput(), { target: { value: '' } })
    await choose('Destination connection', 'pg-dst (PostgreSQL)')
    await waitFor(() => expect(tableInput().value).toBe('orders'))
  })

  it("prefills the target schema from the source's and the table from the stream", async () => {
    await toDestination()

    await waitFor(() => expect(targetSchemaTrigger().textContent).toContain('sales'))
    expect(tableInput().value).toBe('orders')
  })

  it("falls back to the destination's own default when the source has no namespace", async () => {
    vi.spyOn(api, 'catalogConnectors').mockResolvedValue(
      catalog().map((c) =>
        c.role === 'source' && c.name === 'postgres' ? { ...c, namespace: undefined } : c,
      ),
    )
    renderWizard()
    await screen.findByRole('heading', { name: 'Route' })
    await choose('Source connection', 'pg-src (PostgreSQL)')
    await choose('Table / stream', 'orders')
    await choose('Destination connection', 'pg-dst (PostgreSQL)')

    await waitFor(() => expect(trigger('Schema')?.textContent).toContain('public'))
  })

  it('locks the schema a destination connection fixes', async () => {
    vi.spyOn(api, 'listConnections').mockResolvedValue(
      connections.map((c) => (c.id === 'd1' ? { ...c, config: { schema: 'dst' }, namespace: 'dst' } : c)),
    )
    await toDestination()

    await waitFor(() => expect(targetSchemaTrigger().disabled).toBe(true))
    expect(targetSchemaTrigger().textContent).toContain('dst')
  })

  it('says when the schema does not exist on the destination and creates it', async () => {
    destNamespaces = ['public']
    await toDestination()
    await screen.findByText(/Schema 'sales' doesn't exist on the destination/)
    expect((screen.getByText('Next') as HTMLButtonElement).disabled).toBe(true)

    fireEvent.click(screen.getByRole('button', { name: 'Create it' }))

    await waitFor(() => expect(api.createNamespace).toHaveBeenCalledWith('d1', 'sales'))
    await waitFor(() => expect(screen.queryByText(/doesn't exist on the destination/)).toBeNull())
    // The notice vanishing was the only sign it had worked.
    expect(await screen.findByText("Schema 'sales' created on pg-dst")).toBeInTheDocument()
    await waitFor(() => expect((screen.getByText('Next') as HTMLButtonElement).disabled).toBe(false))
  })

  it('offers the create again when the destination is chosen while one is out', async () => {
    destNamespaces = ['public']
    // Never answers: the destination is chosen again while it is out.
    vi.mocked(api.createNamespace).mockImplementation(() => new Promise(() => {}))
    await toDestination()
    fireEvent.click(await screen.findByRole('button', { name: 'Create it' }))
    await waitFor(() => expect(api.createNamespace).toHaveBeenCalled())
    await choose('Destination connection', 'pg-dst (PostgreSQL)')
    await waitFor(() => expect(screen.getByRole('button', { name: 'Create it' })).toBeEnabled())
  })

  it('shows why a create failed and stays blocked', async () => {
    destNamespaces = ['public']
    vi.mocked(api.createNamespace).mockRejectedValue(new Error('permission denied for database'))
    await toDestination()
    fireEvent.click(await screen.findByRole('button', { name: 'Create it' }))

    expect(await screen.findByRole('alert')).toHaveTextContent(
      'Could not create the schema: permission denied for database',
    )
    expect((screen.getByText('Next') as HTMLButtonElement).disabled).toBe(true)
    expect(screen.queryByText(/created on/)).toBeNull()
  })

  it('suggests <schema>_<table> when the default is already written, and says so if that is too', async () => {
    vi.mocked(api.listTargets).mockResolvedValue({
      targets: [{ namespace: 'sales', table: 'orders', pipeline: { id: 'p1', name: 'sales-orders' } }],
    })
    await toDestination()

    await waitFor(() => expect(tableInput().value).toBe('sales_orders'))
    expect(screen.queryByText(/already writes this table/)).toBeNull()
  })

  it('compares taken tables as the destination does: in any case where it ignores case', async () => {
    // #158: SQL Server takes SALES.Orders and sales.orders for one table, so the server refuses
    // the second; the wizard moves its default off it and names the pipeline for a typed one.
    vi.mocked(api.catalogConnectors).mockResolvedValue(catalog({ ignoreCase: true }))
    vi.mocked(api.listTargets).mockResolvedValue({
      targets: [{ namespace: 'SALES', table: 'Orders', pipeline: { id: 'p1', name: 'sales-orders' } }],
    })
    await toDestination()

    await waitFor(() => expect(tableInput().value).toBe('sales_orders'))
    fireEvent.change(tableInput(), { target: { value: 'ORDERS' } })
    await screen.findByText(/sales-orders already writes this table/)
    expect((screen.getByText('Next') as HTMLButtonElement).disabled).toBe(true)
  })

  it('checks a schema exists by its exact name, even where the destination ignores case', async () => {
    // Only the collision checks fold case: pre-flight and the run check the listed schemas
    // exactly, so a schema the wizard passed here would only fail there.
    vi.mocked(api.catalogConnectors).mockResolvedValue(catalog({ ignoreCase: true }))
    destNamespaces = ['public', 'SALES']
    await toDestination()

    await screen.findByText(/Schema 'sales' doesn't exist on the destination/)
  })

  it('keeps tables differing in case apart where the destination does', async () => {
    vi.mocked(api.listTargets).mockResolvedValue({
      targets: [{ namespace: 'SALES', table: 'Orders', pipeline: { id: 'p1', name: 'sales-orders' } }],
    })
    await toDestination()

    await waitFor(() => expect(tableInput().value).toBe('orders'))
    expect(screen.queryByText(/already writes this table/)).toBeNull()
  })

  it('blocks Next when the default and the suggestion are both written', async () => {
    vi.mocked(api.listTargets).mockResolvedValue({
      targets: [
        { namespace: 'sales', table: 'orders', pipeline: { id: 'p1', name: 'one' } },
        { namespace: 'sales', table: 'sales_orders', pipeline: { id: 'p2', name: 'two' } },
      ],
    })
    await toDestination()

    await screen.findByText(/already writes this table/)
    expect((screen.getByText('Next') as HTMLButtonElement).disabled).toBe(true)
    fireEvent.change(tableInput(), { target: { value: 'orders_v2' } })
    await waitFor(() => expect((screen.getByText('Next') as HTMLButtonElement).disabled).toBe(false))
  })

  it('never defaults a connection that is both ends onto the table it reads, and blocks a typed one', async () => {
    const both: Connection = {
      ...connections[0],
      id: 'b1',
      database_key: 'b1',
      name: 'pg-both',
      roles: ['source', 'destination'],
    }
    vi.spyOn(api, 'listConnections').mockResolvedValue([...connections, both])
    renderWizard()
    await screen.findByRole('heading', { name: 'Route' })
    await choose('Source connection', 'pg-both (PostgreSQL)')
    await choose('Schema', 'sales')
    await choose('Table / stream', 'orders')
    await choose('Destination connection', 'pg-both (PostgreSQL)')

    await waitFor(() => expect(tableInput().value).toBe('sales_orders'))
    expect(api.listNamespaces).toHaveBeenCalledWith('b1', 'source')
    expect(api.listNamespaces).toHaveBeenCalledWith('b1', 'destination')
    expect((screen.getByText('Next') as HTMLButtonElement).disabled).toBe(false)
    fireEvent.change(tableInput(), { target: { value: 'orders' } })
    expect(
      await screen.findByText(
        'sales.orders is the table this pipeline reads. Name another destination table or schema.',
      ),
    ).toBeInTheDocument()
    expect((screen.getByText('Next') as HTMLButtonElement).disabled).toBe(true)
  })

  it('treats two connections to one database as one, by their database_key', async () => {
    // #129: only one connection that is both counted, so through two the default target was
    // the table read, found only at pre-flight.
    const same: Connection = {
      ...connections[2],
      id: 'd2',
      database_key: connections[0].database_key,
      name: 'pg-same',
    }
    vi.spyOn(api, 'listConnections').mockResolvedValue([...connections, same])
    renderWizard()
    await screen.findByRole('heading', { name: 'Route' })
    await choose('Source connection', 'pg-src (PostgreSQL)')
    await choose('Schema', 'sales')
    await choose('Table / stream', 'orders')
    await choose('Destination connection', 'pg-same (PostgreSQL)')

    await waitFor(() => expect(tableInput().value).toBe('sales_orders'))
    fireEvent.change(tableInput(), { target: { value: 'orders' } })
    expect(
      await screen.findByText(
        'sales.orders is the table this pipeline reads. Name another destination table or schema.',
      ),
    ).toBeInTheDocument()
    expect((screen.getByText('Next') as HTMLButtonElement).disabled).toBe(true)
  })

  it('still finds the pipelines writing a table when the destination cannot be reached', async () => {
    // The list of writers comes from the control plane; a failed namespace listing hid it.
    vi.mocked(api.listNamespaces).mockImplementation(async (id: string) => {
      if (id === 'd1') throw new Error('Could not list namespaces: could not resolve host name')
      return { namespaces: ['archive', 'public', 'sales'] }
    })
    vi.mocked(api.listTargets).mockResolvedValue({
      targets: [
        { namespace: 'sales', table: 'orders', pipeline: { id: 'p1', name: 'one' } },
        { namespace: 'sales', table: 'sales_orders', pipeline: { id: 'p2', name: 'two' } },
      ],
    })
    renderWizard()
    await screen.findByRole('heading', { name: 'Route' })
    await choose('Source connection', 'pg-src (PostgreSQL)')
    await choose('Schema', 'sales')
    await choose('Table / stream', 'orders')
    await choose('Destination connection', 'pg-dst (PostgreSQL)')

    await screen.findByText(/already writes this table/)
    expect(screen.getByText(/could not resolve host name/)).toBeInTheDocument()
  })

  it('joins a container and its folder with the separator the destination declares', async () => {
    const lake: Connection = {
      ...connections[2],
      id: 'd2',
      database_key: 'd2',
      name: 'lake',
      connector: 'azureblob',
      config: { container: 'lake' },
      namespace: 'lake',
    }
    vi.mocked(api.listConnections).mockResolvedValue([...connections, lake])
    vi.mocked(api.catalogConnectors).mockResolvedValue([
      ...catalog(),
      {
        name: 'azureblob',
        display_name: 'Azure Blob Storage',
        role: 'destination',
        config_schema: {},
        supported_write_modes: ['APPEND', 'MERGE', 'REPLACE'],
        supported_delete_strategies: ['HARD_DELETE', 'SOFT_DELETE', 'IGNORE'],
        namespace: { key: 'container', label: 'Container', default: null, creatable: false, separator: '/' },
        target_schema: {
          properties: {
            namespace: { type: 'string', title: 'Container', examples: ['lake'] },
            table: {
              type: 'string',
              title: 'Folder',
              examples: ['sales/orders'],
              'x-default-from': 'source.stream',
            },
          },
        },
      },
    ])
    vi.mocked(api.listTargets).mockResolvedValue({
      targets: [{ namespace: 'lake', table: 'orders', pipeline: { id: 'p1', name: 'one' } }],
    })
    renderWizard()
    await screen.findByRole('heading', { name: 'Route' })
    await choose('Source connection', 'pg-src (PostgreSQL)')
    await choose('Schema', 'sales')
    await choose('Table / stream', 'orders')
    await choose('Destination connection', 'lake (Azure Blob Storage)')

    await waitFor(() => expect(screen.getByLabelText('Folder')).toHaveValue('sales_orders'))
    fireEvent.change(screen.getByLabelText('Folder'), { target: { value: 'orders' } })
    await waitFor(() =>
      expect(document.querySelector('#wizard-why')?.textContent).toBe('one already writes lake/orders.'),
    )
    // The connection fixes the container, which can't be created: there is nothing to list.
    expect(vi.mocked(api.listNamespaces).mock.calls.map(([id]) => id)).not.toContain('d2')
  })

  it('treats a table in another schema as free', async () => {
    vi.mocked(api.listTargets).mockResolvedValue({
      targets: [{ namespace: 'archive', table: 'orders', pipeline: { id: 'p1', name: 'other' } }],
    })
    await toDestination()

    await waitFor(() => expect(tableInput().value).toBe('orders'))
    expect(screen.queryByText(/already writes this table/)).toBeNull()
  })

  it('names the route, schemas included, in the header', async () => {
    await toDestination()

    await waitFor(() =>
      expect(screen.getByText(/pg-src · sales\.orders → pg-dst · sales\.orders/)).toBeInTheDocument(),
    )
  })

  it('suggests a pipeline name that tells same-named tables apart', async () => {
    await toReview()

    expect((screen.getByLabelText(/Pipeline name/) as HTMLInputElement).value).toBe('sales.orders → pg-dst')
  })

  async function backToRoute() {
    fireEvent.click(screen.getByText('Back'))
    await screen.findByRole('heading', { name: 'Behavior' })
    fireEvent.click(screen.getByText('Back'))
    await screen.findByRole('heading', { name: 'Columns & key' })
    fireEvent.click(screen.getByText('Back'))
    await screen.findByRole('heading', { name: 'Route' })
  }
  const nameInput = () => screen.getByLabelText(/Pipeline name/) as HTMLInputElement
  async function forwardToReview() {
    await waitFor(() => expect((screen.getByText('Next') as HTMLButtonElement).disabled).toBe(false))
    fireEvent.click(screen.getByText('Next'))
    await screen.findByRole('heading', { name: 'Columns & key' })
    await pickKeyAndGoOn()
    await screen.findByRole('heading', { name: 'Behavior' })
    await waitFor(() => expect(nextButton().disabled).toBe(false))
    fireEvent.click(screen.getByText('Next'))
    await screen.findByText('Create pipeline')
  }

  it('updates the suggested name when the source table changes before saving', async () => {
    vi.mocked(api.listStreams).mockResolvedValue({ streams: ['orders', 'items'], pipelines: {} })
    await toReview()
    expect(nameInput().value).toBe('sales.orders → pg-dst')

    await backToRoute()
    await choose('Table / stream', 'items')
    await forwardToReview()

    expect(nameInput().value).toBe('sales.items → pg-dst')
  })

  it('updates the suggested name when the destination changes before saving', async () => {
    vi.spyOn(api, 'listConnections').mockResolvedValue([
      ...connections,
      {
        id: 'd2',
        name: 'other-dst',
        roles: ['destination'],
        connector: 'postgres',
        database_key: 'd2',
        config: {},
        access_teams: null,
        cloud_credential: null,
        usable: true,
      },
    ])
    await toReview()
    expect(nameInput().value).toBe('sales.orders → pg-dst')

    await backToRoute()
    await choose('Destination connection', 'other-dst (PostgreSQL)')
    await forwardToReview()

    expect(nameInput().value).toBe('sales.orders → other-dst')
  })

  it('keeps a name the user typed when the route changes', async () => {
    vi.mocked(api.listStreams).mockResolvedValue({ streams: ['orders', 'items'], pipelines: {} })
    await toReview()
    fireEvent.change(nameInput(), { target: { value: 'my pipeline' } })

    await backToRoute()
    await choose('Table / stream', 'items')
    await forwardToReview()

    expect(nameInput().value).toBe('my pipeline')
  })

  it('does not restore a suggestion from an earlier route as if the user had typed it', async () => {
    seedDraft({
      sourceConnId: 's1',
      namespace: 'sales',
      stream: 'orders',
      destConnId: 'd1',
      name: 'old suggestion',
      nameTouched: false,
    })
    destNamespaces = ['public', 'sales']
    renderWizard('/pipelines/new?step=1')
    await screen.findByRole('heading', { name: 'Route' })
    await forwardToReview()

    expect(nameInput().value).toBe('sales.orders → pg-dst')
  })

  it('names the route, schemas included, on the review step', async () => {
    fireEvent.click(await toReview())

    const ends = [...document.querySelectorAll('.summary .route-end')].map((e) => e.textContent)
    expect(ends).toEqual(['pg-src·sales.orders', 'pg-dst·sales.orders'])
  })

  it('blocks Next when the source table name is longer than the destination allows', async () => {
    const long = 'l'.repeat(70)
    vi.mocked(api.listStreams).mockResolvedValue({ streams: [long], pipelines: {} })
    renderWizard()
    await screen.findByRole('heading', { name: 'Route' })
    await choose('Source connection', 'pg-src (PostgreSQL)')
    await choose('Schema', 'sales')
    await choose('Table / stream', long)
    await choose('Destination connection', 'pg-dst (PostgreSQL)')

    await screen.findByText(/Table name is 70 bytes; this destination allows 63/)
    expect((screen.getByText('Next') as HTMLButtonElement).disabled).toBe(true)
    expect(document.querySelector('#wizard-why')?.textContent).toMatch(/70 bytes/)

    fireEvent.change(tableInput(), { target: { value: 'short_name' } })
    await waitFor(() => expect((screen.getByText('Next') as HTMLButtonElement).disabled).toBe(false))
    expect(screen.queryByText(/allows 63/)).toBeNull()
  })

  it('counts a multi-byte table name in bytes', async () => {
    await toDestination()
    fireEvent.change(tableInput(), { target: { value: 'é'.repeat(32) } })

    await screen.findByText(/Table name is 64 bytes/)
    fireEvent.change(tableInput(), { target: { value: 'é'.repeat(31) } })
    await waitFor(() => expect(screen.queryByText(/allows 63/)).toBeNull())
  })

  it('blocks Next for a destination schema that is too long and offers no create', async () => {
    const longSchema = 's'.repeat(70)
    vi.mocked(api.listNamespaces).mockImplementation(async (id: string) => ({
      namespaces: id === 'd1' ? ['public'] : [longSchema],
    }))
    renderWizard()
    await screen.findByRole('heading', { name: 'Route' })
    await choose('Source connection', 'pg-src (PostgreSQL)')
    await choose('Schema', longSchema)
    await choose('Table / stream', 'orders')
    await choose('Destination connection', 'pg-dst (PostgreSQL)')

    await screen.findByText(/Schema name is 70 bytes; this destination allows 63/)
    expect((screen.getByText('Next') as HTMLButtonElement).disabled).toBe(true)
    expect(screen.queryByRole('button', { name: 'Create it' })).toBeNull()
  })

  it('has no limit to enforce for a destination that declares none', async () => {
    vi.spyOn(api, 'catalogConnectors').mockResolvedValue(
      catalog().map((c) => (c.role === 'destination' ? { ...c, max_name_bytes: undefined } : c)),
    )
    const long = 'l'.repeat(70)
    vi.mocked(api.listStreams).mockResolvedValue({ streams: [long], pipelines: {} })
    renderWizard()
    await screen.findByRole('heading', { name: 'Route' })
    await choose('Source connection', 'pg-src (PostgreSQL)')
    await choose('Schema', 'sales')
    await choose('Table / stream', long)
    await choose('Destination connection', 'pg-dst (PostgreSQL)')

    await waitFor(() => expect(tableInput().value).toBe(long))
    expect(screen.queryByText(/allows/)).toBeNull()
    expect((screen.getByText('Next') as HTMLButtonElement).disabled).toBe(false)
  })

  it('requires a table name', async () => {
    await toDestination()
    fireEvent.change(tableInput(), { target: { value: '   ' } })

    await screen.findByText('Give the destination table a name.')
    expect((screen.getByText('Next') as HTMLButtonElement).disabled).toBe(true)
  })

  it('forgets a hand-typed table when the source table changes', async () => {
    await toDestination()
    fireEvent.change(tableInput(), { target: { value: 'custom' } })
    expect(tableInput().value).toBe('custom')

    vi.mocked(api.listStreams).mockResolvedValue({ streams: ['orders', 'items'], pipelines: {} })
    await choose('Schema', 'archive')
    await choose('Table / stream', 'items')
    await choose('Destination connection', 'pg-dst (PostgreSQL)')

    await waitFor(() => expect(tableInput().value).toBe('items'))
  })

  async function toReview() {
    await toDestination()
    await waitFor(() => expect((screen.getByText('Next') as HTMLButtonElement).disabled).toBe(false))
    fireEvent.click(screen.getByText('Next'))
    await screen.findByRole('heading', { name: 'Columns & key' })
    await pickKeyAndGoOn()
    await screen.findByRole('heading', { name: 'Behavior' })
    await waitFor(() => expect(nextButton().disabled).toBe(false))
    fireEvent.click(screen.getByText('Next'))
    return screen.findByText('Create pipeline')
  }

  it('sends the target to pre-flight and on create', async () => {
    const create = vi.spyOn(api, 'createPipeline').mockResolvedValue({} as never)
    fireEvent.click(await toReview())

    await waitFor(() => expect(create).toHaveBeenCalled())
    expect(vi.mocked(api.validatePipeline).mock.calls[0][0].target_config).toEqual({
      namespace: 'sales',
      table: 'orders',
    })
    expect(create.mock.calls[0][0].target_config).toEqual({ namespace: 'sales', table: 'orders' })
  })

  it("names the default table by the destination's naming choice, and sends the choice", async () => {
    // Snowflake's: upper snake case by default, as the engine's default_table writes it.
    const names = {
      type: 'string',
      title: 'Names',
      enum: ['upper_snake', 'as_source'],
      default: 'upper_snake',
      'x-enum-titles': { upper_snake: 'Upper snake case', as_source: 'As in the source' },
      'x-names': true,
    }
    vi.spyOn(api, 'catalogConnectors').mockResolvedValue(
      catalog().map((c) =>
        c.role === 'destination' && c.target_schema
          ? { ...c, target_schema: { properties: { names, ...c.target_schema.properties } } }
          : c,
      ),
    )
    const create = vi.spyOn(api, 'createPipeline').mockResolvedValue({} as never)
    await toDestination()
    await waitFor(() => expect(tableInput().value).toBe('ORDERS'))
    fireEvent.click(screen.getByLabelText('As in the source'))
    expect(tableInput().value).toBe('orders')
    fireEvent.click(screen.getByLabelText('Upper snake case'))
    expect(tableInput().value).toBe('ORDERS')

    await waitFor(() => expect(nextButton().disabled).toBe(false))
    fireEvent.click(screen.getByText('Next'))
    await screen.findByRole('heading', { name: 'Columns & key' })
    await pickKeyAndGoOn()
    await screen.findByRole('heading', { name: 'Behavior' })
    await waitFor(() => expect(nextButton().disabled).toBe(false))
    fireEvent.click(screen.getByText('Next'))
    const summaryNames = [...document.querySelectorAll('.summary dt')].find((d) => d.textContent === 'Names')
    expect(summaryNames?.nextElementSibling?.textContent).toBe('Upper snake case')
    fireEvent.click(await screen.findByText('Create pipeline'))

    await waitFor(() => expect(create).toHaveBeenCalled())
    expect(create.mock.calls[0][0].target_config).toEqual({
      names: 'upper_snake',
      namespace: 'sales',
      table: 'ORDERS',
    })
  })

  it('sends only the table when the destination connection fixes the schema', async () => {
    vi.spyOn(api, 'listConnections').mockResolvedValue(
      connections.map((c) => (c.id === 'd1' ? { ...c, config: { schema: 'dst' }, namespace: 'dst' } : c)),
    )
    destNamespaces = ['dst']
    const create = vi.spyOn(api, 'createPipeline').mockResolvedValue({} as never)
    fireEvent.click(await toReview())

    await waitFor(() => expect(create).toHaveBeenCalled())
    expect(create.mock.calls[0][0].target_config).toEqual({ table: 'orders' })
  })

  it('sends no target for a destination that declares none', async () => {
    vi.spyOn(api, 'catalogConnectors').mockResolvedValue(catalog({ withTarget: false }))
    const create = vi.spyOn(api, 'createPipeline').mockResolvedValue({} as never)
    renderWizard()
    await screen.findByRole('heading', { name: 'Route' })
    await choose('Source connection', 'pg-src (PostgreSQL)')
    await choose('Schema', 'sales')
    await choose('Table / stream', 'orders')
    await choose('Destination connection', 'pg-dst (PostgreSQL)')
    fireEvent.click(screen.getByText('Next'))
    await screen.findByRole('heading', { name: 'Columns & key' })
    await pickKeyAndGoOn()
    await screen.findByRole('heading', { name: 'Behavior' })
    await waitFor(() => expect(nextButton().disabled).toBe(false))
    fireEvent.click(screen.getByText('Next'))
    fireEvent.click(await screen.findByText('Create pipeline'))

    await waitFor(() => expect(create).toHaveBeenCalled())
    expect(create.mock.calls[0][0].target_config).toBeUndefined()
    expect(screen.queryByLabelText('Table')).toBeNull()
  })

  it('restores a hand-typed table and schema after a reload', async () => {
    seedDraft({
      sourceConnId: 's1',
      namespace: 'sales',
      stream: 'orders',
      destConnId: 'd1',
      destNamespace: 'archive',
      destTable: 'orders_copy',
    })
    destNamespaces = ['public', 'archive']
    renderWizard()

    await waitFor(() => expect(tableInput().value).toBe('orders_copy'))
    expect(targetSchemaTrigger().textContent).toContain('archive')
  })

  it('checks again, and drops the earlier answer, when what it would send changes on the last step', async () => {
    // On a reload the pipelines already writing the destination can arrive after the columns:
    // pre-flight had by then passed `orders`, and its answer stayed over `sales_orders`.
    seedDraft({
      sourceConnId: 's1',
      namespace: 'sales',
      stream: 'orders',
      destConnId: 'd1',
      readStrategy: 'FULL_LOAD',
      writeMode: 'MERGE',
      deleteStrategy: 'IGNORE',
      primaryKey: ['id'],
    })
    let targets: (v: Awaited<ReturnType<typeof api.listTargets>>) => void = () => {}
    vi.spyOn(api, 'listTargets').mockImplementation(() => new Promise((resolve) => (targets = resolve)))
    const answers: ((v: { valid: boolean; errors: string[] }) => void)[] = []
    const validate = vi
      .spyOn(api, 'validatePipeline')
      .mockImplementation(() => new Promise((resolve) => answers.push(resolve)))
    renderWizard('/pipelines/new?step=4')
    await waitFor(() => expect(answers.length).toBe(1))
    await act(async () => answers[0]({ valid: true, errors: [] }))
    await screen.findByText(/Pre-flight passed/)

    await act(async () =>
      targets({
        targets: [{ namespace: 'sales', table: 'orders', pipeline: { id: 'p1', name: 'sales-orders' } }],
      }),
    )
    await waitFor(() => expect(answers.length).toBe(2))
    expect(screen.queryByText(/Pre-flight passed/)).toBeNull()
    expect(validate.mock.calls[1][0].target_config).toMatchObject({ table: 'sales_orders' })
    await act(async () => answers[1]({ valid: false, errors: ['key is not unique'] }))
    expect(screen.getByText(/key is not unique/)).toBeInTheDocument()
  })
})

describe('Wizard source primary key', () => {
  const sch = (primary_key: string[] = []) => ({
    stream: 'orders',
    columns: { id: 'integer', region: 'text', name: 'text' },
    not_null: [],
    sampled: false,
    cdc: true,
    primary_key,
  })

  const boxes = () => [
    ...document.querySelectorAll<HTMLInputElement>('table input[aria-label$="in primary key"]'),
  ]
  const next = () => screen.getByText('Next') as HTMLButtonElement

  async function toKey() {
    renderWizard()
    await screen.findByRole('heading', { name: 'Route' })
    await choose('Source connection', 'pg-src (PostgreSQL)')
    await choose('Table / stream', 'orders')
    await choose('Destination connection', 'pg-dst (PostgreSQL)')
    fireEvent.click(next())
    await screen.findByRole('heading', { name: 'Columns & key' })
  }

  it("preselects the source's key and locks it", async () => {
    vi.mocked(api.streamSchema).mockResolvedValue(sch(['id', 'region']))
    await toKey()

    await waitFor(() => expect(boxes().map((b) => b.checked)).toEqual([true, true, false]))
    expect(boxes().every((b) => b.disabled)).toBe(true)
    expect(screen.getByText(/taken from the source/i)).toBeInTheDocument()
    expect(next().disabled).toBe(false)
  })

  it("sends the source's key on pre-flight and on create", async () => {
    vi.mocked(api.streamSchema).mockResolvedValue(sch(['id', 'region']))
    const create = vi.spyOn(api, 'createPipeline').mockResolvedValue({} as never)
    await toKey()
    await waitFor(() => expect(next().disabled).toBe(false))
    fireEvent.click(next())
    await screen.findByRole('heading', { name: 'Behavior' })
    await waitFor(() => expect(next().disabled).toBe(false))
    fireEvent.click(next())
    fireEvent.click(await screen.findByText('Create pipeline'))

    await waitFor(() => expect(create).toHaveBeenCalled())
    expect(create.mock.calls[0][0].primary_key_columns).toEqual(['id', 'region'])
    expect(vi.mocked(api.validatePipeline).mock.calls[0][0].primary_key_columns).toEqual(['id', 'region'])
  })

  describe('on a source that declares its keys (#580, #581)', () => {
    const declaring = (
      unique_keys: { columns: string[]; primary: boolean }[],
      view = false,
      not_null = ['id', 'region', 'name'],
    ) => ({
      ...sch(unique_keys.find((k) => k.primary)?.columns ?? []),
      not_null,
      unique_keys,
      view,
    })
    const pk = { columns: ['id'], primary: true }
    const byRegion = { columns: ['region', 'name'], primary: false }
    const accept = () => screen.getByRole('switch', { name: 'Accept the unverified key' })

    async function create() {
      const sent = vi.spyOn(api, 'createPipeline').mockResolvedValue({} as never)
      fireEvent.click(next())
      await screen.findByRole('heading', { name: 'Behavior' })
      await waitFor(() => expect(next().disabled).toBe(false))
      fireEvent.click(next())
      fireEvent.click(await screen.findByText('Create pipeline'))
      await waitFor(() => expect(sent).toHaveBeenCalled())
      return sent.mock.calls[0][0]
    }

    it('offers the primary key and each unique key, and sends the one chosen with nothing to accept', async () => {
      vi.mocked(api.streamSchema).mockResolvedValue(declaring([pk, byRegion]))
      await toKey()

      expect(await screen.findByRole('radio', { name: 'Primary key (id)' })).toBeChecked()
      expect(boxes().map((b) => b.checked)).toEqual([true, false, false])
      fireEvent.click(screen.getByRole('radio', { name: 'Unique key (region, name)' }))
      expect(boxes().map((b) => b.checked)).toEqual([false, true, true])
      expect(boxes().every((b) => b.disabled)).toBe(true)
      expect(screen.queryByRole('note')).toBeNull()

      const body = await create()
      expect(body.primary_key_columns).toEqual(['region', 'name'])
      expect(body).not.toHaveProperty('accept_unverified_key')
      expect(vi.mocked(api.validatePipeline).mock.calls[0][0]).not.toHaveProperty('accept_unverified_key')
    })

    it('warns before moving on from other columns, and sends the acceptance as replacing a key', async () => {
      vi.mocked(api.streamSchema).mockResolvedValue(declaring([pk]))
      await toKey()

      fireEvent.click(await screen.findByRole('radio', { name: 'Other columns' }))
      expect(next().disabled).toBe(true)
      fireEvent.click(boxes()[1])
      expect(screen.getByRole('note')).toHaveTextContent('it replaces the key the table declares')
      expect(screen.getByRole('note')).toHaveTextContent('the destination keeps only one of them')
      expect(next().disabled).toBe(true)
      expect(screen.getByText('Accept the unverified key to go on.')).toBeInTheDocument()
      fireEvent.click(accept())
      expect(next().disabled).toBe(false)

      const body = await create()
      // The summary said so before Create.
      expect(
        screen.getByText("Used in place of the table's declared key: accepted by you"),
      ).toBeInTheDocument()
      expect(body.primary_key_columns).toEqual(['region'])
      expect(body.accept_unverified_key).toBe('REPLACES_SOURCE_KEY')
      expect(vi.mocked(api.validatePipeline).mock.calls[0][0].accept_unverified_key).toBe(
        'REPLACES_SOURCE_KEY',
      )
    })

    it('asks again when the accepted key changes', async () => {
      vi.mocked(api.streamSchema).mockResolvedValue(declaring([]))
      await toKey()
      await waitFor(() => expect(boxes().length).toBe(3))
      fireEvent.click(boxes()[1])
      fireEvent.click(accept())
      expect(next().disabled).toBe(false)
      fireEvent.click(boxes()[2])
      expect(accept()).not.toBeChecked()
      expect(next().disabled).toBe(true)
    })

    it('needs no acceptance for columns that hold a declared key whole', async () => {
      vi.mocked(api.streamSchema).mockResolvedValue(declaring([pk]))
      await toKey()
      fireEvent.click(await screen.findByRole('radio', { name: 'Other columns' }))
      fireEvent.click(boxes()[0])
      fireEvent.click(boxes()[1])
      expect(screen.queryByRole('note')).toBeNull()
      expect(next().disabled).toBe(false)
    })

    it('asks for a declared key with a column beside it that can be empty to be accepted', async () => {
      // As the engine judges it: such a key is not one the table vouches for.
      vi.mocked(api.streamSchema).mockResolvedValue(declaring([pk], false, ['id']))
      await toKey()
      fireEvent.click(await screen.findByRole('radio', { name: 'Other columns' }))
      fireEvent.click(boxes()[0])
      expect(screen.queryByRole('note')).toBeNull()
      fireEvent.click(boxes()[1])
      expect(accept()).not.toBeChecked()
      expect(next().disabled).toBe(true)
    })

    it('does not take a key accepted on one view as accepted on the next one chosen', async () => {
      vi.spyOn(api, 'listStreams').mockResolvedValue({ streams: ['orders', 'late'], pipelines: {} })
      vi.mocked(api.streamSchema).mockResolvedValue(declaring([], true))
      await toKey()
      await waitFor(() => expect(boxes().length).toBe(3))
      fireEvent.click(boxes()[0])
      fireEvent.click(accept())
      expect(accept()).toBeChecked()

      fireEvent.click(screen.getByText('Back'))
      await screen.findByRole('heading', { name: 'Route' })
      await choose('Table / stream', 'late')
      fireEvent.click(next())
      await screen.findByRole('heading', { name: 'Columns & key' })
      await waitFor(() => expect(boxes().length).toBe(3))
      if (!boxes()[0].checked) fireEvent.click(boxes()[0])
      expect(accept()).not.toBeChecked()
      expect(next().disabled).toBe(true)
    })

    it('offers no row cap with a key the source cannot prove, and sends none', async () => {
      vi.mocked(api.streamSchema).mockResolvedValue(declaring([], true))
      await toKey()
      await waitFor(() => expect(boxes().length).toBe(3))
      fireEvent.click(boxes()[0])
      fireEvent.click(accept())
      fireEvent.click(next())
      await screen.findByRole('heading', { name: 'Behavior' })
      fireEvent.click(screen.getByRole('radio', { name: /Incremental/ }))
      expect(
        await screen.findByText(
          'Rows per run is not offered here: it needs a key the source table declares.',
        ),
      ).toBeInTheDocument()
      expect(screen.queryByLabelText(/Rows per run/)).toBeNull()
    })

    it('keeps a declared key locked for someone who may not override one', async () => {
      signInAs('MEMBER')
      vi.mocked(api.streamSchema).mockResolvedValue(declaring([pk]))
      await toKey()
      await waitFor(() => expect(boxes().map((b) => b.checked)).toEqual([true, false, false]))
      expect(boxes().every((b) => b.disabled)).toBe(true)
      expect(screen.queryByRole('radio', { name: 'Other columns' })).toBeNull()
      expect(screen.getByText(/taken from the source/i)).toBeInTheDocument()
    })

    it('lets anyone set the key of a view, once they accept that it cannot be checked', async () => {
      signInAs('MEMBER')
      vi.mocked(api.streamSchema).mockResolvedValue(declaring([], true))
      await toKey()
      await waitFor(() => expect(boxes().length).toBe(3))
      fireEvent.click(boxes()[0])
      expect(screen.getByRole('note')).toHaveTextContent('a view declares no key')
      fireEvent.click(accept())

      fireEvent.click(next())
      await screen.findByRole('heading', { name: 'Behavior' })
      // No change read takes such a key, and the step says why.
      expect(offered('read')).toEqual(['Full load', 'Incremental'])
      expect(screen.getByText('CDC: it needs a key the source table declares.')).toBeInTheDocument()
      await waitFor(() => expect(next().disabled).toBe(false))
      const sent = vi.spyOn(api, 'createPipeline').mockResolvedValue({} as never)
      fireEvent.click(next())
      fireEvent.click(await screen.findByText('Create pipeline'))
      await waitFor(() => expect(sent).toHaveBeenCalled())
      expect(sent.mock.calls[0][0].accept_unverified_key).toBe('NO_SOURCE_KEY')
    })

    it('does not keep an acceptance across a reload', async () => {
      vi.mocked(api.streamSchema).mockResolvedValue(declaring([pk]))
      seedDraft({
        sourceConnId: 's1',
        stream: 'orders',
        destConnId: 'd1',
        primaryKey: ['region'],
        keyOwn: true,
      })
      renderWizard('/pipelines/new?step=3')
      await screen.findByRole('heading', { name: 'Columns & key' })
      expect(await screen.findByRole('radio', { name: 'Other columns' })).toBeChecked()
      expect(boxes().map((b) => b.checked)).toEqual([false, true, false])
      expect(accept()).not.toBeChecked()
    })
  })

  it('leaves the choice to the user when the source has no key', async () => {
    vi.mocked(api.streamSchema).mockResolvedValue(sch([]))
    await toKey()

    await waitFor(() => expect(boxes().length).toBe(3))
    expect(boxes().every((b) => !b.disabled && !b.checked)).toBe(true)
    expect(next().disabled).toBe(true)
    fireEvent.click(boxes()[0])
    await waitFor(() => expect(next().disabled).toBe(false))
  })

  it('treats a server that sends no key as having none', async () => {
    vi.mocked(api.streamSchema).mockResolvedValue(sch(undefined))
    await toKey()

    await waitFor(() => expect(boxes().length).toBe(3))
    expect(boxes().every((b) => !b.disabled)).toBe(true)
  })

  it("replaces a key the user ticked earlier with the new table's own key", async () => {
    vi.mocked(api.listStreams).mockResolvedValue({ streams: ['orders', 'items'], pipelines: {} })
    vi.mocked(api.streamSchema).mockResolvedValueOnce(sch([]))
    await toKey()
    await waitFor(() => expect(boxes().length).toBe(3))
    fireEvent.click(boxes()[2])

    fireEvent.click(screen.getByText('Back'))
    await screen.findByRole('heading', { name: 'Route' })
    vi.mocked(api.streamSchema).mockResolvedValue(sch(['id']))
    await choose('Table / stream', 'items')
    fireEvent.click(next())
    await screen.findByRole('heading', { name: 'Columns & key' })

    await waitFor(() => expect(boxes().map((b) => b.checked)).toEqual([true, false, false]))
    expect(boxes().every((b) => b.disabled)).toBe(true)
  })

  it('does not keep a source key for the next table when that one has none', async () => {
    vi.mocked(api.listStreams).mockResolvedValue({ streams: ['orders', 'items'], pipelines: {} })
    vi.mocked(api.streamSchema).mockResolvedValueOnce(sch(['id']))
    await toKey()
    await waitFor(() => expect(boxes().every((b) => b.disabled)).toBe(true))

    fireEvent.click(screen.getByText('Back'))
    await screen.findByRole('heading', { name: 'Route' })
    vi.mocked(api.streamSchema).mockResolvedValue(sch([]))
    await choose('Table / stream', 'items')
    fireEvent.click(next())
    await screen.findByRole('heading', { name: 'Columns & key' })

    await waitFor(() => expect(boxes().length).toBe(3))
    expect(boxes().every((b) => !b.disabled && !b.checked)).toBe(true)
  })

  it("restores the source's key, not a stale one, after a reload", async () => {
    vi.mocked(api.streamSchema).mockResolvedValue(sch(['id']))
    seedDraft({
      sourceConnId: 's1',
      stream: 'orders',
      destConnId: 'd1',
      primaryKey: ['name'],
    })
    renderWizard('/pipelines/new?step=2')
    await screen.findByRole('heading', { name: 'Columns & key' })

    await waitFor(() => expect(boxes().map((b) => b.checked)).toEqual([true, false, false]))
  })
})

describe('Wizard type changes', () => {
  it('stops on a type change unless Rebuild is picked, and sends the pick', async () => {
    const create = vi.spyOn(api, 'createPipeline').mockResolvedValue({} as never)
    await toBehaviorStep()
    await waitFor(() => expect(offered('type-change')).toEqual(['Stop', 'Rebuild']))
    const checked = [...document.querySelectorAll<HTMLInputElement>('.option-card input')].find(
      (i) => i.name === 'type-change' && i.checked,
    )
    expect(checked?.closest('label')?.querySelector('.t')?.textContent).toBe('Stop')
    pick('type-change', 'REBUILD')
    fireEvent.click(nextButton())
    await screen.findByText('Create pipeline')
    fireEvent.change(screen.getByRole('textbox', { name: 'Pipeline name' }), { target: { value: 'orders' } })
    fireEvent.click(screen.getByText('Create pipeline'))
    await waitFor(() => expect(create).toHaveBeenCalled())
    expect(create.mock.calls[0][0]).toMatchObject({ type_change: 'REBUILD' })
  })
})

describe('Wizard column choice (#210)', () => {
  async function createWith(untick: string[] = []) {
    const create = vi.spyOn(api, 'createPipeline').mockResolvedValue({} as never)
    await toKeyStep()
    await waitFor(() => expect(keyBox()).toBeTruthy())
    for (const c of untick) fireEvent.click(screen.getByRole('checkbox', { name: `copy ${c}` }))
    await pickKeyAndGoOn()
    await screen.findByRole('heading', { name: 'Behavior' })
    await waitFor(() => expect(nextButton().disabled).toBe(false))
    fireEvent.click(nextButton())
    const button = (await screen.findByText('Create pipeline')) as HTMLButtonElement
    await waitFor(() => expect(button.disabled).toBe(false))
    fireEvent.click(button)
    await waitFor(() => expect(create).toHaveBeenCalled())
    return create.mock.calls[0][0]
  }

  it('sends no column list while every column is copied, so one added later is copied too', async () => {
    const body = await createWith()
    expect((body.read_config as { columns?: string[] } | null)?.columns).toBeUndefined()
  })

  it('sends the columns copied once one is left out', async () => {
    const body = await createWith(['name'])
    expect((body.read_config as { columns?: string[] }).columns).toEqual(['id'])
  })

  it('copies the key even when its box was unticked before it became the key', async () => {
    const body = await createWith(['id', 'name'])
    expect((body.read_config as { columns?: string[] }).columns).toEqual(['id'])
  })
})
