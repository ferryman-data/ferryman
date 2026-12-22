import { act, cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { signInAs } from '../test/signIn'
import { MemoryRouter } from 'react-router-dom'
import PipelineDetail from './PipelineDetail'
import {
  api,
  type CatalogOptions,
  type Connection,
  type Pipeline,
  type RunStats,
  type Run,
} from '../api/client'
import { ToastProvider } from '../toast/ToastContext'

const params = vi.hoisted(() => ({ id: 'p1' }))

afterEach(() => {
  vi.restoreAllMocks()
  params.id = 'p1'
})
beforeEach(() => {
  signInAs('ADMIN')
})

vi.mock('react-router-dom', async (orig) => {
  const actual = await orig<typeof import('react-router-dom')>()
  return { ...actual, useNavigate: () => vi.fn(), useParams: () => ({ id: params.id }) }
})

const pipeline = {
  id: 'p1',
  name: 'Demo',
  description: null,
  source_connection_id: 's1',
  destination_connection_id: 'd1',
  source_connection_name: 'pg-src',
  destination_connection_name: 'pg-dst',
  stream: 'orders',
  read_strategy: 'FULL_LOAD',
  write_mode: 'MERGE',
  delete_strategy: 'SOFT_DELETE',
  primary_key_columns: ['id', 'region'],
  read_config: null,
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
} as Pipeline

const run = {
  id: 'r1',
  pipeline_id: 'p1',
  status: 'SUCCEEDED',
  attempt: 1,
  worker_id: 'w1',
  queued_at: '2026-08-08T10:00:00Z',
  started_at: '2026-08-08T10:00:05Z',
  staged_at: null,
  completed_at: '2026-08-08T10:00:30Z',
  records_extracted: 10,
  records_written: 10,
  records_skipped: 0,
  records_inserted: null,
  records_updated: null,
  records_deleted: null,
  error_message: null,
  checkpoint_data: null,
} as Run

const options = {
  read_strategies: [],
  write_modes: [],
  delete_strategies: [],
  type_change_policies: [],
  schedule_types: [],
  run_statuses: [{ value: 'FAILED', description: 'broke' }],
  run_timeout_default_seconds: 86400,
  constraints: {},
} as unknown as CatalogOptions

const noStats: RunStats = {
  succeeded_runs: 0,
  records_read: 0,
  records_inserted: 0,
  records_updated: 0,
  records_deleted: 0,
  counted_since: null,
  changes_counted_since: null,
}

// The charts ask for the successful runs only; a test that is about the run table gets none
// there unless it says otherwise.
const isChartRequest = (p?: { status?: string[]; limit?: number; minRows?: number }) =>
  p?.status?.join() === 'SUCCEEDED' && (p.limit === 30 || p.minRows !== undefined)
// Of those, the rated runs, asked for apart: the throughput's trend reaches back through them.
const isRatedRequest = (p?: { minRows?: number }) => p?.minRows !== undefined

function stub(
  over: {
    pipeline?: Pipeline | null
    runs?: Run[]
    total?: number
    chartRuns?: Run[]
    ratedRuns?: Run[]
    stats?: RunStats
  } = {},
) {
  vi.spyOn(api, 'getPipeline').mockResolvedValue(over.pipeline ?? pipeline)
  vi.spyOn(api, 'pipelineStats').mockResolvedValue(over.stats ?? noStats)
  const pr = vi
    .spyOn(api, 'pipelineRuns')
    .mockImplementation(async (_id, p) =>
      isRatedRequest(p)
        ? { items: over.ratedRuns ?? [], total: over.ratedRuns?.length ?? 0 }
        : isChartRequest(p)
          ? { items: over.chartRuns ?? [], total: over.chartRuns?.length ?? 0 }
          : { items: over.runs ?? [run], total: over.total ?? 1 },
    )
  vi.spyOn(api, 'listConnections').mockResolvedValue([
    { id: 's1', name: 'pg-src', roles: ['source'], connector: 'postgres', config: {}, usable: true },
    { id: 'd1', name: 'pg-dst', roles: ['destination'], connector: 'postgres', config: {}, usable: true },
  ] as Connection[])
  vi.spyOn(api, 'catalogOptions').mockResolvedValue(options)
  vi.spyOn(api, 'getConnection').mockResolvedValue({ id: 's1', usable: true } as Connection)
  return pr
}

const renderPage = (at = '/') =>
  render(
    <MemoryRouter initialEntries={[at]}>
      <ToastProvider>
        <PipelineDetail />
      </ToastProvider>
    </MemoryRouter>,
  )

describe('PipelineDetail', () => {
  it('shows the new pipeline, and not a late response for the previous one, when the id changes', async () => {
    // The router reuses this component for /pipelines/:id, so the old pipeline stayed on
    // screen until the new one arrived, and a slower response for it overwrote the new one.
    stub()
    let resolveFirst: (p: Pipeline) => void = () => {}
    vi.spyOn(api, 'getPipeline').mockImplementation((id: string) =>
      id === 'a'
        ? new Promise<Pipeline>((r) => (resolveFirst = r))
        : Promise.resolve({ ...pipeline, id: 'b', name: 'Beta pipeline' } as Pipeline),
    )
    params.id = 'a'
    const { rerender } = renderPage()
    params.id = 'b'
    rerender(
      <MemoryRouter>
        <ToastProvider>
          <PipelineDetail />
        </ToastProvider>
      </MemoryRouter>,
    )
    await waitFor(() => expect(screen.getAllByText('Beta pipeline').length).toBeGreaterThan(0))
    await act(async () => resolveFirst({ ...pipeline, id: 'a', name: 'Alpha pipeline' } as Pipeline))
    expect(screen.queryAllByText('Alpha pipeline')).toHaveLength(0)
    expect(screen.getAllByText('Beta pipeline').length).toBeGreaterThan(0)
  })

  it('shows the pipeline configuration', async () => {
    stub()
    renderPage()
    await waitFor(() => expect(screen.getByText('Demo')).toBeInTheDocument())
    expect(screen.getByText('Full load')).toBeInTheDocument()
    expect(screen.getByText('Soft delete')).toBeInTheDocument()
    // Each key column is its own tag rather than a joined string.
    const tags = [...document.querySelectorAll('.tag.accent')].map((t) => t.textContent)
    expect(tags).toEqual(['id', 'region'])
  })

  // UX-12: the card omitted the cursor, the cadence and the description, set its keys in
  // tracked capitals, and flowed them as one wrapping line.
  it('lays the configuration out as sentence-case key/value pairs', async () => {
    stub({
      pipeline: {
        ...pipeline,
        description: 'Orders for the finance mart',
        read_strategy: 'INCREMENTAL',
        read_config: { cursor_column: 'updated_at' },
      },
    })
    renderPage()
    await waitFor(() => expect(screen.getByText('Demo')).toBeInTheDocument())
    const keys = [...document.querySelectorAll('.detail-card dl dt')].map((d) => d.textContent)
    expect(keys).toEqual([
      'Read',
      'Write',
      'Delete',
      'Type changes',
      'Lineage columns',
      'Primary key',
      'Cursor',
      'Copied',
      'Runs',
      'Time limit',
      'Retries',
      'Description',
    ])
    const value = (k: string) =>
      [...document.querySelectorAll('.detail-card dl dt')].find((d) => d.textContent === k)
        ?.nextElementSibling?.textContent
    expect(value('Cursor')).toBe('updated_at')
    expect(value('Runs')).toBe('every 15m')
    expect(value('Description')).toBe('Orders for the finance mart')
  })

  it('holds the page in its own shape until the pipeline answers', async () => {
    stub()
    vi.spyOn(api, 'getPipeline').mockReturnValue(new Promise(() => {}))
    renderPage()
    // The page's one h1 and its sections are there from the first render; the rest is bars.
    expect(screen.getByRole('heading', { level: 1 })).toHaveTextContent('Pipelines')
    expect(screen.getByRole('heading', { level: 2, name: 'Run history' })).toBeInTheDocument()
    expect(screen.getAllByText('Loading…').length).toBeGreaterThan(0)
    expect(document.querySelectorAll('.detail-card .detail-groups > section')).toHaveLength(3)
    expect(document.querySelector('.detail-card dl')).toBeNull()
  })

  it('sorts the settings into three named groups, with the description in a list of its own', async () => {
    // How it copies, which columns, when it runs: one grid of a dozen tiles had no order, and a
    // long column name ran over the tile beside it.
    stub({
      pipeline: {
        ...pipeline,
        description: 'Orders for the finance mart',
        read_strategy: 'INCREMENTAL',
        read_config: { cursor_column: 'updated_at' },
      },
    })
    renderPage()
    await waitFor(() => expect(screen.getByText('Demo')).toBeInTheDocument())
    const group = (name: string) =>
      [...screen.getByRole('region', { name }).querySelectorAll('dt')].map((d) => d.textContent)
    expect(group('Behavior')).toEqual(['Read', 'Write', 'Delete', 'Type changes', 'Lineage columns'])
    expect(group('Columns')).toEqual(['Primary key', 'Cursor', 'Copied'])
    expect(group('Schedule')).toEqual(['Runs', 'Time limit', 'Retries'])
    for (const name of ['Behavior', 'Columns', 'Schedule'])
      expect(screen.getByRole('heading', { level: 2, name })).toBeInTheDocument()

    const lists = [...document.querySelectorAll('.detail-card dl.kv')]
    expect(lists).toHaveLength(4)
    for (const dl of lists)
      for (const child of dl.children) {
        expect(child.tagName).toBe('DIV')
        expect([...child.children].map((c) => c.tagName)).toEqual(['DT', 'DD'])
      }
    expect([...lists[3].querySelectorAll('dt')].map((d) => d.textContent)).toEqual(['Description'])
  })

  it('shows a key or cursor column whole, in a tag that wraps within its group', async () => {
    stub({
      pipeline: {
        ...pipeline,
        primary_key_columns: ['organization_identifier', 'order_line_reference_number'],
        read_strategy: 'INCREMENTAL',
        read_config: { cursor_column: 'last_modified_timestamp' },
      },
    })
    renderPage()
    for (const name of ['organization_identifier', 'order_line_reference_number', 'last_modified_timestamp'])
      expect(await screen.findByText(name)).toHaveClass('tag', 'fit')
  })

  it("shows the pipeline's time limit, or the deployment default it follows", async () => {
    const value = () =>
      [...document.querySelectorAll('.detail-card dl dt')].find((d) => d.textContent === 'Time limit')
        ?.nextElementSibling?.textContent
    stub()
    const { unmount } = renderPage()
    await waitFor(() => expect(value()).toBe('24h (default)'))
    unmount()
    stub({ pipeline: { ...pipeline, run_timeout_seconds: 5400 } })
    renderPage()
    await waitFor(() => expect(value()).toBe('1h 30m'))
  })

  it("shows the pipeline's retries", async () => {
    const value = () =>
      [...document.querySelectorAll('.detail-card dl dt')].find((d) => d.textContent === 'Retries')
        ?.nextElementSibling?.textContent
    stub({ pipeline: { ...pipeline, max_retries: 2, retry_delay_seconds: 300 } })
    renderPage()
    await waitFor(() => expect(value()).toBe('2 times, after 5m and 10m'))
  })

  it('says which columns it copies: every one, or the chosen ones by name', async () => {
    // #286: only the edit form showed them, which needs pipelines:update.
    const columns = () =>
      [...document.querySelectorAll('.detail-card dl dt')].find((d) => d.textContent === 'Copied')
        ?.nextElementSibling?.textContent
    stub()
    renderPage()
    await waitFor(() => expect(columns()).toBe('Every column'))
    expect(screen.queryByText(/^Copies only:/)).toBeNull()
    cleanup()

    stub({ pipeline: { ...pipeline, read_config: { columns: ['id', 'total', 'updated_at'] } } as Pipeline })
    renderPage()
    await waitFor(() => expect(columns()).toBe('3 chosen'))
    expect(
      screen.getByText('Copies only: id, total, updated_at. Any other column of the source is left out.'),
    ).toBeInTheDocument()
  })

  it("compares the copied columns with the source's on request, and names the ones left out", async () => {
    // #286: "12 of 15" needs the table's columns, which the pipeline doesn't carry.
    stub({
      pipeline: { ...pipeline, read_config: { columns: ['id', 'total', 'dropped_since'] } } as Pipeline,
    })
    const schema = vi.spyOn(api, 'streamSchema').mockResolvedValue({
      columns: { id: 'integer', total: 'numeric', note: 'text', internal: 'text' },
    } as never)
    renderPage()
    const button = await screen.findByRole('button', { name: 'Compare with the source' })
    // Nothing is read from the source until it is asked for.
    expect(schema).not.toHaveBeenCalled()
    const said = button.closest('p')!.nextElementSibling!
    expect(said).toHaveAttribute('role', 'status')
    expect(said).toBeEmptyDOMElement()

    fireEvent.click(button)
    await waitFor(() =>
      expect(said).toHaveTextContent(
        'Copies 2 of the 4 columns in the source. Left out: note, internal. No longer in the source: dropped_since.',
      ),
    )
    // What the source holds now: with the pipeline's id a folder answers with the columns its
    // last run saved (review of #364).
    expect(schema).toHaveBeenCalledWith('s1', 'orders', undefined, undefined)
  })

  it('says a comparison came from a sample of the files, and claims no column is gone', async () => {
    // Review of #364: a column only unsampled files have was reported as no longer in the source.
    stub({ pipeline: { ...pipeline, read_config: { columns: ['id', 'rare'] } } as Pipeline })
    vi.spyOn(api, 'streamSchema').mockResolvedValue({
      columns: { id: 'integer', note: 'text' },
      sampled: true,
    } as never)
    renderPage()
    fireEvent.click(await screen.findByRole('button', { name: 'Compare with the source' }))
    expect(
      await screen.findByText(
        "Read from a sample of the folder's files, not all of them. Copies 1 of the 2 columns in the files sampled. Left out: note. Not in the files sampled: rare.",
      ),
    ).toBeInTheDocument()
  })

  it('offers no comparison through a connection the viewer may not use', async () => {
    // Review of #364: connections:use is not enough for a restricted connection; the button
    // always failed with 403.
    stub({ pipeline: { ...pipeline, read_config: { columns: ['id'] } } as Pipeline })
    const asked = vi.spyOn(api, 'getConnection').mockResolvedValue({ id: 's1', usable: false } as Connection)
    renderPage()
    await screen.findByText(/^Copies only: id\./)
    await waitFor(() => expect(asked).toHaveBeenCalledWith('s1'))
    expect(screen.queryByRole('button', { name: 'Compare with the source' })).toBeNull()
  })

  it('says why when the source could not be read, and offers no comparison without connections:use', async () => {
    stub({ pipeline: { ...pipeline, read_config: { columns: ['id'] } } as Pipeline })
    vi.spyOn(api, 'streamSchema').mockRejectedValue(new Error('connection refused'))
    renderPage()
    fireEvent.click(await screen.findByRole('button', { name: 'Compare with the source' }))
    expect(await screen.findByText(/connection refused/)).toBeInTheDocument()
    cleanup()

    signInAs(['pipelines:view', 'runs:view'])
    stub({ pipeline: { ...pipeline, read_config: { columns: ['id'] } } as Pipeline })
    renderPage()
    await screen.findByText(/^Copies only: id\./)
    expect(screen.queryByRole('button', { name: 'Compare with the source' })).toBeNull()
  })

  it('says how a folder is read, every setting, in the words the connector gives them', async () => {
    // #286: the file format and "File names containing" were on the edit form alone.
    stub({
      pipeline: {
        ...pipeline,
        source_connector: 'azureblob',
        read_config: {
          options: { file_format: 'csv', file_name_contains: 'orders', file_discovery: 'change_feed' },
        },
      } as Pipeline,
    })
    const catalog = vi.spyOn(api, 'catalogConnectors').mockResolvedValue([
      {
        role: 'source',
        name: 'azureblob',
        read_schema: {
          properties: {
            file_format: { title: 'File format', enum: ['csv', 'parquet'], 'x-enum-titles': { csv: 'CSV' } },
            file_name_contains: { title: 'File names containing', type: 'string' },
            file_discovery: {
              title: 'New files are found by',
              enum: ['listing', 'change_feed'],
              'x-enum-titles': { change_feed: 'The change feed' },
              'x-editable': true,
            },
          },
        },
      },
    ] as never)
    renderPage()
    expect(
      await screen.findByText(
        'File format: CSV · File names containing: orders · New files are found by: The change feed',
      ),
    ).toBeInTheDocument()
    expect(catalog).toHaveBeenCalledTimes(1)
  })

  it("names the destination's own choice in the Columns group", async () => {
    stub({
      pipeline: {
        ...pipeline,
        destination_connector: 'snowflake',
        target_config: { names: 'upper_snake', namespace: 'SALES', table: 'ORDERS' },
      } as Pipeline,
    })
    vi.spyOn(api, 'catalogConnectors').mockResolvedValue([
      {
        role: 'destination',
        name: 'snowflake',
        target_schema: {
          properties: {
            names: {
              title: 'Names',
              enum: ['upper_snake', 'as_source'],
              'x-enum-titles': { upper_snake: 'Upper snake case' },
            },
            table: { title: 'Table', type: 'string' },
          },
        },
      },
    ] as never)
    renderPage()
    const names = await waitFor(() => {
      const dt = [...document.querySelectorAll('.detail-card dl dt')].find((d) => d.textContent === 'Names')
      expect(dt).toBeDefined()
      return dt
    })
    expect(names?.nextElementSibling?.textContent).toBe('Upper snake case')
  })

  it('asks for no connector catalog for a pipeline with no file settings', async () => {
    stub()
    const catalog = vi.spyOn(api, 'catalogConnectors')
    renderPage()
    await screen.findByText('Every column')
    expect(catalog).not.toHaveBeenCalled()
  })

  it('shows a capped read under way, its cap and its next part', async () => {
    const value = (key: string) =>
      [...document.querySelectorAll('.detail-card dl dt')].find((d) => d.textContent === key)
        ?.nextElementSibling?.textContent
    stub({
      pipeline: {
        ...pipeline,
        read_strategy: 'INCREMENTAL',
        max_rows_per_run: 1000000,
        backfill: { rows: 37000000, since: '2026-10-01T08:00:00Z' },
        next_run: { at: '2020-01-01T00:00:00Z', attempt: 1, kind: 'continue' },
      },
    })
    renderPage()
    await waitFor(() => expect(value('Rows per run')).toBe((1000000).toLocaleString('en-US')))
    expect(value('Next run')).toContain('Next part of the backfill, due now')
    expect(screen.getByText(/^Backfilling:/)).toHaveTextContent(
      `${(37000000).toLocaleString('en-US')} rows so far`,
    )
  })

  it('says one row, not one rows', async () => {
    stub({ pipeline: { ...pipeline, read_strategy: 'INCREMENTAL', backfill: { rows: 1, since: null } } })
    renderPage()
    expect(await screen.findByText(/^Backfilling:/)).toHaveTextContent(/^Backfilling: 1 row so far\. /)
  })

  it('leaves out rows that do not apply', async () => {
    stub()
    renderPage()
    await waitFor(() => expect(screen.getByText('Demo')).toBeInTheDocument())
    const keys = [...document.querySelectorAll('.detail-card dl dt')].map((d) => d.textContent)
    expect(keys).not.toContain('Cursor')
    expect(keys).not.toContain('Rows per run')
    expect(screen.queryByText(/^Backfilling:/)).toBeNull()
    expect(keys).not.toContain('Description')
  })

  it('sums up health from the last run and the recent failures', async () => {
    const pr = stub({
      pipeline: {
        ...pipeline,
        last_run: {
          id: 'r9',
          status: 'FAILED',
          queued_at: new Date(Date.now() - 2 * 60_000).toISOString(),
          completed_at: null,
        },
      },
    })
    pr.mockImplementation(async (_id, p) =>
      p?.limit === 20
        ? { items: [{ ...run, status: 'FAILED' }, { ...run, status: 'CONFIG_ERROR' }, run], total: 3 }
        : { items: [run], total: 1 },
    )
    renderPage()
    const health = await screen.findByText(/2 of the last 3 runs failed/)
    expect(health.closest('.health')?.textContent).toMatch(/Last run.*Failed.*2m ago/)
  })

  it('says nothing about failures with only one run, and counts one successful run in the singular', async () => {
    const pr = stub({
      pipeline: {
        ...pipeline,
        last_run: { id: 'r1', status: 'SUCCEEDED', queued_at: new Date().toISOString(), completed_at: null },
      },
      chartRuns: [run],
    })
    pr.mockImplementation(async (_id, p) =>
      isChartRequest(p) ? { items: [run], total: 1 } : { items: [run], total: 1 },
    )
    renderPage('/?view=charts')
    expect(await screen.findByText('Last successful run')).toBeInTheDocument()
    const health = document.querySelector('.health')!
    expect(health.textContent).toMatch(/Last run.*Succeeded/)
    expect(health.textContent).not.toMatch(/of the last/)
  })

  it('names the source and destination connections, as the pipeline gives them', async () => {
    stub()
    renderPage()
    await waitFor(() => expect(screen.getByText(/pg-src/)).toBeInTheDocument())
    expect(screen.getByText(/pg-dst/)).toBeInTheDocument()
  })

  it('links the source and destination to their connections', async () => {
    stub()
    renderPage()
    expect(await screen.findByRole('link', { name: 'pg-src' })).toHaveAttribute(
      'href',
      '/connections/s1/edit',
    )
    expect(screen.getByRole('link', { name: 'pg-dst' })).toHaveAttribute('href', '/connections/d1/edit')
  })

  it("doesn't link a connection the user may not use, whose edit page would refuse a save", async () => {
    stub()
    vi.mocked(api.listConnections).mockResolvedValue([
      { id: 's1', name: 'pg-src', roles: ['source'], connector: 'postgres', config: {}, usable: false },
      { id: 'd1', name: 'pg-dst', roles: ['destination'], connector: 'postgres', config: {}, usable: true },
    ] as Connection[])
    renderPage()
    expect(await screen.findByRole('link', { name: 'pg-dst' })).toHaveAttribute(
      'href',
      '/connections/d1/edit',
    )
    expect(screen.getByText('pg-src').closest('a')).toBeNull()
  })

  it('heads the page with the shared breadcrumb', async () => {
    stub()
    renderPage()
    await waitFor(() => expect(screen.getByText('Demo')).toBeInTheDocument())
    expect(screen.getByRole('heading', { level: 1 }).textContent).toBe('Pipelines/Demo')
  })

  it('requests only this pipeline runs, paged', async () => {
    const pr = stub()
    renderPage()
    await waitFor(() =>
      expect(pr).toHaveBeenCalledWith('p1', expect.objectContaining({ limit: 15, offset: 0 })),
    )
  })

  it('shows the run history', async () => {
    stub()
    renderPage()
    await waitFor(() => expect(screen.getByText('Succeeded')).toBeInTheDocument())
  })

  it('surfaces a failure to load the pipeline', async () => {
    vi.spyOn(api, 'getPipeline').mockRejectedValue(new Error('no such pipeline'))
    vi.spyOn(api, 'pipelineRuns').mockResolvedValue({ items: [], total: 0 })
    vi.spyOn(api, 'listConnections').mockResolvedValue([])
    vi.spyOn(api, 'catalogOptions').mockResolvedValue(options)
    renderPage()
    await waitFor(() => expect(screen.getByText(/no such pipeline/)).toBeInTheDocument())
  })

  it('offers the pipeline actions', async () => {
    stub()
    renderPage()
    // On its own page the two main actions carry their names; the rest are icon buttons.
    await waitFor(() => expect(screen.getByRole('button', { name: 'Run now' })).toBeInTheDocument())
    expect(screen.getByRole('link', { name: 'Edit' })).toBeInTheDocument()
    expect(screen.getByLabelText('Delete Demo')).toBeInTheDocument()
  })

  it('ignores a slow runs page the user has already left', async () => {
    stub({ total: 100 })
    let releasePage2: (v: { items: Run[]; total: number }) => void = () => {}
    vi.spyOn(api, 'pipelineRuns').mockImplementation((_id, p) => {
      if (isChartRequest(p)) return Promise.resolve({ items: [], total: 0 })
      const page = (p?.offset ?? 0) / 15 + 1
      if (page === 2) return new Promise((resolve) => (releasePage2 = resolve))
      return Promise.resolve({
        items: [{ ...run, id: `r${page}`, records_extracted: page * 100 }],
        total: 100,
      })
    })
    renderPage()
    await screen.findByText('100')
    fireEvent.click(screen.getByText('Next'))
    fireEvent.click(screen.getByText('Next'))
    await screen.findByText('300')
    await act(async () => releasePage2({ items: [{ ...run, id: 'r2', records_extracted: 200 }], total: 100 }))
    expect(screen.getByText('300')).toBeInTheDocument()
    expect(screen.queryByText('200')).toBeNull()
  })

  it('keeps the runs on screen, marked as being read again, while another page is answered', async () => {
    stub({ total: 100 })
    let releasePage2: (v: { items: Run[]; total: number }) => void = () => {}
    vi.spyOn(api, 'pipelineRuns').mockImplementation((_id, p) => {
      if (isChartRequest(p)) return Promise.resolve({ items: [], total: 0 })
      if (p?.offset === 15) return new Promise((resolve) => (releasePage2 = resolve))
      return Promise.resolve({ items: [{ ...run, records_extracted: 100 }], total: 100 })
    })
    renderPage()
    const table = (await screen.findByText('100')).closest('table')!
    expect(table).not.toHaveAttribute('aria-busy')

    fireEvent.click(screen.getByText('Next'))
    await waitFor(() => expect(table).toHaveAttribute('aria-busy', 'true'))
    expect(screen.getByText('100')).toBeInTheDocument()
    expect(screen.getByText('Updating…')).toBeInTheDocument()

    await act(async () => releasePage2({ items: [{ ...run, id: 'r2', records_extracted: 200 }], total: 100 }))
    await screen.findByText('200')
    expect(table).not.toHaveAttribute('aria-busy')
    expect(screen.queryByText('Updating…')).not.toBeInTheDocument()
  })
})

describe('PipelineDetail loading', () => {
  // L-29: `load` was a dependency of the effect that also fetched connections and the
  // catalog, so every page or filter change refetched all four; and an error was never
  // cleared once a later request succeeded.
  it('fetches only the runs again when the page changes', async () => {
    const pr = stub({ total: 25 })
    const pageCalls = () => pr.mock.calls.filter(([, p]) => p?.limit === 15).length
    renderPage()
    // The pager renders once the pipeline has loaded and is enabled once the total is in.
    const next = await screen.findByText('Next')
    await waitFor(() => expect(next).toBeEnabled())
    expect(pageCalls()).toBe(1)
    const healthCalls = pr.mock.calls.length - pageCalls()
    fireEvent.click(next)
    await waitFor(() => expect(pageCalls()).toBe(2))
    expect(pr.mock.calls.length - pageCalls()).toBe(healthCalls)
    expect(api.getPipeline).toHaveBeenCalledTimes(1)
    expect(api.listConnections).toHaveBeenCalledTimes(1)
    expect(api.catalogOptions).toHaveBeenCalledTimes(1)
  })

  it('clears a runs error once the runs load', async () => {
    const pr = stub({ total: 25 })
    let failPage = true
    pr.mockImplementation(async (_id, p) => {
      if (p?.limit === 15 && failPage) throw new Error('gateway timeout')
      return { items: [run], total: 25 }
    })
    renderPage()
    expect(await screen.findByText(/gateway timeout/)).toBeInTheDocument()
    failPage = false
    fireEvent.click(screen.getByLabelText('Filter by status'))
    await waitFor(() => expect(document.querySelectorAll('[role=option]').length).toBeGreaterThan(1))
    const failed = [...document.querySelectorAll<HTMLElement>('[role=option]')].find(
      (o) => o.textContent?.includes('FAILED') || o.textContent?.includes('Failed'),
    )
    fireEvent.click(failed as HTMLElement)
    await waitFor(() => expect(screen.queryByText(/gateway timeout/)).toBeNull())
  })
})

describe('PipelineDetail follows a run in flight', () => {
  const tick = (ms: number) =>
    act(async () => {
      await vi.advanceTimersByTimeAsync(ms)
    })
  beforeEach(() => {
    vi.useFakeTimers({ shouldAdvanceTime: true })
  })
  afterEach(() => {
    vi.useRealTimers()
  })

  it('refreshes the runs while one is in flight, and stops once it finishes', async () => {
    stub()
    const running = { items: [{ ...run, status: 'RUNNING', completed_at: null } as Run], total: 1 }
    const tableCalls = { n: 0 }
    const runs = vi.spyOn(api, 'pipelineRuns').mockImplementation(async (_id, p) => {
      if (isChartRequest(p)) return { items: [], total: 0 }
      return ++tableCalls.n <= 2 ? running : { items: [run], total: 1 }
    })
    renderPage()
    await waitFor(() => expect(screen.getAllByRole('progressbar').length).toBeGreaterThan(0))

    await tick(3000)
    await waitFor(() => expect(screen.queryByRole('progressbar')).toBeNull())

    const calls = runs.mock.calls.length
    await tick(15000)
    expect(runs.mock.calls.length).toBe(calls)
  })
})

describe('PipelineDetail route', () => {
  // The route is said once, at the top: each end's connection, then its schema and table. It
  // was the connection names around a stream tag here, with the schema and table repeated as
  // "Reads from" and "Writes to" rows below.
  it('names each end by connection, schema and table', async () => {
    stub({
      pipeline: {
        ...pipeline,
        reads_from: { namespace: 'sales', table: 'orders' },
        writes_to: { namespace: 'warehouse', table: 'orders_copy' },
      },
    })
    renderPage()

    expect(await screen.findByText('sales.orders')).toBeInTheDocument()
    const ends = [...document.querySelectorAll('.spec .route-end')].map((e) => e.textContent)
    expect(ends).toHaveLength(2)
    expect(ends[0]).toMatch(/·sales\.orders$/)
    expect(ends[1]).toMatch(/·warehouse\.orders_copy$/)
    const keys = [...document.querySelectorAll('dl.kv dt')].map((d) => d.textContent)
    expect(keys).not.toContain('Reads from')
    expect(keys).not.toContain('Writes to')
  })

  it('falls back to the stream, and to the bare connection, when the server did not say', async () => {
    stub({ pipeline: { ...pipeline, reads_from: undefined, writes_to: undefined } })
    renderPage()

    await screen.findByText('Schedule')
    const places = [...document.querySelectorAll('.spec .place')].map((e) => e.textContent)
    expect(places).toEqual([pipeline.stream])
  })

  it('shows the status under the title, not among the actions', async () => {
    stub({ pipeline })
    renderPage()

    const status = await screen.findByText('Active')
    expect(status.closest('.titles')).not.toBeNull()
    expect(status.closest('.row-actions')).toBeNull()
  })
})

describe('PipelineDetail next run', () => {
  const tick = (ms: number) =>
    act(async () => {
      await vi.advanceTimersByTimeAsync(ms)
    })
  const inSeconds = (n: number) => new Date(Date.now() + n * 1000).toISOString()

  beforeEach(() => {
    vi.useFakeTimers({ shouldAdvanceTime: true })
  })
  afterEach(() => {
    vi.useRealTimers()
  })

  it('shows when the pipeline runs next', async () => {
    stub({
      pipeline: { ...pipeline, next_run: { at: inSeconds(12 * 60 + 30), attempt: 1, kind: 'scheduled' } },
    })
    renderPage()

    expect(await screen.findByText('Next run')).toBeInTheDocument()
    const next = screen.getByText('in 12m').closest('dd')!
    // The exact time shows beside the countdown, not in a title.
    expect(next).not.toHaveAttribute('title')
    expect(next.querySelector('.muted')?.textContent).toMatch(/\d:\d\d/)
  })

  it('leaves the row out when nothing is planned', async () => {
    stub({ pipeline: { ...pipeline, next_run: null } })
    renderPage()

    await screen.findByText('Schedule')
    expect(screen.queryByText('Next run')).toBeNull()
  })

  it('keeps counting down while the page is open', async () => {
    stub({
      pipeline: { ...pipeline, next_run: { at: inSeconds(2 * 60 + 30), attempt: 1, kind: 'scheduled' } },
    })
    renderPage()
    await screen.findByText('in 2m')

    await tick(3 * 60 * 1000)

    expect(screen.getByText('due now')).toBeInTheDocument()
  })

  it('looks for the run the scheduler queues once the time has come, and stops when it has', async () => {
    const due = { ...pipeline, next_run: { at: inSeconds(-10), attempt: 1, kind: 'scheduled' as const } }
    stub({ pipeline: due })
    const get = vi
      .spyOn(api, 'getPipeline')
      .mockResolvedValueOnce(due)
      .mockResolvedValueOnce(due)
      .mockResolvedValue({
        ...pipeline,
        next_run: { at: inSeconds(900), attempt: 1, kind: 'scheduled' },
      } as Pipeline)
    renderPage()
    await screen.findByText('due now')

    await tick(3000)
    await tick(3000)
    await screen.findByText('in 15m')

    const calls = get.mock.calls.length
    await tick(15000)
    expect(get.mock.calls.length).toBe(calls)
  })
})

describe('PipelineDetail totals and charts', () => {
  it("shows the pipeline's totals in the details card, added up by the server", async () => {
    stub({
      stats: {
        succeeded_runs: 12,
        records_read: 48200,
        records_inserted: 310,
        records_updated: 47800,
        records_deleted: 90,
        counted_since: null,
        changes_counted_since: '2026-10-01T10:00:00Z',
      },
    })
    renderPage()
    const totals = await screen.findByLabelText('Totals')
    expect(totals.closest('.detail-card')).not.toBeNull()
    const cells = [...totals.querySelectorAll('.cell')].map((c) => [
      c.querySelector('.k')?.textContent,
      c.querySelector('.n')?.textContent,
    ])
    expect(cells).toEqual([
      ['Records read', '48,200'],
      ['Inserted', '310'],
      ['Updated', '47,800'],
      ['Deleted', '90'],
    ])
    expect(totals.querySelector('.cell .sub')?.textContent).toBe('12 successful runs')
    expect(totals.querySelectorAll('.cell')[1].querySelector('.sub')?.textContent).toMatch(/^since /)
  })

  it('says the change counts are not recorded yet for a pipeline whose runs predate them', async () => {
    stub({ stats: { ...noStats, succeeded_runs: 3, records_read: 30 } })
    renderPage()
    const totals = await screen.findByLabelText('Totals')
    expect(totals.querySelectorAll('.cell')[1].querySelector('.sub')?.textContent).toBe('not recorded yet')
  })

  it('charts the last successful runs in the charts view', async () => {
    stub({ chartRuns: [run, { ...run, id: 'r0' }] })
    renderPage('/?view=charts')
    expect(await screen.findByText('Last 2 successful runs')).toBeInTheDocument()
    // Loaded on demand, so it arrives after the label.
    expect(await screen.findByRole('heading', { level: 2, name: 'Rows per run' })).toBeInTheDocument()
    expect(screen.getByRole('heading', { level: 2, name: 'Timing' })).toBeInTheDocument()
    expect(api.pipelineRuns).toHaveBeenCalledWith('p1', { status: ['SUCCEEDED'], limit: 30 })
    expect(api.pipelineRuns).toHaveBeenCalledWith('p1', {
      status: ['SUCCEEDED'],
      limit: 50,
      minRows: 1,
      minSeconds: 5,
    })
  })

  it('reads the charted runs and the trend runs again from the charts Refresh, and nothing else', async () => {
    stub({ chartRuns: [run, { ...run, id: 'r0' }] })
    renderPage('/?view=charts')
    await screen.findByText('Last 2 successful runs')
    const asked = vi.mocked(api.pipelineRuns).mock.calls.length
    const pipelines = vi.mocked(api.getPipeline).mock.calls.length

    fireEvent.click(screen.getByRole('button', { name: 'Refresh charts' }))

    await waitFor(() => expect(vi.mocked(api.pipelineRuns).mock.calls).toHaveLength(asked + 2))
    const again = vi
      .mocked(api.pipelineRuns)
      .mock.calls.slice(asked)
      .map((c) => c[1])
    expect(again).toContainEqual({ status: ['SUCCEEDED'], limit: 30 })
    expect(again).toContainEqual({ status: ['SUCCEEDED'], limit: 50, minRows: 1, minSeconds: 5 })
    expect(api.getPipeline).toHaveBeenCalledTimes(pipelines)
    await waitFor(() => expect(screen.getByRole('button', { name: 'Refresh charts' })).toBeEnabled())
  })

  it('holds the charts place, heading and every card, until their runs answer', async () => {
    // The pipeline and the run history have answered; the charts' own request has not.
    const pending = new Promise<{ items: Run[]; total: number }>(() => {})
    stub()
    vi.spyOn(api, 'pipelineRuns').mockImplementation((_id, p) =>
      isChartRequest(p) ? pending : Promise.resolve({ items: [run], total: 1 }),
    )
    renderPage('/?view=charts')
    await screen.findByLabelText('Totals')
    expect(screen.getByRole('heading', { level: 2, name: 'Loading charts…' })).toBeInTheDocument()
    expect(document.querySelectorAll('.chart-card .sk-plot')).toHaveLength(3)
    // Bars only: no chart title is named before there is a chart.
    expect(screen.queryByRole('heading', { name: 'Rows per run' })).toBeNull()
  })

  it('keeps the focus on the View choice as each view brings a toolbar of its own', async () => {
    stub({ chartRuns: [run, { ...run, id: 'r0' }] })
    renderPage()
    const charts = await screen.findByRole('radio', { name: 'Charts' })
    charts.focus()
    fireEvent.click(charts)
    await screen.findByRole('heading', { level: 2, name: 'Last 2 successful runs' })
    // The radio focused before is gone with the run history's toolbar: the new one has the focus,
    // so the arrow keys go on to the next view.
    expect(charts).not.toBeInTheDocument()
    expect(screen.getByRole('radio', { name: 'Charts' })).toHaveFocus()

    fireEvent.click(screen.getByRole('radio', { name: 'Schema' }))
    await screen.findByRole('heading', { level: 2, name: 'Schema history' })
    expect(screen.getByRole('radio', { name: 'Schema' })).toHaveFocus()
  })

  it('shows the run history unless the address asks for the charts, and switches between them', async () => {
    stub({ chartRuns: [run, { ...run, id: 'r0' }] })
    renderPage()
    // The page's own heading: the skeleton before it has one of the same name and no View.
    const charts = await screen.findByRole('radio', { name: 'Charts' })
    expect(screen.getByRole('heading', { level: 2, name: 'Run history' })).toBeInTheDocument()
    expect(screen.queryByText('Last 2 successful runs')).toBeNull()

    fireEvent.click(charts)

    expect(
      await screen.findByRole('heading', { level: 2, name: 'Last 2 successful runs' }),
    ).toBeInTheDocument()
    expect(screen.queryByRole('heading', { name: 'Run history' })).toBeNull()
    expect(await screen.findByRole('heading', { level: 2, name: 'Throughput' })).toBeInTheDocument()
  })

  it("says above either view when the latest run was far under the pipeline's trend", async () => {
    // Five runs of 9,000 rows in 90 seconds, then one that took 15 minutes.
    const at = (hour: number, seconds: number) =>
      new Date(Date.UTC(2026, 9, 1, hour, 0, seconds)).toISOString()
    const hourly = (hour: number, worked: number): Run => ({
      ...run,
      id: `h${hour}`,
      queued_at: at(hour, 0),
      started_at: at(hour, 10),
      staged_at: at(hour, 40),
      completed_at: at(hour, 10 + worked),
      records_extracted: 9000,
    })
    stub({ chartRuns: [hourly(5, 900), ...[4, 3, 2, 1, 0].map((h) => hourly(h, 90))] })
    renderPage()

    const notice = (await screen.findByText('Throughput anomaly')).closest('.notice') as HTMLElement
    expect(notice).toHaveTextContent(
      "The last successful run moved 10 rows per second, 90% below this pipeline's trend of 100. Most of the extra time went to the merge.",
    )
  })

  it('takes the trend from rated runs older than the runs charted', async () => {
    // The runs charted: one that took 15 minutes, after runs that read nothing. The five rated
    // runs it is compared with are older than every run charted.
    const at = (hour: number, seconds: number) =>
      new Date(Date.UTC(2026, 9, 1, hour, 0, seconds)).toISOString()
    const hourly = (hour: number, worked: number, rows = 9000): Run => ({
      ...run,
      id: `h${hour}`,
      queued_at: at(hour, 0),
      started_at: at(hour, 10),
      staged_at: at(hour, 40),
      completed_at: at(hour, 10 + worked),
      records_extracted: rows,
    })
    const slow = hourly(9, 900)
    stub({
      chartRuns: [slow, ...[8, 7, 6, 5].map((h) => hourly(h, 90, 0))],
      ratedRuns: [slow, ...[4, 3, 2, 1, 0].map((h) => hourly(h, 90))],
    })
    renderPage()

    const notice = (await screen.findByText('Throughput anomaly')).closest('.notice') as HTMLElement
    expect(notice).toHaveTextContent("90% below this pipeline's trend of 100.")
  })

  it('charts the runs without a trend from further back when the rated runs fail to load', async () => {
    stub({ chartRuns: [run, { ...run, id: 'r0' }] })
    vi.spyOn(api, 'pipelineRuns').mockImplementation((_id, p) =>
      isRatedRequest(p)
        ? Promise.reject(new Error('boom'))
        : Promise.resolve({ items: [run, { ...run, id: 'r0' }], total: 2 }),
    )
    renderPage('/?view=charts')
    expect(await screen.findByText('Could not load the throughput trend: boom')).toBeInTheDocument()
    expect(await screen.findByRole('heading', { level: 2, name: 'Throughput' })).toBeInTheDocument()
  })

  it('holds nothing for the charts after their request failed', async () => {
    stub()
    vi.spyOn(api, 'pipelineRuns').mockImplementation((_id, p) =>
      isChartRequest(p) ? Promise.reject(new Error('boom')) : Promise.resolve({ items: [run], total: 1 }),
    )
    renderPage('/?view=charts')
    await screen.findByLabelText('Totals')
    await screen.findByText(/the charts/)
    expect(document.querySelectorAll('.chart-card')).toHaveLength(0)
  })

  it('shows no charts before the pipeline has a successful run', async () => {
    stub()
    renderPage('/?view=charts')
    await screen.findByLabelText('Totals')
    expect(screen.queryByText(/^Last \d+ successful runs$/)).toBeNull()
    expect(screen.queryByRole('heading', { name: 'Rows per run' })).toBeNull()
  })

  it('offers a restart only where a run keeps a position, and shows one pending', async () => {
    stub()
    const { unmount } = renderPage()
    await screen.findByText('pg-src')
    expect(screen.queryByRole('button', { name: 'Restart Demo from…' })).toBeNull()
    unmount()
    stub({
      pipeline: {
        ...pipeline,
        read_strategy: 'INCREMENTAL',
        delete_strategy: 'IGNORE',
        read_config: { cursor_column: 'updated_at' },
        restart: { from: 'start', set_at: '2026-10-24T10:00:00Z' },
      } as Pipeline,
    })
    renderPage()
    expect(await screen.findByRole('button', { name: 'Restart Demo from…' })).toBeInTheDocument()
    expect(screen.getByRole('status')).toHaveTextContent('starts from the beginning')
  })
})

describe('PipelineDetail schema history', () => {
  const RUN = '0b6f1c1e-6d0a-4f0e-9f43-2d6a8a1c7e11'
  const event = {
    id: 'e1',
    changed_at: '2026-12-08T02:30:00Z',
    run_id: RUN,
    changes: [{ column: 'email', change: 'added' as const, to: 'text' }],
  }

  it("lists what runs changed under the Schema view, and opens a change's run alone in the run history", async () => {
    const runs = stub()
    vi.spyOn(api, 'pipelineSchemaChanges').mockResolvedValue({ items: [event], total: 1 })
    const one = vi.spyOn(api, 'getRun').mockResolvedValue({
      ...run,
      id: RUN,
      pipeline_id: pipeline.id,
      schema_changes: event.changes,
    })
    renderPage('/?view=schema')
    expect(await screen.findByRole('heading', { name: 'Schema history' })).toBeInTheDocument()

    fireEvent.click(await screen.findByRole('button', { name: 'View run' }))

    expect(await screen.findByRole('heading', { name: 'Run history' })).toBeInTheDocument()
    await waitFor(() => expect(one).toHaveBeenCalledWith(RUN))
    // Opened, and alone: the filters give way to the way back.
    expect(await screen.findByText('Schema changes')).toBeInTheDocument()
    expect(screen.getByText('Showing one run')).toBeInTheDocument()
    runs.mockClear()
    fireEvent.click(screen.getByRole('button', { name: 'Show all runs' }))
    await waitFor(() => expect(runs).toHaveBeenCalled())
    expect(screen.queryByText('Showing one run')).toBeNull()
  })

  it('shows no run of another pipeline', async () => {
    stub()
    vi.spyOn(api, 'getRun').mockResolvedValue({ ...run, id: RUN, pipeline_id: 'another' })
    renderPage(`/?run=${RUN}`)
    expect(await screen.findByText('No runs match these filters')).toBeInTheDocument()
  })

  it('shows every run again, whatever filter the address still held', async () => {
    const runs = stub()
    vi.spyOn(api, 'getRun').mockResolvedValue({ ...run, id: RUN, pipeline_id: pipeline.id })
    renderPage(`/?run=${RUN}&status=FAILED&from=2026-12-01`)
    fireEvent.click(await screen.findByRole('button', { name: 'Show all runs' }))
    await waitFor(() => expect(screen.queryByText('Showing one run')).toBeNull())
    const table = runs.mock.calls
      .map(([, p]) => p)
      .filter((p) => !isChartRequest(p) && !isRatedRequest(p) && p?.offset !== undefined)
    expect(table.at(-1)).toMatchObject({ status: undefined, queuedAfter: undefined })
  })

  it('opens the run of an id typed in capitals', async () => {
    stub()
    const one = vi.spyOn(api, 'getRun').mockResolvedValue({
      ...run,
      id: RUN,
      pipeline_id: pipeline.id,
      schema_changes: event.changes,
    })
    renderPage(`/?run=${RUN.toUpperCase()}`)
    expect(await screen.findByText('Schema changes')).toBeInTheDocument()
    expect(one).toHaveBeenCalledWith(RUN)
  })

  it('takes only an id for a run', async () => {
    stub()
    const one = vi.spyOn(api, 'getRun').mockResolvedValue({ ...run, id: RUN, pipeline_id: 'another' })
    renderPage(`/?run=${RUN}`)
    await screen.findByText('No runs match these filters')
    cleanup()
    one.mockClear()
    renderPage('/?run=1e22')
    await screen.findByRole('heading', { name: 'Run history' })
    expect(one).not.toHaveBeenCalled()
  })
})

describe('PipelineDetail schema evolution', () => {
  it('shows the type-change policy and the columns no longer in the source', async () => {
    stub({ pipeline: { ...pipeline, type_change: 'REBUILD', columns_not_in_source: ['legacy', 'old_code'] } })
    renderPage()
    await waitFor(() => expect(screen.getByText('Type changes')).toBeInTheDocument())
    expect(screen.getByText('Rebuild')).toHaveClass('tag', 'tone-violet')
    expect(screen.getByRole('note')).toHaveTextContent(
      'No longer in the source: legacy, old_code. Kept in the destination, empty in new rows.',
    )
  })

  it('names the lineage columns written, and those its table keeps that it no longer writes', async () => {
    // #451: a column turned off is kept, never dropped; so is _deleted_at after soft deletes (#450).
    stub({ pipeline: { ...pipeline, lineage_columns: ['run_id'], columns_not_written: ['_first_seen_at'] } })
    renderPage()
    await waitFor(() => expect(screen.getByText('Lineage columns')).toBeInTheDocument())
    expect(screen.getByText('Lineage columns').nextElementSibling).toHaveTextContent('_run_id')
    // #517: a tag, as the key's and the cursor's columns are.
    expect(screen.getByText('_run_id')).toHaveClass('tag', 'fit')
    expect(screen.getByRole('note')).toHaveTextContent(
      "No longer written: _first_seen_at. Ferryman's own column is kept in the destination, empty in new rows.",
    )
  })

  it('says nothing about missing columns when there are none', async () => {
    stub({ pipeline: { ...pipeline, type_change: 'STOP', columns_not_in_source: [] } })
    renderPage()
    await waitFor(() => expect(screen.getByText('Stop')).toBeInTheDocument())
    expect(screen.queryByText(/No longer in the source/)).toBeNull()
  })
})

describe('PipelineDetail data loss', () => {
  const loss = {
    column: 'at',
    kind: 'FRACTION_CUT' as const,
    from: 'timestamp(7) without time zone',
    to: 'timestamp without time zone',
    key: false,
  }

  it('asks for what the latest run found to be accepted, and sends exactly that', async () => {
    stub({ pipeline: { ...pipeline, data_loss_unacknowledged: [loss] } })
    const accept = vi
      .spyOn(api, 'acknowledgeDataLoss')
      .mockResolvedValue({ ...pipeline, data_loss_unacknowledged: [] })
    renderPage()
    const button = await screen.findByRole('button', { name: 'Accept data loss' })
    expect(screen.getByText('1 column would lose data at the destination')).toBeInTheDocument()
    expect(screen.getByRole('cell', { name: 'seconds past 6 digits cut' })).toBeInTheDocument()
    fireEvent.click(button)
    await waitFor(() => expect(accept).toHaveBeenCalledWith('p1', [loss]))
  })

  it('shows who accepted a loss, and offers nothing to whoever may not edit the pipeline', async () => {
    signInAs(['pipelines:view', 'runs:view'])
    stub({
      pipeline: {
        ...pipeline,
        data_loss_unacknowledged: [loss],
        data_loss_acknowledged: [
          { ...loss, column: 'n', kind: 'NUMERIC_ROUNDED', by: 'a@b.com', at: '2026-11-19T00:00:00Z' },
        ],
      },
    })
    renderPage()
    expect(await screen.findByText('Data loss accepted')).toBeInTheDocument()
    expect(screen.getByText(/rounded, by a@b\.com/)).toBeInTheDocument()
    expect(screen.getByText(/1 column would lose data/)).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'Accept data loss' })).not.toBeInTheDocument()
  })

  // #580: the page says the key is one nobody could check, and who took that on.
  it('says a key was accepted unverified, by whom, and nothing for a key that needed no one', async () => {
    stub({
      pipeline: {
        ...pipeline,
        unverified_key: {
          kind: 'REPLACES_SOURCE_KEY',
          columns: ['id'],
          by: 'ada@example.com',
          at: '2026-12-01T10:00:00Z',
        },
      },
    })
    const { unmount } = renderPage()
    expect(await screen.findByText('Key not verified')).toBeInTheDocument()
    expect(
      screen.getByText(/Used in place of the table's declared key: rows that share it are merged/),
    ).toHaveTextContent('Accepted by ada@example.com')
    unmount()

    stub({ pipeline })
    renderPage()
    expect(await screen.findByText('Primary key')).toBeInTheDocument()
    expect(screen.queryByText('Key not verified')).not.toBeInTheDocument()
  })
})
