import { act, cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { useEffect } from 'react'
import { MemoryRouter, Route, Routes, useLocation } from 'react-router-dom'
import Wizard from './Wizard'
import { DRAFT_KEY } from './draft'
import { api, type CatalogOptions, type Connection, type ConnectorCatalogEntry } from '../api/client'

afterEach(() => {
  vi.restoreAllMocks()
  sessionStorage.clear()
})

let location = ''
function LocationProbe() {
  const { pathname, search } = useLocation()
  useEffect(() => {
    location = pathname + search
  }, [pathname, search])
  return null
}

function renderWizard(at = '/pipelines/new', onCancel = () => {}) {
  return render(
    <MemoryRouter initialEntries={[at]}>
      <Routes>
        <Route path="/pipelines/new" element={<Wizard onDone={() => {}} onCancel={onCancel} />} />
      </Routes>
      <LocationProbe />
    </MemoryRouter>,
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
  schedule_types: [{ value: 'MANUAL', description: 'on demand' }],
  run_statuses: [{ value: 'SUCCEEDED', description: 'ok' }],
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
  { id: 's1', name: 'pg-src', role: 'source', connector: 'postgres', config: {} },
  { id: 's2', name: 'sql-src', role: 'source', connector: 'azuresql', config: {} },
  { id: 'd1', name: 'pg-dst', role: 'destination', connector: 'postgres', config: {} },
]

const connectors: ConnectorCatalogEntry[] = [
  {
    name: 'postgres',
    role: 'source',
    config_schema: {},
    supported_strategies: ['FULL_LOAD', 'INCREMENTAL', 'CDC'],
    cdc_prerequisites: ['wal_level = logical on the source server.'],
  },
  // Azure SQL has no CDC — the read strategy must not be offered for it at all.
  { name: 'azuresql', role: 'source', config_schema: {}, supported_strategies: ['FULL_LOAD', 'INCREMENTAL'] },
  {
    name: 'postgres',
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
  vi.spyOn(api, 'listStreams').mockResolvedValue({ streams: ['orders'] })
  vi.spyOn(api, 'streamSchema').mockResolvedValue({
    stream: 'orders',
    columns: { id: 'integer', name: 'text' },
    not_null: [],
  })
  vi.spyOn(api, 'validatePipeline').mockResolvedValue({ valid: true, errors: [] })
})

// The Select is a custom listbox portalled to <body>. Target each one via its own label —
// matching triggers by their placeholder text is ambiguous, since source and destination
// share one — and wait for the options to arrive, because the trigger mounts before the
// data behind it has loaded.
async function choose(labelText: string, optionText: string) {
  let trigger: HTMLElement | undefined
  await waitFor(() => {
    const label = [...document.querySelectorAll('label')].find((l) =>
      l.textContent?.startsWith(labelText),
    )
    trigger = label?.querySelector('button[role=combobox]') as HTMLElement | undefined
    expect(trigger).toBeTruthy()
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
    (i) => i.name === group && i.closest('label')?.querySelector('.t')?.textContent === value,
  )
  fireEvent.click(el as HTMLElement)
}

async function toBehaviorStep(sourceName = 'pg-src') {
  renderWizard()
  await screen.findByText('Route')
  await choose('Source connection', `${sourceName} (${sourceName === 'pg-src' ? 'postgres' : 'azuresql'})`)
  await choose('Table / stream', 'orders')
  await choose('Destination connection', 'pg-dst (postgres)')
  fireEvent.click(screen.getByText('Next'))
  await screen.findByText('Behavior')
}

describe('Wizard behavior step — only available options are offered', () => {
  it('hides a read strategy the source does not support', async () => {
    await toBehaviorStep('sql-src')
    await waitFor(() => expect(offered('read')).toEqual(['FULL_LOAD', 'INCREMENTAL']))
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
    await waitFor(() => expect(offered('write')).toEqual(['APPEND', 'MERGE']))
    // HARD_DELETE and SOFT_DELETE both need a complete snapshot.
    expect(offered('delete')).toEqual(['IGNORE'])
  })

  it('moves a selection that is no longer offered', async () => {
    await toBehaviorStep()
    await waitFor(() => expect(offered('delete').length).toBe(3))

    pick('delete', 'HARD_DELETE')
    await waitFor(() => expect(selected('delete')).toBe('HARD_DELETE'))

    pick('read', 'INCREMENTAL')
    await waitFor(() => expect(selected('delete')).toBe('IGNORE'))
  })

  it('retires SOFT_DELETE when the write mode leaves MERGE, without hiding write modes', async () => {
    await toBehaviorStep()
    await waitFor(() => expect(offered('delete')).toContain('SOFT_DELETE'))

    pick('write', 'MERGE')
    pick('delete', 'SOFT_DELETE')
    await waitFor(() => expect(selected('delete')).toBe('SOFT_DELETE'))

    pick('write', 'APPEND')
    // The delete strategy adapts; every write mode stays reachable so there is no dead end.
    await waitFor(() => expect(offered('delete')).not.toContain('SOFT_DELETE'))
    expect(offered('write')).toEqual(['APPEND', 'MERGE', 'REPLACE'])
    expect(selected('delete')).not.toBe('SOFT_DELETE')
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
    await waitFor(() => expect(offered('write')).toEqual(['MERGE']))
  })
})

describe('Wizard gating', () => {
  it('blocks Next on the route step until source, stream and destination are set', async () => {
    renderWizard()
    await screen.findByText('Route')
    expect((screen.getByText('Next') as HTMLButtonElement).disabled).toBe(true)

    await choose('Source connection', 'pg-src (postgres)')
    await choose('Table / stream', 'orders')
    expect((screen.getByText('Next') as HTMLButtonElement).disabled).toBe(true)

    await choose('Destination connection', 'pg-dst (postgres)')
    await waitFor(() => expect((screen.getByText('Next') as HTMLButtonElement).disabled).toBe(false))
  })

  it('blocks Next on the behavior step until a primary key is chosen', async () => {
    await toBehaviorStep()
    await waitFor(() => expect(offered('read').length).toBeGreaterThan(0))
    expect((screen.getByText('Next') as HTMLButtonElement).disabled).toBe(true)

    fireEvent.click(document.querySelector('table input[type=checkbox]') as HTMLElement)
    await waitFor(() => expect((screen.getByText('Next') as HTMLButtonElement).disabled).toBe(false))
  })

  it('says what is missing while Next is disabled', async () => {
    // UX-18: Next went dim with no word on why.
    await toBehaviorStep()
    await waitFor(() => expect(offered('read').length).toBeGreaterThan(0))
    const next = screen.getByText('Next')
    const why = await screen.findByText('Pick at least one primary-key column.')
    expect(next).toHaveAttribute('aria-describedby', why.id)

    pick('read', 'INCREMENTAL')
    expect(await screen.findByText('Pick a cursor column for INCREMENTAL.')).toBeInTheDocument()

    pick('read', 'FULL_LOAD')
    fireEvent.click(document.querySelector('table input[type=checkbox]') as HTMLElement)
    await waitFor(() => expect(next).not.toBeDisabled())
    expect(screen.queryByText(/^Pick /)).toBeNull()
    expect(next).not.toHaveAttribute('aria-describedby')
  })

  it('names the first missing route choice', async () => {
    renderWizard()
    expect(await screen.findByText('Pick a source connection.')).toBeInTheDocument()
    await choose('Source connection', 'pg-src (postgres)')
    expect(await screen.findByText('Pick a table.')).toBeInTheDocument()
  })

  it('requires a cursor column for INCREMENTAL', async () => {
    await toBehaviorStep()
    await waitFor(() => expect(offered('read').length).toBeGreaterThan(0))
    fireEvent.click(document.querySelector('table input[type=checkbox]') as HTMLElement)
    await waitFor(() => expect((screen.getByText('Next') as HTMLButtonElement).disabled).toBe(false))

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
    }))
    vi.spyOn(api, 'streamSchema').mockImplementation(async (_id: string, s: string) => {
      const columns: Record<string, string> =
        s === 'orders' ? { id: 'integer', name: 'text' } : { cust_id: 'integer', email: 'text' }
      return { stream: s, columns, not_null: [] }
    })
  })

  async function chooseCdcThenSwitchToAzure() {
    await toBehaviorStep()
    await waitFor(() => expect(offered('read')).toContain('CDC'))
    pick('read', 'CDC')
    fireEvent.click(document.querySelector('table input[type=checkbox]') as HTMLElement)
    await waitFor(() => expect((screen.getByText('Next') as HTMLButtonElement).disabled).toBe(false))

    fireEvent.click(screen.getByText('Back'))
    await screen.findByText('Route')
    await choose('Source connection', 'sql-src (azuresql)')
    await choose('Table / stream', 'customers')
    await waitFor(() => expect((screen.getByText('Next') as HTMLButtonElement).disabled).toBe(false))
    fireEvent.click(screen.getByText('Next'))
    await screen.findByText('Behavior')
    await waitFor(() => expect(offered('read')).toEqual(['FULL_LOAD', 'INCREMENTAL']))
  }

  it('does not offer the previous table\'s columns while the new table\'s schema is unavailable', async () => {
    // Picking another table cleared the primary key and cursor but kept the old columns, so
    // when the new schema failed (or hadn't arrived) a key from the old table could be picked
    // and passed the "exists in this table" check; the server then ended every run CONFIG_ERROR.
    vi.spyOn(api, 'listStreams').mockResolvedValue({ streams: ['orders', 'customers'] })
    vi.spyOn(api, 'streamSchema').mockImplementation(async (_id: string, s: string) => {
      if (s === 'customers') throw new Error('schema unavailable')
      return { stream: s, columns: { id: 'integer', name: 'text' }, not_null: [] }
    })
    await toBehaviorStep()
    await waitFor(() => expect(document.querySelectorAll('table input[type=checkbox]').length).toBe(2))

    fireEvent.click(screen.getByText('Back'))
    await screen.findByText('Route')
    await choose('Table / stream', 'customers')
    fireEvent.click(screen.getByText('Next'))
    await screen.findByText('Behavior')

    expect(document.querySelectorAll('table input[type=checkbox]').length).toBe(0)
  })

  it('moves the read strategy to one the new source supports', async () => {
    await chooseCdcThenSwitchToAzure()
    expect(selected('read')).toBe('FULL_LOAD')
  })

  it('clears the primary key chosen for the previous table', async () => {
    await chooseCdcThenSwitchToAzure()
    const boxes = [...document.querySelectorAll<HTMLInputElement>('table input[type=checkbox]')]
    expect(boxes.some((b) => b.checked)).toBe(false)
    expect((screen.getByText('Next') as HTMLButtonElement).disabled).toBe(true)
  })

  it('moves focus to the new step heading so the step change is announced', async () => {
    // L-27: changing step left focus on a button that no longer existed.
    await chooseCdcThenSwitchToAzure()
    expect(document.activeElement).toHaveTextContent('Behavior')
    expect(document.activeElement?.tagName).toBe('H2')
  })

  it('sends the table to pre-flight so the source itself is checked', async () => {
    // UX-05: without the stream, pre-flight could only check the strategy matrix and said
    // "passed" for a primary key the first run then rejected.
    await chooseCdcThenSwitchToAzure()
    fireEvent.click(document.querySelector('table input[type=checkbox]') as HTMLElement)
    await waitFor(() => expect((screen.getByText('Next') as HTMLButtonElement).disabled).toBe(false))
    fireEvent.click(screen.getByText('Next'))
    await waitFor(() => expect(api.validatePipeline).toHaveBeenCalled())
    expect(vi.mocked(api.validatePipeline).mock.calls[0][0]).toMatchObject({
      stream: 'customers',
      read_config: null,
    })
  })

  it('refuses a blank name and trims the one it sends', async () => {
    // L-26: the wizard checked !name, so "   " was accepted; the edit form trimmed.
    const create = vi.spyOn(api, 'createPipeline').mockResolvedValue({} as never)
    await chooseCdcThenSwitchToAzure()
    fireEvent.click(document.querySelector('table input[type=checkbox]') as HTMLElement)
    await waitFor(() => expect((screen.getByText('Next') as HTMLButtonElement).disabled).toBe(false))
    fireEvent.click(screen.getByText('Next'))
    const button = (await screen.findByText('Create pipeline')) as HTMLButtonElement
    fireEvent.change(screen.getByLabelText(/Pipeline name/), { target: { value: '   ' } })
    expect(button.disabled).toBe(true)
    fireEvent.change(screen.getByLabelText(/Pipeline name/), { target: { value: '  orders  ' } })
    fireEvent.click(button)
    await waitFor(() => expect(create).toHaveBeenCalled())
    expect(create.mock.calls[0][0].name).toBe('orders')
  })

  it('submits only choices that belong to the current route', async () => {
    const create = vi.spyOn(api, 'createPipeline').mockResolvedValue({} as never)
    await chooseCdcThenSwitchToAzure()
    fireEvent.click(document.querySelector('table input[type=checkbox]') as HTMLElement)
    await waitFor(() => expect((screen.getByText('Next') as HTMLButtonElement).disabled).toBe(false))
    fireEvent.click(screen.getByText('Next'))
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
  })
})

describe('Wizard request races', () => {
  it('ignores a slow table list for a source the user has already switched away from', async () => {
    // M-22: the first source's streams arrived after the second's and replaced them, so
    // picking a table then queried the wrong connection.
    let releaseFirst: (v: { streams: string[] }) => void = () => {}
    vi.spyOn(api, 'listStreams').mockImplementation((id: string) =>
      id === 's1'
        ? new Promise((resolve) => (releaseFirst = resolve))
        : Promise.resolve({ streams: ['customers'] }),
    )
    renderWizard()
    await screen.findByText('Route')
    await choose('Source connection', 'pg-src (postgres)')
    await choose('Source connection', 'sql-src (azuresql)')
    await screen.findByText('Table / stream')
    await act(async () => releaseFirst({ streams: ['orders_from_pg'] }))
    await choose('Table / stream', 'customers')
    expect(screen.queryByText('orders_from_pg')).toBeNull()
  })
})

describe('Wizard initial load', () => {
  it('reports a failed load instead of rendering an empty wizard', async () => {
    // M-25: the initial loads had no error handling: an unhandled rejection and a blank
    // Behavior step with Next permanently disabled, and no message.
    vi.spyOn(api, 'catalogOptions').mockRejectedValue(new Error('server down'))
    renderWizard()
    expect(await screen.findByText(/Could not load .*server down/)).toBeInTheDocument()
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
    await toBehaviorStep()
    expect(location).toBe('/pipelines/new?step=2')
    fireEvent.click(screen.getByText('Back'))
    await screen.findByText('Route')
    expect(location).toBe('/pipelines/new?step=1')
  })

  it('restores the draft and the step after a reload', async () => {
    await toBehaviorStep()
    fireEvent.click(document.querySelector('table input[type=checkbox]') as HTMLElement)
    cleanup()

    renderWizard('/pipelines/new?step=2')
    await screen.findByText('Behavior')
    await waitFor(() =>
      expect(document.querySelector<HTMLInputElement>('table input[type=checkbox]')?.checked).toBe(true),
    )
    // UX-29: "pg-src.orders" read as schema.table, a concept H-10 removed.
    expect(screen.getByText(/pg-src · orders → pg-dst/)).toBeInTheDocument()
    await waitFor(() => expect((screen.getByText('Next') as HTMLButtonElement).disabled).toBe(false))
  })

  it('caps a step the draft has not reached', async () => {
    renderWizard('/pipelines/new?step=3')
    await screen.findByText('Route')
    await waitFor(() => expect(location).toBe('/pipelines/new?step=1'))
  })

  it('discards the draft on cancel', async () => {
    const onCancel = vi.fn()
    renderWizard('/pipelines/new', onCancel)
    await choose('Source connection', 'pg-src (postgres)')
    expect(sessionStorage.getItem(DRAFT_KEY)).toContain('s1')
    fireEvent.click(screen.getByText('Cancel'))
    expect(onCancel).toHaveBeenCalled()
    expect(sessionStorage.getItem(DRAFT_KEY)).toBeNull()
  })

  it('drops a restored connection that no longer exists', async () => {
    sessionStorage.setItem(
      DRAFT_KEY,
      JSON.stringify({ sourceConnId: 'gone', stream: 'orders', destConnId: 'd1', primaryKey: ['id'] }),
    )
    renderWizard('/pipelines/new?step=2')
    await screen.findByText('Route')
    await waitFor(() => expect(JSON.parse(sessionStorage.getItem(DRAFT_KEY) ?? '{}')).toMatchObject({
      sourceConnId: '',
      stream: '',
      primaryKey: [],
      destConnId: 'd1',
    }))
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
    sessionStorage.setItem(
      DRAFT_KEY,
      JSON.stringify({
        sourceConnId: 's1', stream: 'orders', destConnId: 'd1', readStrategy: 'FULL_LOAD',
        writeMode: 'REPLACE', primaryKey: ['id'],
      }),
    )
    renderWizard('/pipelines/new?step=2')
    await screen.findByText('Behavior')
    await act(async () => release())
    await waitFor(() => expect(draft().writeMode).not.toBe('REPLACE'))
  })

  it('moves a restored read strategy the source does not support', async () => {
    const release = deferCatalog(connectors)
    sessionStorage.setItem(
      DRAFT_KEY,
      JSON.stringify({
        sourceConnId: 's2', stream: 'orders', destConnId: 'd1', readStrategy: 'CDC',
        writeMode: 'MERGE', primaryKey: ['id'],
      }),
    )
    renderWizard('/pipelines/new?step=2')
    await screen.findByText('Behavior')
    await act(async () => release())
    await waitFor(() => expect(draft().readStrategy).toBe('FULL_LOAD'))
  })
})


describe('Wizard URL and pre-flight edge cases', () => {
  const fullDraft = {
    sourceConnId: 's1', stream: 'orders', destConnId: 'd1', readStrategy: 'FULL_LOAD',
    writeMode: 'MERGE', deleteStrategy: 'IGNORE', primaryKey: ['id'],
  }

  it('treats a non-integer ?step= as the first step, not a step that does not exist', async () => {
    // ?step=2.5 gave a fractional index that the clamp left alone: no step matched, so the
    // page was an empty card with Next and Create buttons.
    sessionStorage.setItem(DRAFT_KEY, JSON.stringify(fullDraft))
    renderWizard('/pipelines/new?step=2.5')
    await screen.findByText('Route')
    await waitFor(() => expect(location).toBe('/pipelines/new?step=1'))
  })

  it('shows the newest pre-flight result when an older request answers last', async () => {
    // The validate request had no latest-wins guard: after Back, a change and Next, a slow
    // answer for the old configuration could replace the new one, so "Pre-flight passed"
    // sat over a configuration that had not been checked.
    sessionStorage.setItem(DRAFT_KEY, JSON.stringify(fullDraft))
    const answers: ((v: { valid: boolean; errors: string[] }) => void)[] = []
    vi.spyOn(api, 'validatePipeline').mockImplementation(
      () => new Promise((resolve) => answers.push(resolve)),
    )
    renderWizard('/pipelines/new?step=3')
    await waitFor(() => expect(answers.length).toBe(1))
    fireEvent.click(screen.getByText('Back'))
    await screen.findByText('Behavior')
    await waitFor(() => expect((screen.getByText('Next') as HTMLButtonElement).disabled).toBe(false))
    fireEvent.click(screen.getByText('Next'))
    await waitFor(() => expect(answers.length).toBe(2))

    await act(async () => answers[1]({ valid: false, errors: ['key is not unique'] }))
    await act(async () => answers[0]({ valid: true, errors: [] }))

    expect(screen.getByText(/key is not unique/)).toBeInTheDocument()
    expect(screen.queryByText(/Pre-flight passed/)).toBeNull()
  })
})


describe('Wizard column checks', () => {
  it('does not take an inherited property name for a column of the table', async () => {
    // `'constructor' in columns` is true for any object, so a key named like an inherited
    // property passed "exists in this table" and the pipeline was created with it.
    sessionStorage.setItem(
      DRAFT_KEY,
      JSON.stringify({
        sourceConnId: 's1', stream: 'orders', destConnId: 'd1', readStrategy: 'FULL_LOAD',
        writeMode: 'MERGE', deleteStrategy: 'IGNORE', primaryKey: ['constructor'],
      }),
    )
    renderWizard('/pipelines/new?step=2')
    await screen.findByText('Behavior')
    await waitFor(() => expect(document.querySelectorAll('table input[type=checkbox]').length).toBe(2))
    expect((screen.getByText('Next') as HTMLButtonElement).disabled).toBe(true)
    expect(screen.getByText('Pick primary-key columns from this table.')).toBeInTheDocument()
  })
})
