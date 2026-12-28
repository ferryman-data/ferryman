import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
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
import JobRunPage from './JobRun'
import Jobs from './Jobs'

afterEach(() => vi.restoreAllMocks())
beforeEach(() => {
  signInAs('ADMIN')
  navigate.mockClear()
})

const navigate = vi.fn()
vi.mock('react-router-dom', async (orig) => {
  const actual = await orig<typeof import('react-router-dom')>()
  return { ...actual, useNavigate: () => navigate, useParams: () => ({ id: 'j1', runId: 'r1' }) }
})

const wrap = (ui: React.ReactElement, at = '/') =>
  render(
    <MemoryRouter initialEntries={[at]}>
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

  it('marks a job a connection holds, by the connection, and keeps Run now from it', async () => {
    vi.spyOn(api, 'listJobs').mockResolvedValue([
      job({ held_by: { connection_id: 'c1', connection_name: 'warehouse', state: 'DISABLED' } }),
    ])
    wrap(<Jobs />)
    const row = (await screen.findByRole('link', { name: 'nightly' })).closest('tr')!
    expect(row).toHaveTextContent('Disabledby warehouse')
    expect(within(row).getByRole('button', { name: 'Run nightly now' })).toHaveAttribute(
      'aria-disabled',
      'true',
    )
  })

  it('runs a job now and reads the list again', async () => {
    const listJobs = vi.spyOn(api, 'listJobs').mockResolvedValue([job()])
    const trigger = vi.spyOn(api, 'triggerJobRun').mockResolvedValue(jobRun({ status: 'RUNNING' }))
    wrap(<Jobs />)
    fireEvent.click(await screen.findByRole('button', { name: 'Run nightly now' }))
    await waitFor(() => expect(trigger).toHaveBeenCalledWith('j1'))
    await waitFor(() => expect(listJobs).toHaveBeenCalledTimes(2))
  })

  it("asks for a run's values when the job has parameters, and sends only those changed", async () => {
    vi.spyOn(api, 'listJobs').mockResolvedValue([
      job({
        parameters: [
          { name: 'day', type: 'DATE', default: '2026-01-31' },
          { name: 'limit', type: 'INTEGER', default: null },
        ],
      }),
    ])
    const trigger = vi
      .spyOn(api, 'triggerJobRun')
      .mockRejectedValueOnce(new Error('Parameter day must be a date'))
    wrap(<Jobs />)
    fireEvent.click(await screen.findByRole('button', { name: 'Run nightly now' }))
    const dialog = screen.getByRole('dialog', { name: 'Run nightly' })
    expect(trigger).not.toHaveBeenCalled()
    const day = within(dialog).getByRole('textbox', { name: 'day (date)' })
    expect(day).toHaveValue('2026-01-31')
    expect(within(dialog).getByRole('textbox', { name: 'limit (whole number)' })).toHaveValue('')
    fireEvent.change(day, { target: { value: 'tomorrow' } })
    fireEvent.click(within(dialog).getByRole('button', { name: 'Run now' }))
    // A refusal stays in the dialog, with what was typed.
    expect(await within(dialog).findByRole('alert')).toHaveTextContent('Parameter day must be a date')
    expect(day).toHaveValue('tomorrow')
    trigger.mockResolvedValue(jobRun({ status: 'RUNNING' }))
    fireEvent.change(day, { target: { value: '2026-02-01' } })
    fireEvent.click(within(dialog).getByRole('button', { name: 'Run now' }))
    await waitFor(() => expect(trigger).toHaveBeenLastCalledWith('j1', undefined, { day: '2026-02-01' }))
    await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull())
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
    wrap(<JobDetail />, '/?view=steps')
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

  // Its schedule is a figure beside Next run, and its parameters one line of the card: no section
  // of its own for a line of text, and nothing at all for a job with no parameters.
  it('says its schedule among its figures, and lists its parameters only when it has some', async () => {
    stub({ parameters: [{ name: 'day', type: 'DATE', default: '2026-01-31' }] })
    const { container, unmount } = wrap(<JobDetail />)
    await screen.findByText('every 1h')
    expect(container.querySelector('.job-figures .figure-strip')).toHaveTextContent('Scheduleevery 1h')
    expect(screen.queryByRole('heading', { name: 'Schedule' })).toBeNull()
    const list = screen.getByRole('list', { name: 'Parameters' })
    expect(within(list).getAllByRole('listitem')).toHaveLength(1)
    expect(list).toHaveTextContent('dayDate, default 2026-01-31')
    unmount()
    stub()
    wrap(<JobDetail />)
    await screen.findByText('every 1h')
    expect(screen.queryByRole('heading', { name: 'Parameters' })).toBeNull()
  })

  it('shows its steps as a diagram or as a list, one at a time, the diagram first', async () => {
    stub()
    wrap(<JobDetail />)
    const flowName = "The job's steps, in the order they run"
    expect(await screen.findByRole('group', { name: flowName })).toBeInTheDocument()
    expect(screen.getByRole('heading', { name: 'Flow' })).toBeInTheDocument()
    expect(screen.queryByRole('list', { name: 'Steps' })).toBeNull()
    const view = screen.getByRole('radiogroup', { name: 'View' })
    expect(within(view).getByRole('radio', { name: 'Diagram' })).toBeChecked()
    fireEvent.click(within(view).getByRole('radio', { name: 'Steps' }))
    expect(await screen.findByRole('list', { name: 'Steps' })).toBeInTheDocument()
    expect(screen.queryByRole('group', { name: flowName })).toBeNull()
    fireEvent.click(within(view).getByRole('radio', { name: 'Diagram' }))
    expect(await screen.findByRole('group', { name: flowName })).toBeInTheDocument()
  })

  it('says a paused or disabled connection holds it, and offers no run', async () => {
    stub({
      held_by: { connection_id: 'c1', connection_name: 'warehouse', state: 'PAUSED' },
      next_run_at: null,
    })
    wrap(<JobDetail />)
    expect(await screen.findByText('by warehouse')).toBeInTheDocument()
    expect(screen.getByText('When warehouse is resumed')).toBeInTheDocument()
    for (const name of ['Run now', 'Run from step…']) {
      const button = screen.getByRole('button', { name })
      expect(button).toHaveAttribute('aria-disabled', 'true')
      expect(button).toHaveAccessibleDescription('warehouse is paused: nothing runs through it')
    }
    const run = vi.spyOn(api, 'triggerJobRun')
    fireEvent.click(screen.getByRole('button', { name: 'Run now' }))
    expect(run).not.toHaveBeenCalled()
    // Its own schedule is still its own to pause.
    expect(screen.getByRole('button', { name: 'Pause schedule for nightly' })).not.toHaveAttribute(
      'aria-disabled',
    )
  })

  it("keeps a held job's own reason for no next run when resuming the connection would start none", async () => {
    const held_by = { connection_id: 'c1', connection_name: 'warehouse', state: 'PAUSED' as const }
    stub({ held_by, next_run_at: null, status: 'PAUSED' })
    const { unmount } = wrap(<JobDetail />)
    expect(await screen.findByText('Schedule paused')).toBeInTheDocument()
    expect(screen.queryByText('When warehouse is resumed')).toBeNull()
    unmount()
    stub({ held_by, next_run_at: null, schedule_type: 'MANUAL', schedule_config: {} })
    wrap(<JobDetail />)
    expect(await screen.findByText('When run by hand')).toBeInTheDocument()
    expect(screen.queryByText('When warehouse is resumed')).toBeNull()
  })

  it('says which step a step that runs beside another starts with', async () => {
    const steps = job().steps
    stub({ steps: [steps[0], { ...steps[1], with_previous: true }] })
    wrap(<JobDetail />, '/?view=steps')
    const items = within(await screen.findByRole('list', { name: 'Steps' })).getAllByRole('listitem')
    expect(items[0]).not.toHaveTextContent('starts with')
    expect(items[1]).toHaveTextContent('starts with step 1')
  })

  it('warns that a step whose pipeline is disabled will fail the job', async () => {
    stub({
      steps: [{ kind: 'PIPELINE', pipeline_id: 'p1', pipeline_name: 'orders', pipeline_status: 'DISABLED' }],
    })
    wrap(<JobDetail />)
    expect(await screen.findByText("A step's pipeline is disabled")).toBeInTheDocument()
  })

  it('says a run waits at a paused pipeline', async () => {
    stub({
      steps: [{ kind: 'PIPELINE', pipeline_id: 'p1', pipeline_name: 'orders', pipeline_status: 'PAUSED' }],
    })
    wrap(<JobDetail />)
    expect(await screen.findByText("A step's pipeline is paused")).toBeInTheDocument()
    expect(screen.getByText(/orders: a run of this job waits there/)).toBeInTheDocument()
    expect(screen.queryByText("A step's pipeline is disabled")).toBeNull()
  })

  it('lists its runs, each a link to its own page', async () => {
    stub()
    const { container } = wrap(<JobDetail />)
    const link = await screen.findByRole('link', { name: /Aug 8/ })
    expect(link).toHaveAttribute('href', '/jobs/j1/runs/r1')
    expect(link.closest('tr')).toHaveTextContent('Failed')
    expect(link.closest('tr')).toHaveTextContent('Step 2 (refresh) failed after 1 attempt')
    expectCardLabels(container.querySelector('table')!)
    fireEvent.click(link.closest('tr')!.querySelector('td.reason')!)
    expect(navigate).toHaveBeenCalledWith('/jobs/j1/runs/r1')
  })

  it('marks a run that is a retry, and one that waits on a person', async () => {
    const waiting = jobRun({
      id: 'r2',
      status: 'RUNNING',
      current_step: 2,
      completed_at: null,
      error_message: null,
      retry_of: 'r1',
      start_step: 2,
      waiting_since: '2026-08-08T11:00:00Z',
    })
    waiting.steps[0] = { ...waiting.steps[0], status: 'SKIPPED', attempts: [] }
    stub({}, [waiting, jobRun()])
    wrap(<JobDetail />)
    const row = (await screen.findAllByRole('link', { name: /Aug 8/ }))[0].closest('tr')!
    expect(row).toHaveTextContent('Waiting')
    expect(row).toHaveTextContent('a retry, from step 2')
  })

  it('looks for the run that is due, without a reload', async () => {
    const read = vi.spyOn(api, 'getJob').mockResolvedValue(job({ next_run_at: '2026-08-08T10:00:00Z' }))
    vi.spyOn(api, 'listJobRuns').mockResolvedValue({ items: [jobRun()], total: 1 })
    vi.useFakeTimers({ toFake: ['setInterval', 'clearInterval'] })
    try {
      wrap(<JobDetail />)
      await screen.findByText('every 1h')
      const before = read.mock.calls.length
      await act(async () => vi.advanceTimersByTime(3000))
      expect(read.mock.calls.length).toBeGreaterThan(before)
    } finally {
      vi.useRealTimers()
    }
  })

  it('draws its steps as the groups they run in', async () => {
    const steps = job().steps
    stub({ steps: [steps[0], { ...steps[1], with_previous: true }, { ...steps[1], name: 'publish' }] })
    wrap(<JobDetail />)
    const flow = await screen.findByRole('group', { name: "The job's steps, in the order they run" })
    expect(within(flow).getAllByRole('list')).toHaveLength(2)
    const together = within(flow).getByRole('list', { name: 'Steps 1 and 2, together' })
    expect(within(together).getByRole('link', { name: 'orders' })).toHaveAttribute('href', '/pipelines/p1')
    expect(together).toHaveTextContent('SQL on warehouse')
    expect(within(flow).getByRole('list', { name: 'Step 3' })).toHaveTextContent('publish')
    // Each step of a group is joined to each of the next.
    expect(flow.querySelectorAll('path.flow-line')).toHaveLength(2)
  })

  it('says how its last run went, what it usually takes and how its latest runs ended', async () => {
    stub({
      failing_since: '2026-08-08T10:01:00Z',
      recent_runs: [
        {
          id: 'r1',
          status: 'FAILED',
          queued_at: '2026-08-08T10:00:00Z',
          completed_at: '2026-08-08T10:01:00Z',
        },
        {
          id: 'r0',
          status: 'SUCCEEDED',
          queued_at: '2026-08-08T09:00:00Z',
          completed_at: '2026-08-08T09:02:00Z',
        },
        {
          id: 'q9',
          status: 'SUCCEEDED',
          queued_at: '2026-08-08T08:00:00Z',
          completed_at: '2026-08-08T08:04:00Z',
        },
      ],
    })
    wrap(<JobDetail />)
    expect(await screen.findByText('2 of the last 3 succeeded')).toBeInTheDocument()
    expect(screen.getByText('3m 0s')).toBeInTheDocument()
    expect(screen.getByText(/failing since/)).toBeInTheDocument()
    expect(screen.getByRole('link', { name: /^started / })).toHaveAttribute('href', '/jobs/j1/runs/r1')
  })

  it('runs from a chosen step, offering only a step that starts its group', async () => {
    stub()
    const trigger = vi.spyOn(api, 'triggerJobRun').mockResolvedValue(jobRun())
    wrap(<JobDetail />)
    fireEvent.click(await screen.findByRole('button', { name: 'Run from step…' }))
    const dialog = screen.getByRole('dialog')
    expect(within(dialog).getByRole('combobox', { name: 'Start at' })).toHaveTextContent('Step 2: refresh')
    fireEvent.click(within(dialog).getByRole('button', { name: 'Run from this step' }))
    await waitFor(() => expect(trigger).toHaveBeenCalledWith('j1', 2, undefined))
  })

  it('offers no step to run from when every step runs together', async () => {
    const steps = job().steps
    stub({ steps: [steps[0], { ...steps[1], with_previous: true }] })
    wrap(<JobDetail />)
    await screen.findByRole('button', { name: 'Run now' })
    expect(screen.queryByRole('button', { name: 'Run from step…' })).toBeNull()
  })

  // Every bar under the heading is in one of the page's own cards, never on the page's background.
  it('loads in its own cards: its figures, its steps, its runs', () => {
    vi.spyOn(api, 'getJob').mockImplementation(() => new Promise(() => {}))
    vi.spyOn(api, 'listJobRuns').mockImplementation(() => new Promise(() => {}))
    const { container } = wrap(<JobDetail />)
    expect(screen.getByRole('heading', { level: 1 })).toHaveTextContent('Jobs')
    expect(container.querySelectorAll('.card.job-figures .figure-strip > div')).toHaveLength(5)
    expect(container.querySelector('.card.job-card .sk-flow')).not.toBeNull()
    expect(screen.getByRole('heading', { name: 'Runs' }).closest('.list-card')).not.toBeNull()
    expect(container.querySelectorAll('.list-card tbody .skeleton-row').length).toBeGreaterThan(0)
    for (const bar of container.querySelectorAll('.skeleton'))
      expect(bar.closest('.card, .list-card, .page-head')).not.toBeNull()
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
        parameters: [],
      }),
    )
    await waitFor(() => expect(navigate).toHaveBeenCalledWith('/jobs/j2'))
  })

  it('defines parameters, each a name, a type and a default, an empty default sent as NULL', async () => {
    stubForm()
    const update = vi.spyOn(api, 'updateJob').mockResolvedValue(job())
    vi.spyOn(api, 'getJob').mockResolvedValue(
      job({ parameters: [{ name: 'day', type: 'DATE', default: '2026-01-31' }] }),
    )
    wrap(<JobEdit />)
    const first = await screen.findByRole('group', { name: 'Parameter 1' })
    expect(within(first).getByRole('textbox', { name: /^Name/ })).toHaveValue('day')
    expect(within(first).getByRole('combobox', { name: 'Type' })).toHaveTextContent('Date')
    expect(within(first).getByRole('textbox', { name: 'Default' })).toHaveValue('2026-01-31')

    fireEvent.click(screen.getByRole('button', { name: 'Add parameter' }))
    const second = screen.getByRole('group', { name: 'Parameter 2' })
    // Unnamed, it blocks the save and says why.
    expect(screen.getByRole('button', { name: 'Save changes' })).toBeDisabled()
    expect(screen.getByText('Give parameter 2 a name.')).toBeInTheDocument()
    fireEvent.change(within(second).getByRole('textbox', { name: /^Name/ }), { target: { value: 'full' } })
    fireEvent.click(within(second).getByRole('combobox', { name: 'Type' }))
    fireEvent.click(within(screen.getByRole('listbox')).getByRole('option', { name: 'True or false' }))
    fireEvent.click(within(second).getByRole('radio', { name: 'False' }))
    fireEvent.click(screen.getByRole('button', { name: 'Add parameter' }))
    fireEvent.change(
      within(screen.getByRole('group', { name: 'Parameter 3' })).getByRole('textbox', { name: /^Name/ }),
      {
        target: { value: 'note' },
      },
    )
    fireEvent.click(screen.getByRole('button', { name: 'Remove parameter day' }))

    fireEvent.click(screen.getByRole('button', { name: 'Save changes' }))
    await waitFor(() => expect(update).toHaveBeenCalled())
    expect(update.mock.calls[0][1].parameters).toEqual([
      { name: 'full', type: 'BOOLEAN', default: 'false' },
      { name: 'note', type: 'TEXT', default: null },
    ])
  })

  it("keeps a parameter's default when the type it already has is picked again", async () => {
    stubForm()
    const update = vi.spyOn(api, 'updateJob').mockResolvedValue(job())
    vi.spyOn(api, 'getJob').mockResolvedValue(
      job({ parameters: [{ name: 'day', type: 'DATE', default: '2026-01-31' }] }),
    )
    wrap(<JobEdit />)
    const first = await screen.findByRole('group', { name: 'Parameter 1' })
    fireEvent.click(within(first).getByRole('combobox', { name: 'Type' }))
    fireEvent.click(within(screen.getByRole('listbox')).getByRole('option', { name: 'Date' }))
    expect(within(first).getByRole('textbox', { name: 'Default' })).toHaveValue('2026-01-31')
    // Another type still clears it.
    fireEvent.click(within(first).getByRole('combobox', { name: 'Type' }))
    fireEvent.click(within(screen.getByRole('listbox')).getByRole('option', { name: 'Text' }))
    expect(within(first).getByRole('textbox', { name: 'Default' })).toHaveValue('')
    fireEvent.click(screen.getByRole('button', { name: 'Save changes' }))
    await waitFor(() => expect(update).toHaveBeenCalled())
    expect(update.mock.calls[0][1].parameters).toEqual([{ name: 'day', type: 'TEXT', default: null }])
  })

  it('saves a blank text default as it was while its box is untouched', async () => {
    stubForm()
    const update = vi.spyOn(api, 'updateJob').mockResolvedValue(job())
    vi.spyOn(api, 'getJob').mockResolvedValue(
      job({
        parameters: [
          { name: 'tag', type: 'TEXT', default: '' },
          { name: 'pad', type: 'TEXT', default: ' ' },
        ],
      }),
    )
    wrap(<JobEdit />)
    const second = await screen.findByRole('group', { name: 'Parameter 2' })
    fireEvent.change(within(second).getByRole('textbox', { name: 'Default' }), { target: { value: '' } })
    fireEvent.click(screen.getByRole('button', { name: 'Save changes' }))
    await waitFor(() => expect(update).toHaveBeenCalled())
    expect(update.mock.calls[0][1].parameters).toEqual([
      { name: 'tag', type: 'TEXT', default: '' },
      { name: 'pad', type: 'TEXT', default: null },
    ])
  })

  it('lists what a SQL step can name in a dialog opened from under its SQL', async () => {
    stubForm()
    vi.spyOn(api, 'getJob').mockResolvedValue(
      job({ parameters: [{ name: 'day', type: 'DATE', default: null }] }),
    )
    wrap(<JobEdit />)
    fireEvent.click(await screen.findByRole('button', { name: 'Available parameters for step 2' }))
    const dialog = screen.getByRole('dialog', { name: 'Available parameters for step 2' })
    expect(within(dialog).getByText('{{ run.id }}')).toBeInTheDocument()
    expect(within(dialog).getByText('{{ params.day }}')).toBeInTheDocument()
    expect(within(dialog).getByRole('heading', { name: 'Step 1: orders (pipeline)' })).toBeInTheDocument()
    expect(within(dialog).getByText('{{ steps["orders"].watermark_after }}')).toBeInTheDocument()
    fireEvent.click(within(dialog).getByRole('button', { name: 'Close' }))
    expect(screen.queryByRole('dialog')).toBeNull()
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

  it("shows someone without jobs:sql a job's parameters, and sends none back", async () => {
    signInAs('MEMBER')
    stubForm()
    const update = vi.spyOn(api, 'updateJob').mockResolvedValue(job())
    vi.spyOn(api, 'getJob').mockResolvedValue(
      job({ parameters: [{ name: 'day', type: 'DATE', default: null }] }),
    )
    wrap(<JobEdit />)
    expect(
      await screen.findByText(/Changing a job's parameters needs the permission jobs:sql/),
    ).toBeInTheDocument()
    expect(screen.getByText('day')).toBeInTheDocument()
    expect(screen.getByText('NULL')).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'Add parameter' })).toBeNull()
    fireEvent.click(screen.getByRole('button', { name: 'Save changes' }))
    await waitFor(() => expect(update).toHaveBeenCalled())
    expect(update.mock.calls[0][1]).not.toHaveProperty('parameters')
  })
})

describe("A job run's page", () => {
  function stub(run: JobRun, over: Partial<Job> = {}) {
    vi.spyOn(api, 'getJob').mockResolvedValue(job(over))
    return vi.spyOn(api, 'getJobRun').mockResolvedValue(run)
  }

  it('loads in its own cards: its figures, then its flow and steps', () => {
    vi.spyOn(api, 'getJobRun').mockImplementation(() => new Promise(() => {}))
    vi.spyOn(api, 'getJob').mockImplementation(() => new Promise(() => {}))
    const { container } = wrap(<JobRunPage />)
    expect(screen.getByRole('heading', { level: 1 })).toHaveTextContent('Jobs')
    expect(container.querySelectorAll('.card.job-figures .figure-strip > div')).toHaveLength(3)
    expect(container.querySelector('.card.job-card .sk-flow')).not.toBeNull()
    for (const bar of container.querySelectorAll('.skeleton'))
      expect(bar.closest('.card, .page-head')).not.toBeNull()
  })

  it("shows each step's attempts, the rows it moved and the error that stopped it", async () => {
    const run = jobRun()
    run.steps[0].attempts[0] = { ...run.steps[0].attempts[0], rows_read: 1200, rows_written: 1180 }
    run.steps[0] = {
      ...run.steps[0],
      reads_from: { namespace: 'src', table: 'orders' },
      writes_to: { namespace: 'dst', table: 'orders' },
    }
    stub(run)
    wrap(<JobRunPage />)
    const steps = within(await screen.findByRole('list', { name: 'Steps' })).getAllByRole('listitem')
    expect(screen.getByRole('heading', { level: 1 })).toHaveTextContent(/Jobs\s*\/\s*nightly\s*\/\s*Run of/)
    expect(steps[0]).toHaveTextContent('Succeeded')
    expect(steps[0]).toHaveTextContent('src.orders to dst.orders')
    expect(steps[0]).toHaveTextContent('1,200 rows read, 1,180 rows written')
    expect(within(steps[0]).getByRole('link', { name: 'View run' })).toHaveAttribute(
      'href',
      '/runs?job_run=r1&pipeline=p1',
    )
    expect(steps[1]).toHaveTextContent('Error')
    expect(steps[1]).toHaveTextContent('relation "daily" does not exist')
    // Ended, and the server offers no retry: nothing to cancel or retry.
    expect(screen.queryByRole('button', { name: 'Cancel run' })).toBeNull()
    expect(screen.queryByRole('button', { name: /^Retry/ })).toBeNull()
    const flow = screen.getByRole('group', { name: "This run's steps, in the order they run" })
    expect(flow).toHaveTextContent('1,200 rows ·')
  })

  it('shows the values the run was queued with, and those each SQL attempt ran with', async () => {
    const run = jobRun({ parameters: [{ name: 'day', type: 'DATE', value: '2026-01-31' }] })
    run.steps[1].attempts[0] = {
      ...run.steps[1].attempts[0],
      parameters: [
        { name: 'params.day', type: 'DATE', value: '2026-01-31' },
        { name: 'steps["orders"].watermark_after', type: 'TEXT', value: null },
      ],
    }
    stub(run)
    wrap(<JobRunPage />)
    expect(await screen.findByRole('heading', { name: 'Parameters' })).toBeInTheDocument()
    const steps = within(screen.getByRole('list', { name: 'Steps' })).getAllByRole('listitem')
    expect(steps[1]).toHaveTextContent('Parameters')
    expect(steps[1]).toHaveTextContent('{{ params.day }} = 2026-01-31')
    expect(steps[1]).toHaveTextContent('{{ steps["orders"].watermark_after }} = NULL')
    expect(steps[0]).not.toHaveTextContent('Parameters')
  })

  it("sums a capped step's parts on its flow card, each part still listed with its own rows", async () => {
    const run = jobRun()
    const part = run.steps[0].attempts[0]
    run.steps[0].attempts = [
      { ...part, run_id: 'a', rows_read: 4 },
      { ...part, run_id: 'b', rows_read: 4 },
      { ...part, run_id: 'c', rows_read: 2 },
    ]
    stub(run)
    wrap(<JobRunPage />)
    const flow = await screen.findByRole('group', { name: "This run's steps, in the order they run" })
    expect(flow).toHaveTextContent('10 rows ·')
  })

  it('says which step a running run is on, and cancels it after a confirmation', async () => {
    const running = jobRun({ status: 'RUNNING', current_step: 1, completed_at: null, error_message: null })
    running.steps[0] = { ...running.steps[0], status: 'RUNNING' }
    running.steps[1] = { ...running.steps[1], status: 'PENDING', attempts: [] }
    stub(running)
    const cancel = vi.spyOn(api, 'cancelJobRun').mockResolvedValue(jobRun({ status: 'CANCELED' }))
    wrap(<JobRunPage />)
    expect(await screen.findByText('Step 1 of 2: orders')).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: 'Cancel run' }))
    expect(cancel).not.toHaveBeenCalled()
    fireEvent.click(within(screen.getByRole('dialog')).getByRole('button', { name: 'Cancel this run' }))
    await waitFor(() => expect(cancel).toHaveBeenCalledWith('r1'))
    expect(await screen.findByText('Canceled')).toBeInTheDocument()
  })

  it("offers Cancel by the run's own connections, whatever the job's are now", async () => {
    const running = (usable: boolean) =>
      jobRun({ status: 'RUNNING', current_step: 1, completed_at: null, error_message: null, usable })
    stub(running(true), { usable: false })
    const { unmount } = wrap(<JobRunPage />)
    expect(await screen.findByRole('button', { name: 'Cancel run' })).toBeInTheDocument()
    unmount()
    stub(running(false), { usable: true })
    wrap(<JobRunPage />)
    await screen.findByRole('list', { name: 'Steps' })
    expect(screen.queryByRole('button', { name: 'Cancel run' })).toBeNull()
  })

  it('retries from the failed step when the server offers it, and goes to the new run', async () => {
    stub(jobRun({ can_retry: true, retry_step: 2 }))
    const retry = vi.spyOn(api, 'retryJobRun').mockResolvedValue(jobRun({ id: 'r2', retry_of: 'r1' }))
    wrap(<JobRunPage />)
    expect(
      await screen.findByText(
        /It picks up at step 2, which runs again unless it had finished\. The steps before it are left out\./,
      ),
    ).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: 'Retry from failed step' }))
    await waitFor(() => expect(retry).toHaveBeenCalledWith('r1'))
    await waitFor(() => expect(navigate).toHaveBeenCalledWith('/jobs/j1/runs/r2'))
  })

  it("names the step the server would retry from, whatever the steps' statuses suggest", async () => {
    // Canceled between a capped step's parts: its last part succeeded, and it still owes one.
    const canceled = jobRun({ status: 'CANCELED', can_retry: true, retry_step: 1 })
    canceled.steps[0] = { ...canceled.steps[0], status: 'SUCCEEDED' }
    canceled.steps[1] = { ...canceled.steps[1], status: 'NOT_RUN', attempts: [] }
    stub(canceled)
    wrap(<JobRunPage />)
    expect(await screen.findByRole('button', { name: 'Retry from step 1' })).toBeInTheDocument()
    expect(
      screen.getByText(
        /It picks up at step 1, which runs again unless it had finished, then runs the steps after it\./,
      ),
    ).toBeInTheDocument()
  })

  it('offers no retry until the job has answered, nor when it could not be read', async () => {
    vi.spyOn(api, 'getJobRun').mockResolvedValue(jobRun({ can_retry: true, retry_step: 2 }))
    let answer: (j: Job) => void = () => {}
    vi.spyOn(api, 'getJob').mockReturnValue(new Promise<Job>((resolve) => (answer = resolve)))
    const { unmount } = wrap(<JobRunPage />)
    await screen.findByRole('list', { name: 'Steps' })
    expect(screen.queryByRole('button', { name: /^Retry/ })).toBeNull()
    answer(job())
    expect(await screen.findByRole('button', { name: 'Retry from failed step' })).toBeInTheDocument()
    unmount()
    vi.spyOn(api, 'getJob').mockRejectedValue(new Error('Job not found'))
    wrap(<JobRunPage />)
    await screen.findByRole('list', { name: 'Steps' })
    await screen.findByRole('alert')
    expect(screen.queryByRole('button', { name: /^Retry/ })).toBeNull()
  })

  it('keeps a canceled run canceled when a poll asked before the cancel answers after it', async () => {
    const running = jobRun({ status: 'RUNNING', current_step: 1, completed_at: null, error_message: null })
    running.steps[0] = { ...running.steps[0], status: 'RUNNING' }
    running.steps[1] = { ...running.steps[1], status: 'PENDING', attempts: [] }
    let late: (r: JobRun) => void = () => {}
    const get = stub(running)
    vi.spyOn(api, 'cancelJobRun').mockResolvedValue(jobRun({ status: 'CANCELED' }))
    wrap(<JobRunPage />)
    fireEvent.click(await screen.findByRole('button', { name: 'Cancel run' }))
    // A read still out when the cancel is confirmed.
    get.mockReturnValue(new Promise<JobRun>((resolve) => (late = resolve)))
    const calls = get.mock.calls.length
    act(() => void document.dispatchEvent(new Event('visibilitychange')))
    expect(get.mock.calls.length).toBe(calls + 1)
    fireEvent.click(within(screen.getByRole('dialog')).getByRole('button', { name: 'Cancel this run' }))
    expect(await screen.findByText('Canceled')).toBeInTheDocument()
    await act(async () => late(running))
    expect(screen.getByText('Canceled')).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'Cancel run' })).toBeNull()
  })

  it("offers a retry by the job's connections, since a retry runs the job as it is now", async () => {
    stub(jobRun({ can_retry: true }), { usable: false })
    wrap(<JobRunPage />)
    await screen.findByRole('list', { name: 'Steps' })
    await waitFor(() => expect(api.getJob).toHaveBeenCalled())
    expect(screen.queryByRole('button', { name: /^Retry/ })).toBeNull()
  })

  it('says where a retry began and which run it retries, and which steps it left out', async () => {
    const base = jobRun()
    stub(
      jobRun({
        id: 'r2',
        status: 'SUCCEEDED',
        error_message: null,
        retry_of: 'r1',
        start_step: 2,
        steps: [
          { ...base.steps[0], status: 'SKIPPED', attempts: [] },
          { ...base.steps[1], status: 'SUCCEEDED' },
        ],
      }),
    )
    wrap(<JobRunPage />)
    expect(await screen.findByRole('link', { name: 'an earlier run' })).toHaveAttribute(
      'href',
      '/jobs/j1/runs/r1',
    )
    const steps = within(screen.getByRole('list', { name: 'Steps' })).getAllByRole('listitem')
    expect(steps[0]).toHaveTextContent('Left out')
    expect(screen.getByText('1 of 2 succeeded')).toBeInTheDocument()
    // The heading counts what succeeded too, never the step left out.
    expect(screen.getByText('1 step succeeded')).toBeInTheDocument()
  })

  it('says what a held step waits on, and since when the run has waited', async () => {
    const base = jobRun()
    stub(
      jobRun({
        status: 'RUNNING',
        current_step: 1,
        completed_at: null,
        error_message: null,
        waiting_since: '2026-08-08T10:00:00Z',
        steps: [
          { ...base.steps[0], status: 'PENDING', waiting_on: 'Connection app is paused', attempts: [] },
          { ...base.steps[1], status: 'PENDING', attempts: [] },
        ],
      }),
    )
    wrap(<JobRunPage />)
    const steps = within(await screen.findByRole('list', { name: 'Steps' })).getAllByRole('listitem')
    expect(steps[0]).toHaveTextContent('Waiting: Connection app is paused')
    // Held is Waiting, as on the flow; the step after it has only not started.
    expect(within(steps[0]).getByText('Waiting')).toHaveClass('pill', 'waiting')
    expect(within(steps[1]).getByText('Not started')).toBeInTheDocument()
    expect(screen.getByText(/^Waiting since/)).toBeInTheDocument()
    expect(screen.getByText(/orders: Connection app is paused/)).toBeInTheDocument()
  })

  it('says an error is kept from someone who may not use its connection', async () => {
    const base = jobRun()
    stub(
      jobRun({
        steps: [
          base.steps[0],
          {
            ...base.steps[1],
            attempts: [{ ...base.steps[1].attempts[0], error_message: null, error_hidden: true }],
          },
        ],
      }),
    )
    wrap(<JobRunPage />)
    const steps = within(await screen.findByRole('list', { name: 'Steps' })).getAllByRole('listitem')
    expect(steps[1]).toHaveTextContent('Its error is shown only to someone who may use warehouse.')
    expect(steps[1]).not.toHaveTextContent('does not exist')
  })

  it('shows a run that could not be read as an error, under its section', async () => {
    vi.spyOn(api, 'getJob').mockRejectedValue(new Error('Job not found'))
    vi.spyOn(api, 'getJobRun').mockRejectedValue(new Error('Job run not found'))
    wrap(<JobRunPage />)
    expect(await screen.findByRole('alert')).toHaveTextContent('Job run not found')
    expect(screen.getByRole('link', { name: 'Jobs' })).toHaveAttribute('href', '/jobs')
  })
})
