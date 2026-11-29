import { fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { MemoryRouter } from 'react-router-dom'
import {
  api,
  type CatalogOptions,
  type Connection,
  type ConnectorCatalogEntry,
  type Job,
  type JobRun,
  type Pipeline,
} from '../api/client'
import { expectCardLabels } from '../test/cards'
import { signInAs } from '../test/signIn'
import { ToastProvider } from '../toast/ToastContext'
import JobDetail from './JobDetail'
import JobEdit from './JobEdit'
import JobNew from './JobNew'
import Jobs from './Jobs'

afterEach(() => vi.restoreAllMocks())
beforeEach(() => {
  signInAs('ADMIN')
  navigate.mockClear()
})

const navigate = vi.fn()
vi.mock('react-router-dom', async (orig) => {
  const actual = await orig<typeof import('react-router-dom')>()
  return { ...actual, useNavigate: () => navigate, useParams: () => ({ id: 'j1' }) }
})

const wrap = (ui: React.ReactElement) =>
  render(
    <MemoryRouter>
      <ToastProvider>{ui}</ToastProvider>
    </MemoryRouter>,
  )

const job = (over: Partial<Job> = {}): Job => ({
  id: 'j1',
  name: 'nightly',
  description: 'orders, then the view',
  schedule_type: 'FIXED_INTERVAL',
  schedule_config: { interval_seconds: 3600 },
  status: 'ACTIVE',
  steps: [
    { kind: 'PIPELINE', pipeline_id: 'p1', pipeline_name: 'orders', pipeline_status: 'ACTIVE' },
    {
      kind: 'SQL',
      name: 'refresh',
      connection_id: 'c1',
      connection_name: 'warehouse',
      statement: 'REFRESH MATERIALIZED VIEW daily',
      max_retries: 0,
      retry_delay_seconds: 60,
    },
  ],
  last_run: {
    id: 'r1',
    status: 'FAILED',
    queued_at: '2026-08-08T10:00:00Z',
    completed_at: '2026-08-08T10:01:00Z',
  },
  next_run_at: null,
  usable: true,
  ...over,
})

const jobRun = (over: Partial<JobRun> = {}): JobRun => ({
  id: 'r1',
  job_id: 'j1',
  job_name: 'nightly',
  status: 'FAILED',
  current_step: null,
  scheduled_for: null,
  queued_at: '2026-08-08T10:00:00Z',
  completed_at: '2026-08-08T10:01:00Z',
  error_message: 'Step 2 (refresh) failed after 1 attempt: relation "daily" does not exist',
  steps: [
    {
      kind: 'PIPELINE',
      pipeline_id: 'p1',
      pipeline_name: 'orders',
      status: 'SUCCEEDED',
      attempts: [
        {
          run_id: 'pr1',
          attempt: 1,
          status: 'SUCCEEDED',
          scheduled_for: null,
          queued_at: '2026-08-08T10:00:00Z',
          started_at: '2026-08-08T10:00:01Z',
          completed_at: '2026-08-08T10:00:31Z',
          error_message: null,
          rows_affected: null,
        },
      ],
    },
    {
      kind: 'SQL',
      name: 'refresh',
      connection_id: 'c1',
      connection_name: 'warehouse',
      statement: 'REFRESH MATERIALIZED VIEW daily',
      status: 'CONFIG_ERROR',
      attempts: [
        {
          run_id: null,
          attempt: 1,
          status: 'CONFIG_ERROR',
          scheduled_for: null,
          queued_at: '2026-08-08T10:00:32Z',
          started_at: '2026-08-08T10:00:33Z',
          completed_at: '2026-08-08T10:00:34Z',
          error_message: 'relation "daily" does not exist',
          rows_affected: null,
        },
      ],
    },
  ],
  ...over,
})

const options = {
  schedule_types: [
    { value: 'SLA_DRIVEN', description: 'sla' },
    { value: 'FIXED_INTERVAL', description: 'interval' },
    { value: 'TIME_OF_DAY', description: 'times' },
    { value: 'MANUAL', description: 'by hand' },
  ],
} as unknown as CatalogOptions

const pipeline = (id: string, name: string, over: Partial<Pipeline> = {}) =>
  ({ id, name, schedule_type: 'MANUAL', status: 'ACTIVE', usable: true, job: null, ...over }) as Pipeline

const connection = (id: string, name: string, over: Partial<Connection> = {}) =>
  ({
    id,
    name,
    roles: ['destination'],
    connector: 'postgres',
    usable: true,
    status: 'ACTIVE',
    ...over,
  }) as Connection

const catalog = [
  { name: 'postgres', display_name: 'PostgreSQL', role: 'destination', runs_sql: true },
  { name: 'azureblob', display_name: 'Azure Blob Storage', role: 'destination', runs_sql: false },
] as ConnectorCatalogEntry[]

function stubForm() {
  vi.spyOn(api, 'catalogOptions').mockResolvedValue(options)
  vi.spyOn(api, 'listPipelines').mockResolvedValue([
    pipeline('p1', 'orders'),
    pipeline('p2', 'customers'),
    pipeline('p3', 'hourly', { schedule_type: 'FIXED_INTERVAL' }),
    pipeline('p4', 'taken', { job: { id: 'j9', name: 'weekly' } }),
  ])
  vi.spyOn(api, 'listConnections').mockResolvedValue([
    connection('c1', 'warehouse'),
    connection('c2', 'lake', { connector: 'azureblob' }),
    connection('c3', 'app', { roles: ['source'] }),
  ])
  vi.spyOn(api, 'catalogConnectors').mockResolvedValue(catalog)
}

describe('Jobs list', () => {
  it('lists each job with its steps, schedule and last run', async () => {
    vi.spyOn(api, 'listJobs').mockResolvedValue([job()])
    const { container } = wrap(<Jobs />)
    const link = await screen.findByRole('link', { name: 'nightly' })
    expect(link).toHaveAttribute('href', '/jobs/j1')
    const row = link.closest('tr')!
    expect(row).toHaveTextContent('2: orders, refresh')
    expect(row).toHaveTextContent('every 1h')
    expect(row).toHaveTextContent('Failed')
    expectCardLabels(container.querySelector('table')!)
  })

  it('says so when there are none, and offers New job to whoever may create one', async () => {
    vi.spyOn(api, 'listJobs').mockResolvedValue([])
    wrap(<Jobs />)
    expect(await screen.findByText('No jobs yet')).toBeInTheDocument()
    expect(screen.getByRole('link', { name: 'New job' })).toHaveAttribute('href', '/jobs/new')
  })

  it('offers someone who can only see jobs no action', async () => {
    signInAs(['jobs:view', 'pipelines:view', 'runs:view'])
    vi.spyOn(api, 'listJobs').mockResolvedValue([job()])
    wrap(<Jobs />)
    await screen.findByRole('link', { name: 'nightly' })
    expect(screen.queryByRole('link', { name: 'New job' })).toBeNull()
    expect(screen.queryByRole('button', { name: 'Run nightly now' })).toBeNull()
    expect(screen.queryByRole('button', { name: 'Delete nightly' })).toBeNull()
  })

  it('lists a job through a connection the user may not use, with nothing to do to it', async () => {
    vi.spyOn(api, 'listJobs').mockResolvedValue([job({ usable: false })])
    wrap(<Jobs />)
    expect(await screen.findByText('Restricted')).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'Run nightly now' })).toBeNull()
  })

  it('runs a job now and reads the list again', async () => {
    const listJobs = vi.spyOn(api, 'listJobs').mockResolvedValue([job()])
    const trigger = vi.spyOn(api, 'triggerJobRun').mockResolvedValue(jobRun({ status: 'RUNNING' }))
    wrap(<Jobs />)
    fireEvent.click(await screen.findByRole('button', { name: 'Run nightly now' }))
    await waitFor(() => expect(trigger).toHaveBeenCalledWith('j1'))
    await waitFor(() => expect(listJobs).toHaveBeenCalledTimes(2))
  })

  it("keeps a refused run's reason on screen", async () => {
    vi.spyOn(api, 'listJobs').mockResolvedValue([job()])
    vi.spyOn(api, 'triggerJobRun').mockRejectedValue(new Error('A run of this job is already in progress'))
    wrap(<Jobs />)
    fireEvent.click(await screen.findByRole('button', { name: 'Run nightly now' }))
    expect(await screen.findByText(/already in progress/)).toBeInTheDocument()
  })

  it('pauses a schedule, and resumes a paused one', async () => {
    vi.spyOn(api, 'listJobs').mockResolvedValue([job({ status: 'PAUSED' })])
    const resume = vi.spyOn(api, 'resumeJob').mockResolvedValue(job())
    wrap(<Jobs />)
    expect(await screen.findByText('Paused')).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: 'Resume schedule for nightly' }))
    await waitFor(() => expect(resume).toHaveBeenCalledWith('j1'))
  })

  it('deletes only after a confirmation, and keeps a refusal in the dialog', async () => {
    vi.spyOn(api, 'listJobs').mockResolvedValue([job()])
    const remove = vi.spyOn(api, 'deleteJob').mockRejectedValue(new Error('a run of it is in progress'))
    wrap(<Jobs />)
    fireEvent.click(await screen.findByRole('button', { name: 'Delete nightly' }))
    expect(remove).not.toHaveBeenCalled()
    const dialog = screen.getByRole('dialog')
    fireEvent.click(within(dialog).getByRole('button', { name: 'Delete job' }))
    expect(await within(dialog).findByRole('alert')).toHaveTextContent('a run of it is in progress')
  })
})

describe("A job's page", () => {
  function stub(over: Partial<Job> = {}, runs = [jobRun()]) {
    vi.spyOn(api, 'getJob').mockResolvedValue(job(over))
    return vi.spyOn(api, 'listJobRuns').mockResolvedValue({ items: runs, total: runs.length })
  }

  it('shows its steps in order, the SQL whole, and its schedule', async () => {
    stub()
    wrap(<JobDetail />)
    const steps = await screen.findByRole('list', { name: 'Steps' })
    const items = within(steps).getAllByRole('listitem')
    expect(items).toHaveLength(2)
    expect(within(items[0]).getByRole('link', { name: 'orders' })).toHaveAttribute('href', '/pipelines/p1')
    expect(items[1]).toHaveTextContent('refresh')
    expect(items[1]).toHaveTextContent('on warehouse')
    expect(items[1]).toHaveTextContent('never retried')
    expect(items[1]).toHaveTextContent('REFRESH MATERIALIZED VIEW daily')
    expect(screen.getByText('every 1h')).toBeInTheDocument()
    expect(screen.getByRole('link', { name: 'Edit' })).toHaveAttribute('href', '/jobs/j1/edit')
  })

  it('says which step a step that runs beside another starts with', async () => {
    const steps = job().steps
    stub({ steps: [steps[0], { ...steps[1], with_previous: true }] })
    wrap(<JobDetail />)
    const items = within(await screen.findByRole('list', { name: 'Steps' })).getAllByRole('listitem')
    expect(items[0]).not.toHaveTextContent('starts with')
    expect(items[1]).toHaveTextContent('starts with step 1')
  })

  it('warns that a step whose pipeline is paused will fail the job', async () => {
    stub({
      steps: [{ kind: 'PIPELINE', pipeline_id: 'p1', pipeline_name: 'orders', pipeline_status: 'PAUSED' }],
    })
    wrap(<JobDetail />)
    expect(await screen.findByText("A step's pipeline is not active")).toBeInTheDocument()
  })

  it('says a run waits at a paused pipeline that runs beside another step', async () => {
    const steps = job().steps
    stub({ steps: [steps[1], { ...steps[0], pipeline_status: 'PAUSED', with_previous: true }] })
    wrap(<JobDetail />)
    expect(await screen.findByText("A step's pipeline is paused")).toBeInTheDocument()
    expect(screen.getByText(/orders: a run of this job waits there/)).toBeInTheDocument()
    expect(screen.queryByText("A step's pipeline is not active")).toBeNull()
  })

  it("opens a run to each step's attempts and the error that stopped it", async () => {
    stub()
    const { container } = wrap(<JobDetail />)
    const toggle = await screen.findByRole('button', { name: 'Failed', expanded: false })
    expect(toggle.closest('tr')).toHaveTextContent('Step 2 (refresh) failed after 1 attempt')
    expectCardLabels(container.querySelector('table')!)
    fireEvent.click(toggle)
    const detail = container.querySelector('#job-run-r1')!
    const steps = within(detail as HTMLElement).getAllByRole('listitem')
    expect(steps[0]).toHaveTextContent('Succeeded')
    expect(within(steps[0]).getByRole('link', { name: 'Its runs' })).toHaveAttribute(
      'href',
      '/runs?pipeline=p1',
    )
    expect(steps[1]).toHaveTextContent('Error')
    expect(steps[1]).toHaveTextContent('relation "daily" does not exist')
    // Ended: nothing to cancel.
    expect(within(detail as HTMLElement).queryByRole('button', { name: 'Cancel run' })).toBeNull()
  })

  it('says which step a running run is on, and cancels it after a confirmation', async () => {
    const running = jobRun({ status: 'RUNNING', current_step: 1, completed_at: null, error_message: null })
    running.steps[0] = { ...running.steps[0], status: 'RUNNING' }
    running.steps[1] = { ...running.steps[1], status: 'PENDING', attempts: [] }
    stub({}, [running])
    const cancel = vi.spyOn(api, 'cancelJobRun').mockResolvedValue(jobRun({ status: 'CANCELED' }))
    wrap(<JobDetail />)
    const toggle = await screen.findByRole('button', { name: 'Running', expanded: false })
    expect(toggle.closest('tr')).toHaveTextContent('Step 1 of 2: orders')
    fireEvent.click(toggle)
    expect(screen.getByText('Waiting')).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: 'Cancel run' }))
    expect(cancel).not.toHaveBeenCalled()
    fireEvent.click(within(screen.getByRole('dialog')).getByRole('button', { name: 'Cancel this run' }))
    await waitFor(() => expect(cancel).toHaveBeenCalledWith('r1'))
  })

  it("offers Cancel by the run's own connections, whatever the job's are now", async () => {
    const running = (usable: boolean) =>
      jobRun({ status: 'RUNNING', current_step: 1, completed_at: null, error_message: null, usable })
    stub({ usable: false }, [running(true)])
    const { unmount } = wrap(<JobDetail />)
    fireEvent.click(await screen.findByRole('button', { name: 'Running', expanded: false }))
    expect(screen.getByRole('button', { name: 'Cancel run' })).toBeInTheDocument()
    unmount()
    stub({ usable: true }, [running(false)])
    wrap(<JobDetail />)
    fireEvent.click(await screen.findByRole('button', { name: 'Running', expanded: false }))
    expect(screen.queryByRole('button', { name: 'Cancel run' })).toBeNull()
  })

  it('says what a held step waits on', async () => {
    const base = jobRun()
    const held = jobRun({
      status: 'RUNNING',
      current_step: 0,
      completed_at: null,
      error_message: null,
      steps: [
        { ...base.steps[0], status: 'PENDING', waiting_on: 'Connection app is paused', attempts: [] },
        base.steps[1],
      ],
    })
    stub({}, [held])
    const { container } = wrap(<JobDetail />)
    fireEvent.click(await screen.findByRole('button', { name: 'Running', expanded: false }))
    const steps = within(container.querySelector('#job-run-r1') as HTMLElement).getAllByRole('listitem')
    expect(steps[0]).toHaveTextContent('Waiting: Connection app is paused')
  })

  it('says an error is kept from someone who may not use its connection', async () => {
    const base = jobRun()
    const kept = jobRun({
      steps: [
        base.steps[0],
        {
          ...base.steps[1],
          attempts: [{ ...base.steps[1].attempts[0], error_message: null, error_hidden: true }],
        },
      ],
    })
    stub({}, [kept])
    const { container } = wrap(<JobDetail />)
    fireEvent.click(await screen.findByRole('button', { name: 'Failed', expanded: false }))
    const steps = within(container.querySelector('#job-run-r1') as HTMLElement).getAllByRole('listitem')
    expect(steps[1]).toHaveTextContent('Its error is shown only to someone who may use warehouse.')
    expect(steps[1]).not.toHaveTextContent('does not exist')
  })

  it('shows a job that could not be read as an error, under its section', async () => {
    vi.spyOn(api, 'getJob').mockRejectedValue(new Error('Job not found'))
    vi.spyOn(api, 'listJobRuns').mockRejectedValue(new Error('Job not found'))
    wrap(<JobDetail />)
    expect(await screen.findByRole('alert')).toHaveTextContent('Job not found')
    expect(screen.getByRole('link', { name: 'Jobs' })).toHaveAttribute('href', '/jobs')
  })
})

describe('The job form', () => {
  it('blocks Create until the job has a name and a step, and says why', async () => {
    stubForm()
    wrap(<JobNew />)
    const create = await screen.findByRole('button', { name: 'Create job' })
    expect(create).toBeDisabled()
    expect(create).toHaveAccessibleDescription('Give the job a name.')
    fireEvent.change(screen.getByRole('textbox', { name: /^Name/ }), { target: { value: 'nightly' } })
    expect(create).toHaveAccessibleDescription('Add at least one step.')
  })

  it('never offers an SLA schedule', async () => {
    stubForm()
    wrap(<JobNew />)
    await screen.findByRole('button', { name: 'Create job' })
    expect(screen.getByRole('radio', { name: /Manual/ })).toBeChecked()
    expect(screen.getByRole('radio', { name: /Fixed interval/ })).toBeInTheDocument()
    expect(screen.queryByRole('radio', { name: /Freshness SLA/ })).toBeNull()
  })

  it('offers only pipelines a job can start, and says why of the rest', async () => {
    stubForm()
    wrap(<JobNew />)
    fireEvent.click(await screen.findByRole('combobox', { name: 'Add a pipeline as a step' }))
    const list = screen.getByRole('listbox')
    expect(within(list).getByRole('option', { name: /orders/ })).not.toHaveAttribute('aria-disabled', 'true')
    expect(within(list).getByRole('option', { name: /hourly/ })).toHaveAttribute('aria-disabled', 'true')
    expect(within(list).getByRole('option', { name: /hourly/ })).toHaveTextContent(
      'has a schedule of its own',
    )
    expect(within(list).getByRole('option', { name: /taken/ })).toHaveTextContent('in the job weekly')
  })

  it('creates a job of a pipeline and a SQL step, in the order shown', async () => {
    stubForm()
    const create = vi.spyOn(api, 'createJob').mockResolvedValue(job({ id: 'j2' }))
    wrap(<JobNew />)
    fireEvent.change(await screen.findByRole('textbox', { name: /^Name/ }), {
      target: { value: ' nightly ' },
    })
    fireEvent.click(screen.getByRole('combobox', { name: 'Add a pipeline as a step' }))
    fireEvent.click(within(screen.getByRole('listbox')).getByRole('option', { name: /orders/ }))
    fireEvent.click(screen.getByRole('button', { name: 'Add SQL step' }))
    const sqlStep = screen.getByRole('group', { name: 'Step 2: SQL' })
    fireEvent.change(within(sqlStep).getByRole('textbox', { name: /^Name/ }), {
      target: { value: 'refresh' },
    })
    fireEvent.change(within(sqlStep).getByRole('textbox', { name: /^SQL/ }), {
      target: { value: 'SELECT 1' },
    })
    // The one destination that runs SQL was chosen for it: the lake and the source are not offered.
    fireEvent.click(within(sqlStep).getByRole('combobox', { name: /Runs on/ }))
    const offered = within(screen.getByRole('listbox')).getAllByRole('option')
    expect(offered.map((o) => o.textContent)).toEqual(['warehouse'])
    fireEvent.keyDown(screen.getByRole('listbox'), { key: 'Escape' })
    // Move the SQL step first.
    fireEvent.click(screen.getByRole('button', { name: 'Move step 2 up' }))

    fireEvent.click(screen.getByRole('button', { name: 'Create job' }))
    await waitFor(() =>
      expect(create).toHaveBeenCalledWith({
        name: 'nightly',
        description: null,
        schedule_type: 'MANUAL',
        schedule_config: null,
        steps: [
          {
            kind: 'SQL',
            with_previous: false,
            name: 'refresh',
            connection_id: 'c1',
            statement: 'SELECT 1',
            max_retries: 0,
            retry_delay_seconds: 60,
          },
          { kind: 'PIPELINE', with_previous: false, pipeline_id: 'p1' },
        ],
      }),
    )
    await waitFor(() => expect(navigate).toHaveBeenCalledWith('/jobs/j2'))
  })

  it("keeps the server's refusal on the form", async () => {
    stubForm()
    vi.spyOn(api, 'createJob').mockRejectedValue(new Error('A job with this name already exists'))
    wrap(<JobNew />)
    fireEvent.change(await screen.findByRole('textbox', { name: /^Name/ }), { target: { value: 'nightly' } })
    fireEvent.click(screen.getByRole('combobox', { name: 'Add a pipeline as a step' }))
    fireEvent.click(within(screen.getByRole('listbox')).getByRole('option', { name: /orders/ }))
    fireEvent.click(screen.getByRole('button', { name: 'Create job' }))
    expect(await screen.findByRole('alert')).toHaveTextContent('A job with this name already exists')
    expect(navigate).not.toHaveBeenCalled()
  })

  it('opens an existing job with its steps, and saves one removed', async () => {
    stubForm()
    vi.spyOn(api, 'getJob').mockResolvedValue(job())
    const update = vi.spyOn(api, 'updateJob').mockResolvedValue(job())
    wrap(<JobEdit />)
    const sqlStep = await screen.findByRole('group', { name: 'Step 2: SQL' })
    expect(within(sqlStep).getByRole('textbox', { name: /^SQL/ })).toHaveValue(
      'REFRESH MATERIALIZED VIEW daily',
    )
    fireEvent.click(screen.getByRole('button', { name: 'Remove step 1' }))
    fireEvent.click(screen.getByRole('button', { name: 'Save changes' }))
    await waitFor(() => expect(update).toHaveBeenCalled())
    const [id, body] = update.mock.calls[0]
    expect(id).toBe('j1')
    expect(body.steps).toEqual([
      {
        kind: 'SQL',
        with_previous: false,
        name: 'refresh',
        connection_id: 'c1',
        statement: 'REFRESH MATERIALIZED VIEW daily',
        max_retries: 0,
        retry_delay_seconds: 60,
      },
    ])
    expect(body.schedule_config).toEqual({ interval_seconds: 3600 })
  })

  it('sets a step to run beside the one above it, never the first', async () => {
    stubForm()
    vi.spyOn(api, 'getJob').mockResolvedValue(job())
    const update = vi.spyOn(api, 'updateJob').mockResolvedValue(job())
    wrap(<JobEdit />)
    const beside = await screen.findByRole('switch', { name: 'Run step 2 beside step 1' })
    expect(screen.queryByRole('switch', { name: /^Run step 1 beside/ })).toBeNull()
    expect(beside).not.toBeChecked()
    fireEvent.click(beside)
    fireEvent.click(screen.getByRole('button', { name: 'Save changes' }))
    await waitFor(() => expect(update).toHaveBeenCalledTimes(1))
    expect((update.mock.calls[0][1].steps ?? []).map((s) => s.with_previous)).toEqual([false, true])

    // Moved to the top, it has no step to run beside.
    fireEvent.click(screen.getByRole('button', { name: 'Move step 2 up' }))
    fireEvent.click(screen.getByRole('button', { name: 'Save changes' }))
    await waitFor(() => expect(update).toHaveBeenCalledTimes(2))
    expect((update.mock.calls[1][1].steps ?? []).map((s) => [s.kind, s.with_previous])).toEqual([
      ['SQL', false],
      ['PIPELINE', false],
    ])
  })

  it('lets someone without jobs:sql move a SQL step but not write one', async () => {
    signInAs('MEMBER')
    stubForm()
    const connections = vi.spyOn(api, 'listConnections')
    vi.spyOn(api, 'getJob').mockResolvedValue(job())
    wrap(<JobEdit />)
    const sqlStep = await screen.findByRole('group', { name: 'Step 2: SQL' })
    expect(sqlStep).toBeDisabled()
    expect(screen.queryByRole('button', { name: 'Add SQL step' })).toBeNull()
    expect(screen.getByText(/needs the permission jobs:sql/)).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Move step 2 up' })).toBeEnabled()
    expect(screen.getByRole('switch', { name: 'Run step 2 beside step 1' })).toBeEnabled()
    // Nothing its permissions don't imply is asked for.
    expect(connections).not.toHaveBeenCalled()
  })
})
