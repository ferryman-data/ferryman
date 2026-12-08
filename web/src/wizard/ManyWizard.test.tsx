import { behaviorName } from '../lib/behaviorTags'
import { act, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { useEffect } from 'react'
import { MemoryRouter, Route, Routes, useLocation, useNavigate } from 'react-router-dom'
import { signInAs } from '../test/signIn'
import ManyWizard from './ManyWizard'
import { MANY_DRAFT_KEY } from './manyDraft'
import { ToastProvider } from '../toast/ToastContext'
import { expectCardLabels } from '../test/cards'
import {
  api,
  ApiError,
  type CatalogOptions,
  type Connection,
  type ConnectorCatalogEntry,
  type Pipeline,
  type StreamSchema,
} from '../api/client'

afterEach(() => {
  vi.restoreAllMocks()
  sessionStorage.clear()
})

let location = ''
// The router's own navigate, for a test that moves as the browser's Back would.
let go: (to: string) => void = () => {}
function LocationProbe() {
  const { pathname, search } = useLocation()
  const navigate = useNavigate()
  useEffect(() => {
    location = pathname + search
    go = navigate
  }, [pathname, search, navigate])
  return null
}

function seedDraft(draft: object) {
  sessionStorage.setItem(MANY_DRAFT_KEY, JSON.stringify({ ...draft, owner: 'u1:t1' }))
}

function renderWizard(at = '/pipelines/new?tables=many', onDone = () => {}) {
  return render(
    <ToastProvider>
      <MemoryRouter initialEntries={[at]}>
        <Routes>
          <Route path="/pipelines/new" element={<ManyWizard onDone={onDone} onCancel={() => {}} />} />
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
  schedule_types: [
    { value: 'FIXED_INTERVAL', description: 'every N' },
    { value: 'MANUAL', description: 'on demand' },
  ],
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

const conn = (id: string, name: string, role: 'source' | 'destination', connector: string): Connection => ({
  id,
  name,
  roles: [role],
  connector,
  database_key: id,
  config: {},
  access_teams: null,
  cloud_credential: null,
  usable: true,
})

const connections: Connection[] = [
  conn('s1', 'pg-src', 'source', 'postgres'),
  conn('s2', 'lake', 'source', 'azure_blob'),
  conn('s3', 'docs', 'source', 'azure_cosmos'),
  conn('s4', 'multi', 'source', 'mssql'),
  conn('d1', 'pg-dst', 'destination', 'postgres'),
]

const connectors: ConnectorCatalogEntry[] = [
  {
    name: 'postgres',
    display_name: 'PostgreSQL',
    role: 'source',
    config_schema: {},
    supported_strategies: ['FULL_LOAD', 'INCREMENTAL', 'CDC'],
  },
  {
    name: 'azure_blob',
    display_name: 'Azure Blob Storage',
    role: 'source',
    config_schema: {},
    supported_strategies: ['FULL_LOAD', 'INCREMENTAL'],
    browsable_streams: true,
    read_schema: { properties: { file_format: { type: 'string', enum: ['csv'] } } },
  },
  {
    name: 'azure_cosmos',
    display_name: 'Azure Cosmos DB',
    role: 'source',
    config_schema: {},
    supported_strategies: ['FULL_LOAD', 'INCREMENTAL'],
    read_schema: { properties: { json_columns: { type: 'string', enum: ['fields', 'payload'] } } },
  },
  {
    name: 'mssql',
    display_name: 'SQL Server',
    role: 'source',
    config_schema: {},
    supported_strategies: ['FULL_LOAD', 'INCREMENTAL'],
    namespace: { key: 'schema', label: 'Schema', default: 'dbo', separator: '.' },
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

const TABLES = ['customers', 'orders', 'regions']

const schemaOf = (stream: string, over: Partial<StreamSchema> = {}): StreamSchema => ({
  stream,
  columns: { id: 'integer', name: 'text', updated_at: 'timestamp with time zone' },
  not_null: ['id'],
  primary_key: ['id'],
  sampled: false,
  cdc: true,
  ...over,
})

// What each table's schema read answers; a test replaces an entry to change one table.
let schemas: Record<string, Partial<StreamSchema> | Error>

beforeEach(() => {
  signInAs('ADMIN')
  schemas = { regions: { columns: { id: 'integer', name: 'text' } } }
  vi.spyOn(api, 'listConnections').mockResolvedValue(connections)
  vi.spyOn(api, 'catalogConnectors').mockResolvedValue(connectors)
  vi.spyOn(api, 'catalogOptions').mockResolvedValue(options)
  vi.spyOn(api, 'listStreams').mockResolvedValue({ streams: TABLES, pipelines: {} })
  vi.spyOn(api, 'listNamespaces').mockResolvedValue({ namespaces: ['dbo', 'sales'] })
  vi.spyOn(api, 'streamSchema').mockImplementation(async (_id, stream) => {
    const answer = schemas[stream]
    if (answer instanceof Error) throw answer
    return schemaOf(stream, answer)
  })
  vi.spyOn(api, 'validatePipeline').mockResolvedValue({ valid: true, errors: [] })
  vi.spyOn(api, 'listPipelines').mockResolvedValue([])
})

async function openSelect(labelText: string) {
  let trigger: HTMLElement | undefined
  await waitFor(() => {
    const label = [...document.querySelectorAll('label')].find((l) => l.textContent?.startsWith(labelText))
    trigger = label?.querySelector('button[role=combobox]') as HTMLElement | undefined
    expect(trigger).toBeTruthy()
    expect(trigger).toBeEnabled()
  })
  fireEvent.click(trigger as HTMLElement)
}

async function choose(labelText: string, optionText: string) {
  await openSelect(labelText)
  let opt: HTMLElement | undefined
  await waitFor(() => {
    opt = [...document.querySelectorAll<HTMLElement>('[role=option]')].find((o) =>
      o.textContent?.startsWith(optionText),
    )
    expect(opt).toBeTruthy()
  })
  fireEvent.click(opt as HTMLElement)
}

function pick(group: string, value: string) {
  const el = [...document.querySelectorAll<HTMLInputElement>('.option-card input')].find(
    (i) => i.name === group && i.closest('label')?.querySelector('.t')?.textContent === behaviorName(value),
  )
  if (!el) throw new Error(`no ${group} option ${value}`)
  fireEvent.click(el)
}

const next = () => screen.getByRole('button', { name: 'Next' })
const why = () => document.getElementById('wizard-why')?.textContent ?? ''
const tick = (name: string) => fireEvent.click(screen.getByRole('checkbox', { name }))
const stepHeading = () => screen.getByRole('heading', { level: 2 }).textContent

// Route filled in: the source, the given tables, the destination.
async function fillRoute(tables = TABLES) {
  await choose('Source connection', 'pg-src')
  await waitFor(() => expect(screen.getByRole('checkbox', { name: tables[0] })).toBeInTheDocument())
  for (const t of tables) tick(t)
  await choose('Destination connection', 'pg-dst')
}

describe('ManyWizard route', () => {
  it('names its four steps', async () => {
    renderWizard()
    expect([...document.querySelectorAll('ol.steps .step-name')].map((n) => n.textContent)).toEqual([
      'Route',
      'Behavior',
      'Schedule',
      'Review & create',
    ])
  })

  it('lists a folder source and a source with read settings disabled, saying why', async () => {
    renderWizard()
    await openSelect('Source connection')
    const option = (name: string) =>
      [...document.querySelectorAll<HTMLElement>('[role=option]')].find((o) =>
        o.textContent?.startsWith(name),
      )
    await waitFor(() => expect(option('lake')).toBeTruthy())
    expect(option('lake')).toHaveAttribute('aria-disabled', 'true')
    expect(option('lake')).toHaveTextContent('Folders are set up one at a time')
    expect(option('docs')).toHaveAttribute('aria-disabled', 'true')
    expect(option('docs')).toHaveTextContent('Its read settings are chosen one table at a time')
    expect(option('pg-src')).not.toHaveAttribute('aria-disabled', 'true')
  })

  it('says what Next is waiting for, field by field', async () => {
    renderWizard()
    await waitFor(() => expect(why()).toBe('Pick a source connection.'))
    expect(next()).toBeDisabled()
    await choose('Source connection', 'pg-src')
    await waitFor(() => expect(why()).toBe('Pick at least one table.'))
    await waitFor(() => expect(screen.getByRole('checkbox', { name: 'orders' })).toBeInTheDocument())
    tick('orders')
    expect(why()).toBe('Pick a destination connection.')
    await choose('Destination connection', 'pg-dst')
    await waitFor(() => expect(next()).toBeEnabled())
    expect(why()).toBe('')
  })

  it('asks a source that leaves its schema open for it before listing tables', async () => {
    renderWizard()
    await choose('Source connection', 'multi')
    await waitFor(() => expect(why()).toBe('Pick a schema.'))
    expect(api.listStreams).not.toHaveBeenCalled()
    await choose('Schema', 'sales')
    await waitFor(() => expect(api.listStreams).toHaveBeenCalledWith('s4', 'sales'))
  })

  it('clears the ticked tables when the schema changes', async () => {
    renderWizard()
    await choose('Source connection', 'multi')
    await choose('Schema', 'sales')
    await waitFor(() => expect(screen.getByRole('checkbox', { name: 'orders' })).toBeInTheDocument())
    tick('orders')
    expect(screen.getByRole('checkbox', { name: 'orders' })).toBeChecked()
    await choose('Schema', 'dbo')
    await waitFor(() => expect(screen.getByRole('checkbox', { name: 'orders' })).not.toBeChecked())
  })

  it('keeps tables=many in the address across Next and Back', async () => {
    renderWizard()
    await fillRoute(['orders'])
    await waitFor(() => expect(next()).toBeEnabled())
    fireEvent.click(next())
    await waitFor(() => expect(stepHeading()).toBe('Behavior'))
    expect(location).toBe('/pipelines/new?tables=many&step=2')
    fireEvent.click(screen.getByRole('button', { name: 'Back' }))
    await waitFor(() => expect(stepHeading()).toBe('Route'))
    expect(location).toBe('/pipelines/new?tables=many&step=1')
  })
})

describe('ManyWizard schema reads', () => {
  it('reads each ticked table once on leaving Route, four at a time', async () => {
    const many = Array.from({ length: 9 }, (_, i) => `t${i}`)
    vi.mocked(api.listStreams).mockResolvedValue({ streams: many, pipelines: {} })
    let inFlight = 0
    let most = 0
    const release: (() => void)[] = []
    vi.mocked(api.streamSchema).mockImplementation(async (_id, stream) => {
      inFlight++
      most = Math.max(most, inFlight)
      await new Promise<void>((r) => release.push(r))
      inFlight--
      return schemaOf(stream)
    })
    renderWizard()
    await fillRoute(many)
    await waitFor(() => expect(next()).toBeEnabled())
    fireEvent.click(next())
    await waitFor(() => expect(release.length).toBe(4))
    while (vi.mocked(api.streamSchema).mock.calls.length < 9 || inFlight > 0) {
      await act(async () => {
        release.splice(0).forEach((r) => r())
        await Promise.resolve()
      })
    }
    expect(most).toBe(4)
    expect(
      vi
        .mocked(api.streamSchema)
        .mock.calls.map((c) => c[1])
        .sort(),
    ).toEqual([...many].sort())
  })
})

describe('ManyWizard behavior', () => {
  async function toBehavior() {
    renderWizard()
    await fillRoute()
    await waitFor(() => expect(next()).toBeEnabled())
    fireEvent.click(next())
    await waitFor(() => expect(stepHeading()).toBe('Behavior'))
  }

  it("offers the source's read strategies", async () => {
    await toBehavior()
    const offered = [...document.querySelectorAll<HTMLInputElement>('.option-card input')]
      .filter((i) => i.name === 'read')
      .map((i) => i.closest('label')?.querySelector('.t')?.textContent)
    expect(offered).toEqual(['Full load', 'Incremental', 'CDC'])
  })

  it('offers as a cursor the columns of the ticked tables, with how many have each', async () => {
    await toBehavior()
    pick('read', 'INCREMENTAL')
    await waitFor(() => expect(why()).toBe('Pick a cursor column for Incremental.'))
    await openSelect('Cursor column')
    await waitFor(() =>
      expect([...document.querySelectorAll('[role=option]')].map((o) => o.textContent)).toEqual([
        'id: 3 of 3 tables',
        'name: 3 of 3 tables',
        'updated_at: 2 of 3 tables',
      ]),
    )
    fireEvent.click(
      [...document.querySelectorAll<HTMLElement>('[role=option]')].find((o) =>
        o.textContent?.startsWith('updated_at'),
      ) as HTMLElement,
    )
    await waitFor(() => expect(next()).toBeEnabled())
  })

  it('says the cursor is waiting while the tables are read', async () => {
    const release: (() => void)[] = []
    vi.mocked(api.streamSchema).mockImplementation(async (_id, stream) => {
      await new Promise<void>((r) => release.push(r))
      return schemaOf(stream)
    })
    await toBehavior()
    pick('read', 'INCREMENTAL')
    const cursor = () =>
      [...document.querySelectorAll('label')]
        .find((l) => l.textContent?.startsWith('Cursor column'))
        ?.querySelector('button[role=combobox]') as HTMLElement
    await waitFor(() => expect(cursor()).toHaveTextContent('Reading 0 of 3 tables…'))
    expect(cursor()).toBeDisabled()
    expect(why()).toBe("Reading the tables' columns…")
    await act(async () => {
      release.splice(0).forEach((r) => r())
      await Promise.resolve()
    })
    await waitFor(() => expect(cursor()).toBeEnabled())
  })

  it('goes on to Schedule, which asks no name', async () => {
    await toBehavior()
    fireEvent.click(next())
    await waitFor(() => expect(stepHeading()).toBe('Schedule'))
    expect(screen.queryByLabelText(/Pipeline name/)).toBeNull()
    expect(screen.getByText('Stop a run after')).toBeInTheDocument()
  })
})

describe('ManyWizard draft', () => {
  it('restores the route, the ticked tables and the behavior, and reads the columns again', async () => {
    seedDraft({
      sourceConnId: 's1',
      namespace: '',
      tables: ['customers', 'orders'],
      destConnId: 'd1',
      readStrategy: 'INCREMENTAL',
      cursorColumn: 'updated_at',
    })
    renderWizard('/pipelines/new?tables=many&step=2')
    await waitFor(() => expect(stepHeading()).toBe('Behavior'))
    await waitFor(() => expect(api.streamSchema).toHaveBeenCalledTimes(2))
    const cursor = () =>
      [...document.querySelectorAll('label')]
        .find((l) => l.textContent?.startsWith('Cursor column'))
        ?.querySelector('button[role=combobox]') as HTMLElement
    await waitFor(() => expect(cursor()).toHaveTextContent('updated_at: 2 of 2 tables'))
    fireEvent.click(screen.getByRole('button', { name: 'Back' }))
    await waitFor(() => expect(screen.getByRole('checkbox', { name: 'orders' })).toBeChecked())
    expect(screen.getByRole('checkbox', { name: 'regions' })).not.toBeChecked()
  })

  it('keeps what is chosen as it is chosen, and drops it on Cancel', async () => {
    renderWizard()
    await fillRoute(['orders'])
    await waitFor(() =>
      expect(JSON.parse(sessionStorage.getItem(MANY_DRAFT_KEY) ?? '{}')).toMatchObject({
        sourceConnId: 's1',
        tables: ['orders'],
        destConnId: 'd1',
      }),
    )
    fireEvent.click(screen.getByRole('button', { name: 'Cancel' }))
    expect(sessionStorage.getItem(MANY_DRAFT_KEY)).toBeNull()
  })
})

describe('ManyWizard review', () => {
  // Route, Behavior (the given read strategy) and Schedule (the given type), then the review.
  async function toReview(read = 'FULL_LOAD', schedule = 'FIXED_INTERVAL', onDone = () => {}) {
    renderWizard(undefined, onDone)
    await fillRoute()
    await waitFor(() => expect(next()).toBeEnabled())
    fireEvent.click(next())
    await waitFor(() => expect(stepHeading()).toBe('Behavior'))
    if (read !== 'FULL_LOAD') pick('read', read)
    await waitFor(() => expect(next()).toBeEnabled())
    fireEvent.click(next())
    await waitFor(() => expect(stepHeading()).toBe('Schedule'))
    if (schedule !== 'FIXED_INTERVAL') pick('schedule', schedule)
    fireEvent.click(next())
    await waitFor(() => expect(stepHeading()).toBe('Review & create'))
  }

  const results = () =>
    [...document.querySelectorAll('table.grid tbody tr')].map((tr) => [
      tr.children[0].textContent,
      tr.children[tr.children.length - 1].textContent,
    ])
  const summary = () => document.querySelector('.many-summary')?.textContent ?? ''
  const create = (n: number) =>
    screen.getByRole('button', { name: n === 1 ? 'Create 1 pipeline' : `Create ${n} pipelines` })
  const made = (name: string) => ({ id: `id-${name}`, name }) as Pipeline

  it('lists what each table gets, and leaves out one that has no key with the reason', async () => {
    schemas.regions = { primary_key: [] }
    await toReview()
    await waitFor(() => expect(summary()).toBe('3 tables: 2 ready, 1 left out'))
    expect(results()).toEqual([
      ['customers', 'Ready'],
      ['orders', 'Ready'],
      ['regions', 'Left out: It has no primary key'],
    ])
    expect(create(2)).toBeEnabled()
    expect(screen.getByText('customers → pg-dst')).toBeInTheDocument()
    expectCardLabels(document.querySelector('table.grid') as HTMLTableElement)
  })

  it('leaves out a table pre-flight refuses, in its words', async () => {
    vi.mocked(api.validatePipeline).mockImplementation(async (body) =>
      body.stream === 'orders'
        ? { valid: false, errors: ['wal_level is replica', 'no slot'] }
        : { valid: true, errors: [] },
    )
    await toReview()
    await waitFor(() => expect(summary()).toBe('3 tables: 2 ready, 1 left out'))
    expect(results()[1]).toEqual(['orders', 'Left out: wal_level is replica; no slot'])
  })

  it('counts a table as ready when pre-flight could not run, and says so once', async () => {
    vi.mocked(api.validatePipeline).mockRejectedValue(new Error('down'))
    await toReview()
    await waitFor(() => expect(summary()).toBe('3 tables: 3 ready, 0 left out'))
    expect(
      screen.getAllByText('Pre-flight validation could not run — the server will validate on create.'),
    ).toHaveLength(1)
  })

  it('says how many first runs will queue, for a schedule that runs by itself', async () => {
    await toReview()
    await waitFor(() => expect(summary()).toContain('3 ready'))
    expect(
      screen.getByText(
        '3 first runs will queue as soon as the pipelines are created, and run as workers are free.',
      ),
    ).toBeInTheDocument()
  })

  it("says how many first runs run at a time under the connections' limits", async () => {
    vi.mocked(api.listConnections).mockResolvedValue(
      connections.map((c) =>
        c.id === 's1'
          ? { ...c, max_concurrent_runs: 4 }
          : c.id === 'd1'
            ? { ...c, max_concurrent_runs: 2 }
            : c,
      ),
    )
    await toReview()
    await waitFor(() => expect(summary()).toContain('3 ready'))
    expect(
      screen.getByText(
        '3 first runs will queue as soon as the pipelines are created, and run at most 2 at a time.',
      ),
    ).toBeInTheDocument()
  })

  it('takes the one limit there is', async () => {
    vi.mocked(api.listConnections).mockResolvedValue(
      connections.map((c) => (c.id === 's1' ? { ...c, max_concurrent_runs: 1 } : c)),
    )
    await toReview()
    await waitFor(() => expect(summary()).toContain('3 ready'))
    expect(
      screen.getByText(
        '3 first runs will queue as soon as the pipelines are created, and run at most 1 at a time.',
      ),
    ).toBeInTheDocument()
  })

  it('says nothing about first runs for a manual schedule', async () => {
    await toReview('FULL_LOAD', 'Manual')
    await waitFor(() => expect(summary()).toContain('3 ready'))
    expect(screen.queryByText(/first runs? will queue/)).toBeNull()
  })

  it('creates a pipeline per ready table, in order, with what the wizard of one would send', async () => {
    const onDone = vi.fn()
    const createPipeline = vi.spyOn(api, 'createPipeline').mockImplementation(async (body) => made(body.name))
    await toReview('FULL_LOAD', 'FIXED_INTERVAL', onDone)
    await waitFor(() => expect(create(3)).toBeEnabled())
    fireEvent.click(create(3))
    await waitFor(() => expect(results().map((r) => r[1])).toEqual(['Created', 'Created', 'Created']))
    expect(createPipeline.mock.calls.map((c) => c[0].stream)).toEqual(['customers', 'orders', 'regions'])
    expect(createPipeline.mock.calls[0][0]).toEqual({
      name: 'customers → pg-dst',
      source_connection_id: 's1',
      destination_connection_id: 'd1',
      stream: 'customers',
      read_strategy: 'FULL_LOAD',
      write_mode: 'MERGE',
      delete_strategy: 'IGNORE',
      primary_key_columns: ['id'],
      read_config: null,
      target_config: undefined,
      type_change: 'STOP',
      lineage_columns: [],
      schedule_type: 'FIXED_INTERVAL',
      schedule_config: { interval_seconds: 900 },
      max_retries: 3,
      retry_delay_seconds: 60,
    })
    expect(screen.getByRole('link', { name: 'orders → pg-dst' })).toHaveAttribute(
      'href',
      '/pipelines/id-orders → pg-dst',
    )
    expect(screen.queryByRole('button', { name: 'Back' })).toBeNull()
    expect(sessionStorage.getItem(MANY_DRAFT_KEY)).toBeNull()
    fireEvent.click(screen.getByRole('button', { name: 'Done' }))
    expect(onDone).toHaveBeenCalled()
  })

  it('goes on when one create fails, and tries only that one again', async () => {
    let fail = true
    const createPipeline = vi.spyOn(api, 'createPipeline').mockImplementation(async (body) => {
      if (body.stream === 'orders' && fail) throw new Error('A pipeline with this name already exists')
      return made(body.name)
    })
    await toReview()
    await waitFor(() => expect(create(3)).toBeEnabled())
    fireEvent.click(create(3))
    await waitFor(() =>
      expect(results().map((r) => r[1])).toEqual([
        'Created',
        'Failed: A pipeline with this name already exists',
        'Created',
      ]),
    )
    expect(createPipeline).toHaveBeenCalledTimes(3)
    fail = false
    fireEvent.click(screen.getByRole('button', { name: 'Retry failed' }))
    await waitFor(() => expect(results().map((r) => r[1])).toEqual(['Created', 'Created', 'Created']))
    expect(createPipeline).toHaveBeenCalledTimes(4)
    expect(createPipeline.mock.calls[3][0].stream).toBe('orders')
    expect(screen.queryByRole('button', { name: 'Retry failed' })).toBeNull()
  })

  it('makes one pass for two fast presses of Create, and of Retry failed', async () => {
    const release: (() => void)[] = []
    let fail = true
    const createPipeline = vi.spyOn(api, 'createPipeline').mockImplementation(async (body) => {
      await new Promise<void>((r) => release.push(r))
      if (fail) throw new Error('down')
      return made(body.name)
    })
    const drain = async () => {
      for (let i = 0; i < 12; i++)
        await act(async () => {
          release.splice(0).forEach((r) => r())
          await Promise.resolve()
        })
    }
    await toReview()
    await waitFor(() => expect(create(3)).toBeEnabled())
    const form = document.querySelector('form') as HTMLFormElement
    fireEvent.submit(form)
    fireEvent.submit(form)
    await drain()
    await waitFor(() => expect(screen.getByRole('button', { name: 'Retry failed' })).toBeInTheDocument())
    expect(createPipeline).toHaveBeenCalledTimes(3)
    fail = false
    const retry = screen.getByRole('button', { name: 'Retry failed' })
    fireEvent.click(retry)
    fireEvent.click(retry)
    await drain()
    await waitFor(() => expect(results().map((r) => r[1])).toEqual(['Created', 'Created', 'Created']))
    expect(createPipeline).toHaveBeenCalledTimes(6)
  })

  it('says why nothing can be created when every table is left out', async () => {
    schemas = { customers: { primary_key: [] }, orders: { primary_key: [] }, regions: new Error('gone') }
    await toReview()
    await waitFor(() => expect(summary()).toBe('3 tables: 0 ready, 3 left out'))
    expect(why()).toBe('No table can take this setup.')
    expect(screen.getByRole('button', { name: 'Create 0 pipelines' })).toBeDisabled()
    expect(results()[2][1]).toContain("Left out: Couldn't read its columns: gone")
  })

  it("reads a table's columns again from its row", async () => {
    schemas.regions = new Error('gone')
    await toReview()
    await waitFor(() => expect(results()[2][1]).toContain("Couldn't read its columns: gone"))
    vi.mocked(api.streamSchema).mockClear()
    schemas.regions = {}
    fireEvent.click(screen.getByRole('button', { name: /^Try again/ }))
    await waitFor(() => expect(results()[2][1]).toBe('Ready'))
    expect(vi.mocked(api.streamSchema).mock.calls.map((c) => c[1])).toEqual(['regions'])
  })

  it('asks pre-flight again when the setup changes, and shows no answer for the old one', async () => {
    const late: (() => void)[] = []
    vi.mocked(api.validatePipeline).mockImplementation(async (body) => {
      if (body.read_strategy === 'FULL_LOAD') {
        await new Promise<void>((r) => late.push(r))
        return { valid: false, errors: ['an old refusal'] }
      }
      return { valid: true, errors: [] }
    })
    await toReview()
    await waitFor(() => expect(late.length).toBe(3))
    fireEvent.click(screen.getByRole('button', { name: 'Back' }))
    fireEvent.click(screen.getByRole('button', { name: 'Back' }))
    await waitFor(() => expect(stepHeading()).toBe('Behavior'))
    pick('read', 'CDC')
    await waitFor(() => expect(next()).toBeEnabled())
    fireEvent.click(next())
    await waitFor(() => expect(stepHeading()).toBe('Schedule'))
    fireEvent.click(next())
    await waitFor(() => expect(summary()).toBe('3 tables: 3 ready, 0 left out'))
    await act(async () => {
      late.splice(0).forEach((r) => r())
      await Promise.resolve()
    })
    expect(summary()).toBe('3 tables: 3 ready, 0 left out')
    expect(screen.queryByText(/an old refusal/)).toBeNull()
    expect(vi.mocked(api.validatePipeline).mock.calls.some((c) => c[0].read_strategy === 'CDC')).toBe(true)
  })

  it('waits for data loss to be accepted, and sends it with the table it belongs to', async () => {
    const loss = { column: 'updated_at', kind: 'FRACTION_CUT' as const, from: 'a', to: 'b', key: false }
    vi.mocked(api.validatePipeline).mockImplementation(async (body) =>
      body.stream === 'orders' ? { valid: true, errors: [], data_loss: [loss] } : { valid: true, errors: [] },
    )
    const createPipeline = vi.spyOn(api, 'createPipeline').mockImplementation(async (body) => made(body.name))
    await toReview()
    await waitFor(() => expect(why()).toBe('Accept the data loss to create the pipelines.'))
    expect(create(3)).toBeDisabled()
    expect(screen.getByText('1 column in 1 table will lose data at the destination')).toBeInTheDocument()
    fireEvent.click(screen.getByRole('switch', { name: 'Accept the data loss' }))
    await waitFor(() => expect(create(3)).toBeEnabled())
    fireEvent.click(create(3))
    await waitFor(() => expect(createPipeline).toHaveBeenCalledTimes(3))
    expect(createPipeline.mock.calls[1][0].acknowledged_data_loss).toEqual([loss])
    expect(createPipeline.mock.calls[0][0].acknowledged_data_loss).toBeUndefined()
  })

  it('leaves out a table whose pipeline name exists already', async () => {
    vi.mocked(api.listPipelines).mockResolvedValue([made('orders → pg-dst')])
    await toReview()
    await waitFor(() => expect(summary()).toBe('3 tables: 2 ready, 1 left out'))
    expect(results()[1][1]).toBe(
      'Left out: A pipeline named orders → pg-dst already exists: create this one on its own to name it',
    )
  })

  it('lists no pipelines for someone who may not view them', async () => {
    signInAs(['pipelines:create', 'connections:use'])
    await toReview()
    await waitFor(() => expect(summary()).toBe('3 tables: 3 ready, 0 left out'))
    expect(api.listPipelines).not.toHaveBeenCalled()
  })
})

describe('ManyWizard, from the review of the branch', () => {
  const made = (name: string) => ({ id: `id-${name}`, name }) as Pipeline
  const summary = () => document.querySelector('.many-summary')?.textContent ?? ''

  async function toReview(tables = TABLES) {
    const view = renderWizard()
    await fillRoute(tables)
    await waitFor(() => expect(next()).toBeEnabled())
    fireEvent.click(next())
    await waitFor(() => expect(stepHeading()).toBe('Behavior'))
    await waitFor(() => expect(next()).toBeEnabled())
    fireEvent.click(next())
    await waitFor(() => expect(stepHeading()).toBe('Schedule'))
    fireEvent.click(next())
    await waitFor(() => expect(stepHeading()).toBe('Review & create'))
    return view
  }
  // Lets everything held by `release` go, round after round, until nothing more is asked.
  async function drain(release: (() => void)[]) {
    for (let i = 0; i < 30; i++)
      await act(async () => {
        release.splice(0).forEach((r) => r())
        await Promise.resolve()
      })
  }

  it("shows a row's whole result, and keeps Try again outside anything that clips", async () => {
    schemas.regions = new Error('gone')
    await toReview()
    await waitFor(() => expect(summary()).toBe('3 tables: 2 ready, 1 left out'))
    const cells = [...document.querySelectorAll<HTMLElement>('td[data-label="Result"]')]
    expect(cells).toHaveLength(3)
    for (const cell of cells) {
      expect(cell).toHaveClass('reason')
      expect(cell).not.toHaveClass('grow')
    }
    expect(cells[2]).toContainElement(screen.getByRole('button', { name: /^Try again/ }))
  })

  it('never has more than four pre-flights out, and sends none for a setup left behind', async () => {
    const many = Array.from({ length: 9 }, (_, i) => `t${i}`)
    vi.mocked(api.listStreams).mockResolvedValue({ streams: many, pipelines: {} })
    let inFlight = 0
    let most = 0
    const release: (() => void)[] = []
    vi.mocked(api.validatePipeline).mockImplementation(async () => {
      inFlight++
      most = Math.max(most, inFlight)
      await new Promise<void>((r) => release.push(r))
      inFlight--
      return { valid: true, errors: [] }
    })
    await toReview(many)
    await waitFor(() => expect(release.length).toBe(4))
    fireEvent.click(screen.getByRole('button', { name: 'Back' }))
    fireEvent.click(screen.getByRole('button', { name: 'Back' }))
    await waitFor(() => expect(stepHeading()).toBe('Behavior'))
    pick('read', 'CDC')
    await waitFor(() => expect(next()).toBeEnabled())
    fireEvent.click(next())
    await waitFor(() => expect(stepHeading()).toBe('Schedule'))
    fireEvent.click(next())
    await waitFor(() => expect(stepHeading()).toBe('Review & create'))
    await drain(release)
    await waitFor(() => expect(summary()).toBe('9 tables: 9 ready, 0 left out'))
    const asked = vi.mocked(api.validatePipeline).mock.calls.map((c) => c[0].read_strategy)
    expect(most).toBe(4)
    expect(asked.filter((s) => s === 'FULL_LOAD')).toHaveLength(4)
    expect(asked.filter((s) => s === 'CDC')).toHaveLength(9)
  })

  it('stops creating when the wizard is left', async () => {
    const release: (() => void)[] = []
    const createPipeline = vi.spyOn(api, 'createPipeline').mockImplementation(async (body) => {
      await new Promise<void>((r) => release.push(r))
      return made(body.name)
    })
    const view = await toReview()
    await waitFor(() => expect(screen.getByRole('button', { name: 'Create 3 pipelines' })).toBeEnabled())
    fireEvent.click(screen.getByRole('button', { name: 'Create 3 pipelines' }))
    await waitFor(() => expect(createPipeline).toHaveBeenCalledTimes(1))
    view.unmount()
    await drain(release)
    expect(createPipeline).toHaveBeenCalledTimes(1)
  })

  it('asks for the data loss to be accepted again when the setup changes', async () => {
    const loss = { column: 'updated_at', kind: 'FRACTION_CUT' as const, from: 'a', to: 'b', key: false }
    vi.mocked(api.validatePipeline).mockImplementation(async (body) =>
      body.stream === 'orders' ? { valid: true, errors: [], data_loss: [loss] } : { valid: true, errors: [] },
    )
    await toReview()
    const accept = () => screen.getByRole('switch', { name: 'Accept the data loss' })
    await waitFor(() => expect(accept()).not.toBeChecked())
    fireEvent.click(accept())
    await waitFor(() => expect(accept()).toBeChecked())
    fireEvent.click(screen.getByRole('button', { name: 'Back' }))
    fireEvent.click(screen.getByRole('button', { name: 'Back' }))
    await waitFor(() => expect(stepHeading()).toBe('Behavior'))
    pick('write', 'APPEND')
    fireEvent.click(next())
    await waitFor(() => expect(stepHeading()).toBe('Schedule'))
    fireEvent.click(next())
    await waitFor(() => expect(why()).toBe('Accept the data loss to create the pipelines.'))
    expect(accept()).not.toBeChecked()
  })

  it('stays on the review once a pass has started, wherever the address goes', async () => {
    vi.spyOn(api, 'createPipeline').mockImplementation(async (body) => made(body.name))
    await toReview()
    await waitFor(() => expect(screen.getByRole('button', { name: 'Create 3 pipelines' })).toBeEnabled())
    fireEvent.click(screen.getByRole('button', { name: 'Create 3 pipelines' }))
    await waitFor(() => expect(screen.getByRole('button', { name: 'Done' })).toBeInTheDocument())
    act(() => go('/pipelines/new?tables=many&step=1'))
    await waitFor(() => expect(location).toBe('/pipelines/new?tables=many&step=4'))
    expect(stepHeading()).toBe('Review & create')
    expect(screen.queryByRole('button', { name: 'Next' })).toBeNull()
  })

  it('unticks a restored table the source no longer lists, or that has a pipeline now', async () => {
    vi.mocked(api.listStreams).mockResolvedValue({
      streams: TABLES,
      pipelines: { orders: { id: 'p1', name: 'orders, by hand' } },
    })
    seedDraft({
      sourceConnId: 's1',
      namespace: '',
      tables: ['customers', 'gone', 'orders'],
      destConnId: 'd1',
    })
    renderWizard()
    await waitFor(() => expect(screen.getByRole('checkbox', { name: 'customers' })).toBeChecked())
    await waitFor(() =>
      expect(JSON.parse(sessionStorage.getItem(MANY_DRAFT_KEY) ?? '{}').tables).toEqual(['customers']),
    )
    expect(screen.getByRole('status')).toHaveTextContent('1 selected')
  })
})

describe('ManyWizard, the findings left at the review', () => {
  const made = (name: string) => ({ id: `id-${name}`, name }) as Pipeline
  const summary = () => document.querySelector('.many-summary')?.textContent ?? ''
  const result = (i: number) => document.querySelectorAll('td[data-label="Result"]')[i]?.textContent
  async function toReview() {
    renderWizard()
    await fillRoute()
    await waitFor(() => expect(next()).toBeEnabled())
    fireEvent.click(next())
    await waitFor(() => expect(stepHeading()).toBe('Behavior'))
    await waitFor(() => expect(next()).toBeEnabled())
    fireEvent.click(next())
    await waitFor(() => expect(stepHeading()).toBe('Schedule'))
    fireEvent.click(next())
    await waitFor(() => expect(stepHeading()).toBe('Review & create'))
  }
  const combobox = (label: string) =>
    [...document.querySelectorAll('label')]
      .find((l) => l.textContent?.startsWith(label))
      ?.querySelector('button[role=combobox]') as HTMLElement

  it('marks the route as required, connection by connection', async () => {
    renderWizard()
    await fillRoute(['orders'])
    for (const label of ['Source connection', 'Destination connection']) {
      expect(combobox(label)).toHaveAttribute('aria-required', 'true')
      expect(combobox(label).closest('label')).toHaveTextContent(`${label} *`)
    }
  })

  it('names the table Try again reads, and offers it no more once a pass has started', async () => {
    schemas.regions = new Error('gone')
    vi.spyOn(api, 'createPipeline').mockImplementation(async (body) => made(body.name))
    await toReview()
    await waitFor(() => expect(summary()).toBe('3 tables: 2 ready, 1 left out'))
    expect(screen.getByRole('button', { name: 'Try again: regions' })).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: 'Create 2 pipelines' }))
    await waitFor(() => expect(screen.getByRole('button', { name: 'Done' })).toBeInTheDocument())
    expect(screen.queryByRole('button', { name: /^Try again/ })).toBeNull()
    expect(result(2)).toContain("Left out: Couldn't read its columns: gone")
  })

  it('asks pre-flight again each time the review opens, so a refusal that passed is lifted', async () => {
    let refuse = true
    vi.mocked(api.validatePipeline).mockImplementation(async (body) =>
      body.stream === 'orders' && refuse
        ? { valid: false, errors: ['the source was restarting'] }
        : { valid: true, errors: [] },
    )
    await toReview()
    await waitFor(() => expect(result(1)).toBe('Left out: the source was restarting'))
    refuse = false
    fireEvent.click(screen.getByRole('button', { name: 'Back' }))
    await waitFor(() => expect(stepHeading()).toBe('Schedule'))
    fireEvent.click(next())
    await waitFor(() => expect(summary()).toBe('3 tables: 3 ready, 0 left out'))
  })
})

describe('ManyWizard, from the review of the pull request', () => {
  const summary = () => document.querySelector('.many-summary')?.textContent ?? ''
  async function toSchedule(tables = TABLES) {
    renderWizard()
    await fillRoute(tables)
    await waitFor(() => expect(next()).toBeEnabled())
    fireEvent.click(next())
    await waitFor(() => expect(stepHeading()).toBe('Behavior'))
    await waitFor(() => expect(next()).toBeEnabled())
    fireEvent.click(next())
    await waitFor(() => expect(stepHeading()).toBe('Schedule'))
  }

  it('takes no pre-flight answer from an earlier visit to the review, though the request is the same', async () => {
    const answers: ((refuse: boolean) => void)[] = []
    vi.mocked(api.validatePipeline).mockImplementation(
      () =>
        new Promise((resolve) =>
          answers.push((refuse) =>
            resolve(
              refuse ? { valid: false, errors: ['an answer from before'] } : { valid: true, errors: [] },
            ),
          ),
        ),
    )
    await toSchedule()
    fireEvent.click(next())
    await waitFor(() => expect(answers.length).toBe(3))
    fireEvent.click(screen.getByRole('button', { name: 'Back' }))
    await waitFor(() => expect(stepHeading()).toBe('Schedule'))
    fireEvent.click(next())
    await waitFor(() => expect(stepHeading()).toBe('Review & create'))
    // The first visit's three answer now, as refusals: none of them is this visit's.
    await act(async () => {
      answers.splice(0, 3).forEach((answer) => answer(true))
      await Promise.resolve()
    })
    expect(screen.queryByText(/an answer from before/)).toBeNull()
    await waitFor(() => expect(answers.length).toBe(3))
    expect(summary()).toBe('3 tables: 0 ready, 0 left out, 3 checking')
    await act(async () => {
      answers.splice(0).forEach((answer) => answer(false))
      await Promise.resolve()
    })
    await waitFor(() => expect(summary()).toBe('3 tables: 3 ready, 0 left out'))
  })

  it("never has more than four tables' columns being read, however often Route is left", async () => {
    const many = Array.from({ length: 9 }, (_, i) => `t${i}`)
    vi.mocked(api.listStreams).mockResolvedValue({ streams: many, pipelines: {} })
    let inFlight = 0
    let most = 0
    const release: (() => void)[] = []
    vi.mocked(api.streamSchema).mockImplementation(async (_id, stream) => {
      inFlight++
      most = Math.max(most, inFlight)
      await new Promise<void>((r) => release.push(r))
      inFlight--
      return schemaOf(stream)
    })
    renderWizard()
    await fillRoute(many.slice(0, 5))
    await waitFor(() => expect(next()).toBeEnabled())
    fireEvent.click(next())
    await waitFor(() => expect(release.length).toBe(4))
    fireEvent.click(screen.getByRole('button', { name: 'Back' }))
    await waitFor(() => expect(stepHeading()).toBe('Route'))
    for (const t of many.slice(5)) tick(t)
    fireEvent.click(next())
    await waitFor(() => expect(stepHeading()).toBe('Behavior'))
    for (let i = 0; i < 30; i++)
      await act(async () => {
        release.splice(0).forEach((r) => r())
        await Promise.resolve()
      })
    expect(most).toBe(4)
    expect(
      vi
        .mocked(api.streamSchema)
        .mock.calls.map((c) => c[1])
        .sort(),
    ).toEqual([...many].sort())
  })

  it('asks for no targets of someone who may not view pipelines', async () => {
    signInAs(['pipelines:create', 'connections:use'])
    vi.mocked(api.catalogConnectors).mockResolvedValue(
      connectors.map((c) =>
        c.role === 'destination' ? { ...c, target_schema: { properties: { table: { type: 'string' } } } } : c,
      ),
    )
    const listTargets = vi.spyOn(api, 'listTargets').mockRejectedValue(new Error('Forbidden'))
    renderWizard()
    await fillRoute(['orders'])
    await waitFor(() => expect(next()).toBeEnabled())
    expect(listTargets).not.toHaveBeenCalled()
    expect(screen.queryByRole('alert')).toBeNull()
  })
})

describe('ManyWizard, from the second review of the pull request', () => {
  const summary = () => document.querySelector('.many-summary')?.textContent ?? ''

  it('readies nothing on a reload at the review until the source has listed its tables', async () => {
    let list: () => void = () => {}
    vi.mocked(api.listStreams).mockImplementation(
      () =>
        new Promise((resolve) => {
          list = () =>
            resolve({ streams: TABLES, pipelines: { orders: { id: 'p1', name: 'orders, by hand' } } })
        }),
    )
    seedDraft({ sourceConnId: 's1', namespace: '', tables: ['customers', 'orders'], destConnId: 'd1' })
    renderWizard('/pipelines/new?tables=many&step=4')
    await waitFor(() => expect(stepHeading()).toBe('Review & create'))
    await waitFor(() => expect(why()).toBe("Reading the source's tables…"))
    expect(screen.getByRole('button', { name: /^Create/ })).toBeDisabled()
    expect(api.validatePipeline).not.toHaveBeenCalled()
    await act(async () => {
      list()
      await Promise.resolve()
    })
    // The table that gained a pipeline since is unticked before anything is checked or offered.
    await waitFor(() => expect(summary()).toBe('1 table: 1 ready, 0 left out'))
    expect(vi.mocked(api.validatePipeline).mock.calls.map((c) => c[0].stream)).toEqual(['customers'])
  })

  it("says so on the review when the source's tables could not be listed", async () => {
    vi.mocked(api.listStreams).mockRejectedValue(new Error('connection refused'))
    seedDraft({ sourceConnId: 's1', namespace: '', tables: ['customers'], destConnId: 'd1' })
    renderWizard('/pipelines/new?tables=many&step=4')
    await waitFor(() => expect(why()).toBe("The source's tables could not be listed: go back to Route."))
    expect(screen.getByRole('button', { name: /^Create/ })).toBeDisabled()
  })

  it('asks pre-flight afresh when the review is reached through the history, not only by Next', async () => {
    renderWizard()
    await fillRoute()
    await waitFor(() => expect(next()).toBeEnabled())
    fireEvent.click(next())
    await waitFor(() => expect(stepHeading()).toBe('Behavior'))
    await waitFor(() => expect(next()).toBeEnabled())
    fireEvent.click(next())
    await waitFor(() => expect(stepHeading()).toBe('Schedule'))
    fireEvent.click(next())
    await waitFor(() => expect(summary()).toBe('3 tables: 3 ready, 0 left out'))
    expect(api.validatePipeline).toHaveBeenCalledTimes(3)
    act(() => go('/pipelines/new?tables=many&step=3'))
    await waitFor(() => expect(stepHeading()).toBe('Schedule'))
    act(() => go('/pipelines/new?tables=many&step=4'))
    await waitFor(() => expect(stepHeading()).toBe('Review & create'))
    await waitFor(() => expect(api.validatePipeline).toHaveBeenCalledTimes(6))
    await waitFor(() => expect(summary()).toBe('3 tables: 3 ready, 0 left out'))
  })

  it('comes back to itself from adding a connection', async () => {
    vi.mocked(api.listConnections).mockResolvedValue([])
    renderWizard()
    expect(await screen.findByRole('link', { name: 'Add a connection' })).toHaveAttribute(
      'href',
      '/connections/new?from=wizard&tables=many',
    )
  })
})

describe('ManyWizard, from the third review of the pull request', () => {
  it('finds a pipeline that was made though its answer was lost, before trying it again', async () => {
    const createPipeline = vi.spyOn(api, 'createPipeline').mockImplementation(async (body) => {
      // Made on the server, and the answer never arrives.
      if (body.stream === 'orders') throw new Error('Failed to fetch')
      return { id: `id-${body.name}`, name: body.name } as Pipeline
    })
    renderWizard()
    await fillRoute()
    await waitFor(() => expect(next()).toBeEnabled())
    fireEvent.click(next())
    await waitFor(() => expect(stepHeading()).toBe('Behavior'))
    await waitFor(() => expect(next()).toBeEnabled())
    fireEvent.click(next())
    await waitFor(() => expect(stepHeading()).toBe('Schedule'))
    fireEvent.click(next())
    await waitFor(() => expect(screen.getByRole('button', { name: 'Create 3 pipelines' })).toBeEnabled())
    fireEvent.click(screen.getByRole('button', { name: 'Create 3 pipelines' }))
    await waitFor(() => expect(screen.getByRole('button', { name: 'Retry failed' })).toBeInTheDocument())
    expect(createPipeline).toHaveBeenCalledTimes(3)
    vi.mocked(api.listPipelines).mockResolvedValue([
      {
        id: 'p-orders',
        name: 'orders → pg-dst',
        source_connection_id: 's1',
        destination_connection_id: 'd1',
        stream: 'orders',
        read_strategy: 'FULL_LOAD',
        write_mode: 'MERGE',
        delete_strategy: 'IGNORE',
        primary_key_columns: ['id'],
        read_config: null,
        target_config: null,
        type_change: 'STOP',
        lineage_columns: [],
        schedule_type: 'FIXED_INTERVAL',
        schedule_config: { interval_seconds: 900 },
        max_retries: 3,
        retry_delay_seconds: 60,
      } as unknown as Pipeline,
      // Another pipeline of that name's table through other connections is not this one.
      {
        id: 'p-x',
        name: 'x',
        source_connection_id: 's9',
        destination_connection_id: 'd1',
        stream: 'orders',
      } as Pipeline,
    ])
    fireEvent.click(screen.getByRole('button', { name: 'Retry failed' }))
    await waitFor(() =>
      expect(screen.getByRole('link', { name: 'orders → pg-dst' })).toHaveAttribute(
        'href',
        '/pipelines/p-orders',
      ),
    )
    expect(createPipeline).toHaveBeenCalledTimes(3)
    expect(screen.queryByRole('button', { name: 'Retry failed' })).toBeNull()
  })
})

describe('ManyWizard, a create that failed and what Retry failed takes for it', () => {
  const twin = (over: Partial<Pipeline> = {}) =>
    ({
      id: 'p-orders',
      name: 'orders → pg-dst',
      source_connection_id: 's1',
      destination_connection_id: 'd1',
      stream: 'orders',
      read_strategy: 'FULL_LOAD',
      write_mode: 'MERGE',
      delete_strategy: 'IGNORE',
      primary_key_columns: ['id'],
      read_config: null,
      target_config: null,
      type_change: 'STOP',
      lineage_columns: [],
      schedule_type: 'FIXED_INTERVAL',
      schedule_config: { interval_seconds: 900 },
      max_retries: 3,
      retry_delay_seconds: 60,
      ...over,
    }) as Pipeline

  // A pass in which the create for `orders` fails with `error`, up to the Retry failed button.
  async function failedPass(error: Error) {
    const createPipeline = vi.spyOn(api, 'createPipeline').mockImplementation(async (body) => {
      if (body.stream === 'orders') throw error
      return { id: `id-${body.name}`, name: body.name } as Pipeline
    })
    renderWizard()
    await fillRoute()
    await waitFor(() => expect(next()).toBeEnabled())
    fireEvent.click(next())
    await waitFor(() => expect(stepHeading()).toBe('Behavior'))
    await waitFor(() => expect(next()).toBeEnabled())
    fireEvent.click(next())
    await waitFor(() => expect(stepHeading()).toBe('Schedule'))
    fireEvent.click(next())
    await waitFor(() => expect(screen.getByRole('button', { name: 'Create 3 pipelines' })).toBeEnabled())
    fireEvent.click(screen.getByRole('button', { name: 'Create 3 pipelines' }))
    await waitFor(() => expect(screen.getByRole('button', { name: 'Retry failed' })).toBeInTheDocument())
    expect(createPipeline).toHaveBeenCalledTimes(3)
    return createPipeline
  }

  it('sends a create the API refused again, whatever pipelines exist', async () => {
    const createPipeline = await failedPass(new ApiError(409, 'Another pipeline already writes dst.orders'))
    vi.mocked(api.listPipelines).mockClear()
    vi.mocked(api.listPipelines).mockResolvedValue([twin()])
    fireEvent.click(screen.getByRole('button', { name: 'Retry failed' }))
    await waitFor(() => expect(createPipeline).toHaveBeenCalledTimes(4))
    expect(api.listPipelines).not.toHaveBeenCalled()
    expect(screen.queryByRole('link', { name: 'orders → pg-dst' })).toBeNull()
  })

  it('takes no pipeline whose settings are not the ones it sent', async () => {
    const createPipeline = await failedPass(new Error('Failed to fetch'))
    vi.mocked(api.listPipelines).mockResolvedValue([twin({ write_mode: 'APPEND' })])
    fireEvent.click(screen.getByRole('button', { name: 'Retry failed' }))
    await waitFor(() => expect(createPipeline).toHaveBeenCalledTimes(4))
    expect(screen.queryByRole('link', { name: 'orders → pg-dst' })).toBeNull()
  })

  it('takes no pipeline that runs on another schedule than the one it sent', async () => {
    const createPipeline = await failedPass(new Error('Failed to fetch'))
    vi.mocked(api.listPipelines).mockResolvedValue([twin({ schedule_config: { interval_seconds: 3600 } })])
    fireEvent.click(screen.getByRole('button', { name: 'Retry failed' }))
    await waitFor(() => expect(createPipeline).toHaveBeenCalledTimes(4))
    expect(screen.queryByRole('link', { name: 'orders → pg-dst' })).toBeNull()
  })

  it('takes a server error for an answer that may have been lost', async () => {
    const createPipeline = await failedPass(new ApiError(502, 'Bad gateway'))
    vi.mocked(api.listPipelines).mockResolvedValue([twin()])
    fireEvent.click(screen.getByRole('button', { name: 'Retry failed' }))
    await waitFor(() =>
      expect(screen.getByRole('link', { name: 'orders → pg-dst' })).toHaveAttribute(
        'href',
        '/pipelines/p-orders',
      ),
    )
    expect(createPipeline).toHaveBeenCalledTimes(3)
  })
})

describe('ManyWizard, the two areas the seventh review left to a person', () => {
  it("takes no table's columns read before the source was changed, though it is changed back", async () => {
    // Each read answers when the test says, with the columns the test gives it.
    const reads: ((columns: Record<string, string>) => void)[] = []
    vi.mocked(api.streamSchema).mockImplementation(
      (_id, stream) =>
        new Promise((resolve) => reads.push((columns) => resolve(schemaOf(stream, { columns })))),
    )
    renderWizard()
    await fillRoute(['orders'])
    await waitFor(() => expect(next()).toBeEnabled())
    fireEvent.click(next())
    await waitFor(() => expect(reads.length).toBe(1))
    fireEvent.click(screen.getByRole('button', { name: 'Back' }))
    await waitFor(() => expect(stepHeading()).toBe('Route'))
    // Away to another source and back: the same source, schema and table as the read still out.
    await choose('Source connection', 'multi')
    await choose('Source connection', 'pg-src')
    await waitFor(() => expect(screen.getByRole('checkbox', { name: 'orders' })).not.toBeChecked())
    tick('orders')
    await waitFor(() => expect(next()).toBeEnabled())
    fireEvent.click(next())
    await waitFor(() => expect(stepHeading()).toBe('Behavior'))
    pick('read', 'INCREMENTAL')
    await waitFor(() => expect(reads.length).toBe(2))
    const cursor = () =>
      [...document.querySelectorAll('label')]
        .find((l) => l.textContent?.startsWith('Cursor column'))
        ?.querySelector('button[role=combobox]') as HTMLElement
    await act(async () => {
      reads[0]({ id: 'integer', stale: 'text' })
      await Promise.resolve()
    })
    expect(cursor()).toHaveTextContent('Reading 0 of 1 tables…')
    await act(async () => {
      reads[1]({ id: 'integer', updated_at: 'timestamp' })
      await Promise.resolve()
    })
    await waitFor(() => expect(cursor()).toBeEnabled())
    fireEvent.click(cursor())
    expect([...document.querySelectorAll('[role=option]')].map((o) => o.textContent)).toEqual([
      'id: 1 of 1 table',
      'updated_at: 1 of 1 table',
    ])
  })

  it('lets the setup be put right when a pass made nothing, and keeps what was chosen', async () => {
    const createPipeline = vi
      .spyOn(api, 'createPipeline')
      .mockRejectedValue(new ApiError(400, 'schedule_config.interval_seconds must be at least 60'))
    renderWizard()
    await fillRoute()
    await waitFor(() => expect(next()).toBeEnabled())
    fireEvent.click(next())
    await waitFor(() => expect(stepHeading()).toBe('Behavior'))
    await waitFor(() => expect(next()).toBeEnabled())
    fireEvent.click(next())
    await waitFor(() => expect(stepHeading()).toBe('Schedule'))
    fireEvent.click(next())
    await waitFor(() => expect(screen.getByRole('button', { name: 'Create 3 pipelines' })).toBeEnabled())
    fireEvent.click(screen.getByRole('button', { name: 'Create 3 pipelines' }))
    await waitFor(() => expect(screen.getByRole('button', { name: 'Retry failed' })).toBeInTheDocument())
    expect(createPipeline).toHaveBeenCalledTimes(3)
    // Nothing was made, so nothing is lost by going back: the draft is still the user's.
    expect(JSON.parse(sessionStorage.getItem(MANY_DRAFT_KEY) ?? '{}').tables).toHaveLength(3)
    fireEvent.click(screen.getByRole('button', { name: 'Back' }))
    await waitFor(() => expect(stepHeading()).toBe('Schedule'))
    fireEvent.click(next())
    await waitFor(() => expect(screen.getByRole('button', { name: 'Create 3 pipelines' })).toBeEnabled())
    expect(document.querySelector('.many-summary')?.textContent).toBe('3 tables: 3 ready, 0 left out')
  })

  it('offers no way back once a pass has made a pipeline', async () => {
    vi.spyOn(api, 'createPipeline').mockImplementation(async (body) => {
      if (body.stream === 'orders') throw new ApiError(400, 'refused')
      return { id: `id-${body.name}`, name: body.name } as Pipeline
    })
    renderWizard()
    await fillRoute()
    await waitFor(() => expect(next()).toBeEnabled())
    fireEvent.click(next())
    await waitFor(() => expect(stepHeading()).toBe('Behavior'))
    await waitFor(() => expect(next()).toBeEnabled())
    fireEvent.click(next())
    await waitFor(() => expect(stepHeading()).toBe('Schedule'))
    fireEvent.click(next())
    await waitFor(() => expect(screen.getByRole('button', { name: 'Create 3 pipelines' })).toBeEnabled())
    fireEvent.click(screen.getByRole('button', { name: 'Create 3 pipelines' }))
    await waitFor(() => expect(screen.getByRole('button', { name: 'Retry failed' })).toBeInTheDocument())
    expect(screen.queryByRole('button', { name: 'Back' })).toBeNull()
    expect(sessionStorage.getItem(MANY_DRAFT_KEY)).toBeNull()
  })
})

describe('ManyWizard, no way back while a create may have been made', () => {
  async function passWhere(fail: () => Error) {
    const createPipeline = vi.spyOn(api, 'createPipeline').mockImplementation(async () => {
      throw fail()
    })
    renderWizard()
    await fillRoute()
    await waitFor(() => expect(next()).toBeEnabled())
    fireEvent.click(next())
    await waitFor(() => expect(stepHeading()).toBe('Behavior'))
    await waitFor(() => expect(next()).toBeEnabled())
    fireEvent.click(next())
    await waitFor(() => expect(stepHeading()).toBe('Schedule'))
    fireEvent.click(next())
    await waitFor(() => expect(screen.getByRole('button', { name: 'Create 3 pipelines' })).toBeEnabled())
    fireEvent.click(screen.getByRole('button', { name: 'Create 3 pipelines' }))
    await waitFor(() => expect(screen.getByRole('button', { name: 'Retry failed' })).toBeInTheDocument())
    return createPipeline
  }

  it('offers no Back when every answer was lost: the pipelines may all exist', async () => {
    await passWhere(() => new Error('Failed to fetch'))
    expect(screen.queryByRole('button', { name: 'Back' })).toBeNull()
    // And what was chosen is kept, for the rows to be settled against.
    expect(JSON.parse(sessionStorage.getItem(MANY_DRAFT_KEY) ?? '{}').tables).toHaveLength(3)
  })

  it('offers Back once Retry failed has the API refuse each of them', async () => {
    let lost = true
    const createPipeline = await passWhere(() =>
      lost ? new Error('Failed to fetch') : new ApiError(400, 'schedule_config is not valid'),
    )
    expect(screen.queryByRole('button', { name: 'Back' })).toBeNull()
    lost = false
    fireEvent.click(screen.getByRole('button', { name: 'Retry failed' }))
    await waitFor(() => expect(createPipeline).toHaveBeenCalledTimes(6))
    await waitFor(() => expect(screen.getByRole('button', { name: 'Back' })).toBeInTheDocument())
  })
})

describe('ManyWizard, a lost answer and then a conflict', () => {
  it('still offers no Back when the retry is refused as a conflict: that is what a pipeline already made looks like', async () => {
    // Nobody here may list pipelines, so there is nothing to find the first create in.
    signInAs(['pipelines:create', 'connections:use'])
    let lost = true
    const createPipeline = vi.spyOn(api, 'createPipeline').mockImplementation(async () => {
      throw lost
        ? new Error('Failed to fetch')
        : new ApiError(409, 'A pipeline with this name already exists')
    })
    renderWizard()
    await fillRoute()
    await waitFor(() => expect(next()).toBeEnabled())
    fireEvent.click(next())
    await waitFor(() => expect(stepHeading()).toBe('Behavior'))
    await waitFor(() => expect(next()).toBeEnabled())
    fireEvent.click(next())
    await waitFor(() => expect(stepHeading()).toBe('Schedule'))
    fireEvent.click(next())
    await waitFor(() => expect(screen.getByRole('button', { name: 'Create 3 pipelines' })).toBeEnabled())
    fireEvent.click(screen.getByRole('button', { name: 'Create 3 pipelines' }))
    await waitFor(() => expect(screen.getByRole('button', { name: 'Retry failed' })).toBeInTheDocument())
    lost = false
    fireEvent.click(screen.getByRole('button', { name: 'Retry failed' }))
    await waitFor(() => expect(createPipeline).toHaveBeenCalledTimes(6))
    await waitFor(() => expect(screen.getByRole('button', { name: 'Retry failed' })).toBeInTheDocument())
    expect(screen.queryByRole('button', { name: 'Back' })).toBeNull()
  })
})

describe('ManyWizard, what the eleventh review left to a person', () => {
  const made = (name: string) => ({ id: `id-${name}`, name }) as Pipeline

  it('leaves alone a draft begun after it was left, when its last create answers', async () => {
    const release: (() => void)[] = []
    const createPipeline = vi.spyOn(api, 'createPipeline').mockImplementation(async (body) => {
      await new Promise<void>((r) => release.push(r))
      return made(body.name)
    })
    const view = renderWizard()
    await fillRoute()
    await waitFor(() => expect(next()).toBeEnabled())
    fireEvent.click(next())
    await waitFor(() => expect(stepHeading()).toBe('Behavior'))
    await waitFor(() => expect(next()).toBeEnabled())
    fireEvent.click(next())
    await waitFor(() => expect(stepHeading()).toBe('Schedule'))
    fireEvent.click(next())
    await waitFor(() => expect(screen.getByRole('button', { name: 'Create 3 pipelines' })).toBeEnabled())
    fireEvent.click(screen.getByRole('button', { name: 'Create 3 pipelines' }))
    await waitFor(() => expect(createPipeline).toHaveBeenCalledTimes(1))
    view.unmount()
    // The wizard opened again since, and something chosen in it.
    sessionStorage.setItem(MANY_DRAFT_KEY, '{"sourceConnId":"s4"}')
    for (let i = 0; i < 10; i++)
      await act(async () => {
        release.splice(0).forEach((r) => r())
        await Promise.resolve()
      })
    expect(sessionStorage.getItem(MANY_DRAFT_KEY)).toBe('{"sourceConnId":"s4"}')
  })

  it('lets go of its draft with the first pipeline made, not at the end of the pass', async () => {
    const release: (() => void)[] = []
    const createPipeline = vi.spyOn(api, 'createPipeline').mockImplementation(async (body) => {
      await new Promise<void>((r) => release.push(r))
      return made(body.name)
    })
    renderWizard()
    await fillRoute()
    await waitFor(() => expect(next()).toBeEnabled())
    fireEvent.click(next())
    await waitFor(() => expect(stepHeading()).toBe('Behavior'))
    await waitFor(() => expect(next()).toBeEnabled())
    fireEvent.click(next())
    await waitFor(() => expect(stepHeading()).toBe('Schedule'))
    fireEvent.click(next())
    await waitFor(() => expect(screen.getByRole('button', { name: 'Create 3 pipelines' })).toBeEnabled())
    fireEvent.click(screen.getByRole('button', { name: 'Create 3 pipelines' }))
    await waitFor(() => expect(createPipeline).toHaveBeenCalledTimes(1))
    expect(sessionStorage.getItem(MANY_DRAFT_KEY)).not.toBeNull()
    await act(async () => {
      release.splice(0).forEach((r) => r())
      await Promise.resolve()
    })
    await waitFor(() => expect(createPipeline).toHaveBeenCalledTimes(2))
    expect(sessionStorage.getItem(MANY_DRAFT_KEY)).toBeNull()
  })

  it("offers to read the columns again beside the cursor, when a table's could not be read", async () => {
    schemas = { customers: new Error('gone'), orders: new Error('gone'), regions: new Error('gone') }
    renderWizard()
    await fillRoute()
    await waitFor(() => expect(next()).toBeEnabled())
    fireEvent.click(next())
    await waitFor(() => expect(stepHeading()).toBe('Behavior'))
    pick('read', 'INCREMENTAL')
    expect(
      await screen.findByText(/The columns of 3 of 3 tables could not be read: gone/),
    ).toBeInTheDocument()
    expect(why()).toBe('Pick a cursor column for Incremental.')
    vi.mocked(api.streamSchema).mockClear()
    schemas = {}
    fireEvent.click(screen.getByRole('button', { name: 'Try again' }))
    await openSelect('Cursor column')
    await waitFor(() =>
      expect([...document.querySelectorAll('[role=option]')].map((o) => o.textContent)).toContain(
        'updated_at: 3 of 3 tables',
      ),
    )
    expect(
      vi
        .mocked(api.streamSchema)
        .mock.calls.map((c) => c[1])
        .sort(),
    ).toEqual(TABLES)
    expect(screen.queryByText(/could not be read/)).toBeNull()
  })

  it('says nothing about unread columns for a read that follows no cursor', async () => {
    schemas = { regions: new Error('gone') }
    renderWizard()
    await fillRoute()
    await waitFor(() => expect(next()).toBeEnabled())
    fireEvent.click(next())
    await waitFor(() => expect(stepHeading()).toBe('Behavior'))
    await waitFor(() => expect(next()).toBeEnabled())
    expect(screen.queryByText(/could not be read/)).toBeNull()
  })
})

describe('ManyWizard, what the twelfth review left to a person', () => {
  it('offers the create again when the destination is chosen while a schema is being created', async () => {
    vi.mocked(api.catalogConnectors).mockResolvedValue(
      connectors.map((c) =>
        c.role === 'destination'
          ? {
              ...c,
              namespace: { key: 'schema', label: 'Schema', default: 'public', creatable: true },
              target_schema: {
                properties: {
                  namespace: { type: 'string', title: 'Schema' },
                  table: { type: 'string', title: 'Table' },
                },
              },
            }
          : c,
      ),
    )
    vi.spyOn(api, 'listTargets').mockResolvedValue({ targets: [] })
    // Never answers: the destination is chosen again while it is out.
    const createNamespace = vi.spyOn(api, 'createNamespace').mockImplementation(() => new Promise(() => {}))
    renderWizard()
    await fillRoute()
    fireEvent.click(await screen.findByRole('button', { name: 'Create it' }))
    await waitFor(() => expect(createNamespace).toHaveBeenCalled())
    await choose('Destination connection', 'pg-dst')
    await waitFor(() => expect(screen.getByRole('button', { name: 'Create it' })).toBeEnabled())
  })
})
