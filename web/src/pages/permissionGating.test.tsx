import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { MemoryRouter } from 'react-router-dom'
import Connections from './Connections'
import Overview from './Overview'
import PipelineDetail from './PipelineDetail'
import Pipelines from './Pipelines'
import Runs from './Runs'
import PipelineActions from '../components/PipelineActions'
import { api, type Connection, type Pipeline, type Run, type RunCounts } from '../api/client'
import { ToastProvider } from '../toast/ToastContext'
import { signInAs } from '../test/signIn'

// What a user may do decides which controls are on screen. The API refuses the calls
// regardless; these check the SPA doesn't offer a button that can only fail.

afterEach(() => vi.restoreAllMocks())

vi.mock('react-router-dom', async (orig) => {
  const actual = await orig<typeof import('react-router-dom')>()
  return { ...actual, useNavigate: () => vi.fn(), useParams: () => ({ id: 'p1' }) }
})

const pipeline = {
  id: 'p1',
  name: 'Demo',
  description: null,
  source_connection_id: 's1',
  destination_connection_id: 'd1',
  source_connection_name: 'src',
  destination_connection_name: 'dst',
  stream: 'orders',
  read_strategy: 'FULL_LOAD',
  write_mode: 'MERGE',
  delete_strategy: 'IGNORE',
  primary_key_columns: ['id'],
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

const connection: Connection = {
  id: 'c1',
  name: 'localhost',
  roles: ['source'],
  connector: 'postgres',
  database_key: 'c1',
  access_teams: null,
  cloud_credential: null,
  usable: true,
  config: { host: 'db', schema: 'src' },
  server: 'db',
  namespace: 'src',
}

const runningRun = {
  id: 'r1',
  pipeline_id: 'p1',
  pipeline_name: 'Demo',
  status: 'RUNNING',
  attempt: 1,
  worker_id: 'w1',
  queued_at: '2026-08-08T10:00:00Z',
  started_at: '2026-08-08T10:00:05Z',
  staged_at: null,
  completed_at: null,
  records_extracted: 0,
  records_written: 0,
  records_skipped: 0,
  records_inserted: null,
  records_updated: null,
  records_deleted: null,
  error_message: null,
  checkpoint_data: null,
} as Run

const inShell = (ui: React.ReactNode) =>
  render(
    <MemoryRouter>
      <ToastProvider>{ui}</ToastProvider>
    </MemoryRouter>,
  )

const stubPipelineApis = () => {
  vi.spyOn(api, 'listPipelines').mockResolvedValue([pipeline])
  vi.spyOn(api, 'getPipeline').mockResolvedValue(pipeline)
  vi.spyOn(api, 'listConnections').mockResolvedValue([
    { ...connection, id: 's1', name: 'src' },
    { ...connection, id: 'd1', name: 'dst', roles: ['destination'] },
  ])
  vi.spyOn(api, 'pipelineRuns').mockResolvedValue({ items: [], total: 0 })
  vi.spyOn(api, 'listRuns').mockResolvedValue({ items: [], total: 0 })
  vi.spyOn(api, 'catalogOptions').mockResolvedValue({
    read_strategies: [],
    write_modes: [],
    delete_strategies: [],
    type_change_policies: [],
    schedule_types: [],
    run_statuses: [],
    constraints: {},
  } as never)
}

describe('pipeline row actions', () => {
  const labels = () => screen.queryAllByRole('button').map((b) => b.getAttribute('aria-label') ?? '')

  it('offer a member run, pause and disable, and no delete', () => {
    signInAs('MEMBER')
    inShell(<PipelineActions pipeline={pipeline} onChanged={() => {}} />)
    expect(screen.getByLabelText('Run Demo now')).toBeInTheDocument()
    expect(screen.getByLabelText('Pause schedule for Demo')).toBeInTheDocument()
    expect(screen.getByLabelText('Disable Demo')).toBeInTheDocument()
    expect(screen.queryByLabelText('Delete Demo')).toBeNull()
  })

  it('offer an admin all of them', () => {
    signInAs('ADMIN')
    inShell(<PipelineActions pipeline={pipeline} onChanged={() => {}} />)
    expect(screen.getByLabelText('Run Demo now')).toBeInTheDocument()
    expect(screen.getByLabelText('Delete Demo')).toBeInTheDocument()
  })

  it('offer a viewer nothing', () => {
    signInAs(['pipelines:view', 'runs:view'])
    inShell(<PipelineActions pipeline={pipeline} onChanged={() => {}} />)
    expect(labels()).toEqual([])
  })

  it('offer only delete to someone who may delete but not operate', () => {
    signInAs(['pipelines:view', 'pipelines:delete'])
    inShell(<PipelineActions pipeline={pipeline} onChanged={() => {}} />)
    expect(labels()).toEqual(['Delete Demo'])
  })
})

describe('Pipelines page', () => {
  it('offers New pipeline to someone who may create one', async () => {
    signInAs('MEMBER')
    stubPipelineApis()
    inShell(<Pipelines />)
    expect(screen.getByRole('link', { name: 'New pipeline' })).toBeInTheDocument()
    await screen.findByText('Demo')
  })

  it('does not to someone who may only view', async () => {
    signInAs(['pipelines:view', 'runs:view'])
    stubPipelineApis()
    inShell(<Pipelines />)
    await screen.findByText('Demo')
    expect(screen.queryByRole('link', { name: 'New pipeline' })).toBeNull()
  })
})

describe('Pipeline detail', () => {
  it('offers Edit only to someone who may update', async () => {
    signInAs('MEMBER')
    stubPipelineApis()
    inShell(<PipelineDetail />)
    expect(await screen.findByRole('link', { name: 'Edit' })).toBeInTheDocument()
  })

  it('hides Edit from a viewer', async () => {
    signInAs(['pipelines:view', 'runs:view'])
    stubPipelineApis()
    inShell(<PipelineDetail />)
    await screen.findAllByText('Demo')
    expect(screen.queryByRole('link', { name: 'Edit' })).toBeNull()
  })

  it('links the source and destination only to someone who may open a connection', async () => {
    signInAs('MEMBER')
    stubPipelineApis()
    inShell(<PipelineDetail />)
    await screen.findAllByText('Demo')
    await waitFor(() => expect(screen.getByText('src')).toBeInTheDocument())
    expect(screen.getByText('src').closest('a')).toBeNull()
    expect(screen.getByText('dst').closest('a')).toBeNull()
  })

  it('links them for someone who may update connections', async () => {
    signInAs('ADMIN')
    stubPipelineApis()
    inShell(<PipelineDetail />)
    await waitFor(() =>
      expect(screen.getByText('src').closest('a')).toHaveAttribute('href', '/connections/s1/edit'),
    )
  })
})

describe('Connections page', () => {
  const stub = () => {
    vi.spyOn(api, 'catalogConnectors').mockResolvedValue([])
    return vi.spyOn(api, 'listConnections').mockResolvedValue([connection])
  }

  it('offers an admin create, test, delete and edit', async () => {
    signInAs('ADMIN')
    stub()
    inShell(<Connections />)
    await screen.findByText('db')
    expect(screen.getByRole('link', { name: 'New connection' })).toBeInTheDocument()
    expect(screen.getByLabelText('Test localhost')).toBeInTheDocument()
    expect(screen.getByLabelText('Delete localhost')).toBeInTheDocument()
    expect(screen.getByRole('link', { name: 'localhost' })).toHaveAttribute('href', '/connections/c1/edit')
  })

  it('shows a member the list and nothing to change, test or open', async () => {
    signInAs('MEMBER')
    stub()
    inShell(<Connections />)
    await screen.findByText('db')
    expect(screen.getByText('localhost')).toBeInTheDocument()
    expect(screen.queryByRole('link', { name: 'New connection' })).toBeNull()
    expect(screen.queryByLabelText('Test localhost')).toBeNull()
    expect(screen.queryByLabelText('Delete localhost')).toBeNull()
    expect(screen.queryByRole('link', { name: 'localhost' })).toBeNull()
  })

  it('does not make a member row a way into the edit page', async () => {
    signInAs('MEMBER')
    stub()
    inShell(<Connections />)
    await screen.findByText('db')
    expect(document.querySelector('tr.clickable')).toBeNull()
  })
})

describe('Runs page', () => {
  const stubRuns = () => {
    stubPipelineApis()
    vi.spyOn(api, 'listRuns').mockResolvedValue({ items: [runningRun], total: 1 })
  }

  it('offers canceling an active run to someone who may operate pipelines', async () => {
    signInAs('MEMBER')
    stubRuns()
    inShell(<Runs />)
    await screen.findByText('Demo')
    fireEvent.click(document.querySelector('[aria-controls="run-r1"]') as HTMLElement)
    expect(screen.getByRole('button', { name: 'Cancel run' })).toBeInTheDocument()
  })

  it('does not to a viewer', async () => {
    signInAs(['pipelines:view', 'runs:view'])
    stubRuns()
    inShell(<Runs />)
    await screen.findByText('Demo')
    fireEvent.click(document.querySelector('[aria-controls="run-r1"]') as HTMLElement)
    expect(screen.queryByRole('button', { name: 'Cancel run' })).toBeNull()
  })
})

// The Overview's counts of its window: none in it, and the newest run of any time (none yet).
const counted = (latest: string | null): RunCounts => ({
  checked_at: '2026-08-08T10:07:00Z',
  window: '4h',
  since: '2026-08-08T06:15:00Z',
  bucket_seconds: 900,
  latest_run_at: latest,
  succeeded: 0,
  failed: 0,
  canceled: 0,
  active: 0,
  buckets: [],
})

describe('Overview first-run card', () => {
  const empty = () => {
    vi.spyOn(api, 'listConnections').mockResolvedValue([])
    vi.spyOn(api, 'listPipelines').mockResolvedValue([])
    vi.spyOn(api, 'listRuns').mockResolvedValue({ items: [], total: 0 })
    vi.spyOn(api, 'runCounts').mockResolvedValue(counted(null))
  }

  it('sends someone who may create connections to add one', async () => {
    signInAs('ADMIN')
    empty()
    inShell(<Overview />)
    expect(await screen.findByRole('link', { name: 'Add a connection' })).toBeInTheDocument()
  })

  it('tells a member to ask, rather than linking to a page they cannot use', async () => {
    signInAs('MEMBER')
    empty()
    inShell(<Overview />)
    await screen.findByText('Nothing to monitor yet')
    expect(screen.queryByRole('link', { name: 'Add a connection' })).toBeNull()
    expect(screen.getByText(/Ask an administrator to add one/)).toBeInTheDocument()
  })
})

// #138: a page fetched what its route's permission doesn't imply, so a role valid under IMPLIES
// saw "Couldn't load" banners and id prefixes where names belong.
describe('pages fetch only what the role may see', () => {
  const noLoadError = () => expect(screen.queryByText(/Couldn't load/)).toBeNull()

  it('names a pipeline detail page route without listing connections', async () => {
    signInAs(['pipelines:view', 'runs:view'])
    stubPipelineApis()
    inShell(<PipelineDetail />)
    expect(await screen.findByText('src')).toBeInTheDocument()
    expect(screen.getByText('dst')).toBeInTheDocument()
    expect(api.listConnections).not.toHaveBeenCalled()
    noLoadError()
  })

  it("names each run's pipeline, unlinked, without listing pipelines", async () => {
    signInAs(['runs:view'])
    stubPipelineApis()
    vi.spyOn(api, 'listRuns').mockResolvedValue({ items: [runningRun], total: 1 })
    inShell(<Runs />)
    expect(await screen.findByText('Demo')).toBeInTheDocument()
    expect(screen.queryByRole('link', { name: 'Demo' })).toBeNull()
    expect(screen.queryByLabelText('Filter by pipeline')).toBeNull()
    expect(api.listPipelines).not.toHaveBeenCalled()
    noLoadError()
  })

  it('shows a viewer of pipelines the overview without listing connections', async () => {
    signInAs(['pipelines:view', 'runs:view'])
    stubPipelineApis()
    vi.spyOn(api, 'runStats').mockResolvedValue({
      succeeded_runs: 0,
      records_read: 0,
      records_inserted: 0,
      records_updated: 0,
      records_deleted: 0,
      counted_since: null,
      changes_counted_since: null,
    })
    vi.spyOn(api, 'listRuns').mockResolvedValue({ items: [runningRun], total: 1 })
    vi.spyOn(api, 'runCounts').mockResolvedValue(counted('2026-08-08T10:00:00Z'))
    inShell(<Overview />)
    expect(await screen.findByText('Demo')).toBeInTheDocument()
    expect(api.listConnections).not.toHaveBeenCalled()
    noLoadError()
  })

  it('fetches nothing for a role with no runs to show, and says so', async () => {
    signInAs(['audit:view'])
    stubPipelineApis()
    const stats = vi.spyOn(api, 'runStats')
    const counts = vi.spyOn(api, 'runCounts')
    inShell(<Overview />)
    expect(await screen.findByText('Nothing to monitor here')).toBeInTheDocument()
    for (const call of [api.listRuns, stats, counts, api.listPipelines, api.listConnections])
      expect(call).not.toHaveBeenCalled()
    noLoadError()
  })
})
