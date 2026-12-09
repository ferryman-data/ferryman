import { fireEvent, render as rtlRender, screen, waitFor, within } from '@testing-library/react'
import type { ReactElement } from 'react'
import { MemoryRouter } from 'react-router-dom'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import RunsTable from './RunsTable'
import { exactWhen } from '../lib/runs'
import { api, ApiError, type Run } from '../api/client'
import { expectCardLabels } from '../test/cards'
import { signInAs } from '../test/signIn'

const render = (ui: ReactElement) => rtlRender(ui, { wrapper: MemoryRouter })

// The pipeline column links only for someone who may open pipelines (useCan).
beforeEach(() => {
  signInAs('ADMIN')
})

function run(over: Partial<Run> = {}): Run {
  return {
    id: 'r1',
    pipeline_id: 'p1',
    pipeline_name: 'Demo',
    status: 'SUCCEEDED',
    attempt: 1,
    max_attempts: 4,
    retry: null,
    next_attempt_at: null,
    scheduled_for: null,
    worker_id: 'w1',
    queued_at: '2026-08-08T10:00:00Z',
    started_at: '2026-08-08T10:00:05Z',
    staged_at: '2026-08-08T10:00:20Z',
    completed_at: '2026-08-08T10:00:30Z',
    records_extracted: 100,
    records_written: 90,
    records_skipped: 10,
    records_inserted: null,
    records_updated: null,
    records_deleted: null,
    error_message: null,
    checkpoint_data: null,
    ...over,
  } as Run
}

describe('RunsTable', () => {
  it('groups counts as every other count on screen does, and gives exact times in one form', () => {
    // #142: counts were raw integers, and the expanded row used the browser's default time form.
    render(<RunsTable runs={[run({ records_extracted: 1234567, records_written: 1234567 })]} />)
    expect(screen.getAllByText((1234567).toLocaleString('en-US'))).toHaveLength(2)
    fireEvent.click(screen.getByText('Succeeded'))
    expect(screen.getByText(exactWhen('2026-08-08T10:00:30Z'))).toBeInTheDocument()
  })

  it('names each cell after its column, for the stacked cards a phone shows', () => {
    const { rerender } = render(<RunsTable runs={[run()]} />)
    expectCardLabels(document.querySelector('table.grid')!)
    rerender(<RunsTable runs={[run()]} showPipeline />)
    expectCardLabels(document.querySelector('table.grid')!)
  })

  it('leaves duration and skipped out of a phone card', () => {
    render(<RunsTable runs={[run()]} />)
    const cells = [...document.querySelectorAll('tbody tr:first-child td.card-hide')]
    const headers = [...document.querySelectorAll('thead th')].map((th) => th.textContent)
    const all = [...document.querySelectorAll('tbody tr:first-child td')]
    expect(cells.map((td) => headers[all.indexOf(td)])).toEqual(['Duration', 'Skip'])
  })

  it('shows the pipeline column only when asked', () => {
    const { rerender } = render(<RunsTable runs={[run()]} />)
    expect(screen.queryByText('Pipeline')).toBeNull()

    rerender(<RunsTable runs={[run()]} showPipeline />)
    expect(screen.getByText('Pipeline')).toBeInTheDocument()
    expect(screen.getByText('Demo')).toBeInTheDocument()
  })

  it('sets pipeline names in the UI face and times as short mono dates', () => {
    // UX-09: names were mono, the column took 60% of the table, and times carried seconds.
    render(<RunsTable runs={[run()]} showPipeline />)
    expect(screen.getByText('Demo').closest('td')).toHaveClass('pipeline-cell')
    expect(screen.getByText('Demo').closest('td')).not.toHaveClass('mono')
    const started = screen.getAllByRole('cell')[3]
    expect(started).toHaveClass('when')
    expect(started.textContent).not.toMatch(/2026/)
  })

  it("links a run's pipeline without toggling the row", () => {
    // UX-13: the name was plain text, so run -> pipeline meant the sidebar and a search by eye.
    render(<RunsTable runs={[run()]} showPipeline />)
    const link = screen.getByRole('link', { name: 'Demo' })
    expect(link).toHaveAttribute('href', '/pipelines/p1')
    fireEvent.click(link)
    expect(screen.queryByText(/worker w1/)).toBeNull()
  })

  it("names a run's pipeline without a link for someone who can't open pipelines", () => {
    // #138: runs:view doesn't imply pipelines:view, so the link led to a page they can't open.
    signInAs(['runs:view'])
    render(<RunsTable runs={[run()]} showPipeline />)
    expect(screen.getByText('Demo')).toBeInTheDocument()
    expect(screen.queryByRole('link', { name: 'Demo' })).toBeNull()
  })

  it('names the job that started a run in a column of its own, linked to that job run', () => {
    const inJob = run({ job_run_id: 'jr1', job: { id: 'j1', name: 'nightly' } })
    render(<RunsTable runs={[inJob, run({ id: 'r2' })]} showPipeline />)
    expect(screen.getByRole('columnheader', { name: 'Job' })).toHaveClass('card-hide')
    const cells = document.querySelectorAll('td.job-cell')
    expect(cells[0]).toHaveClass('card-hide')
    const link = within(cells[0] as HTMLElement).getByRole('link', { name: 'nightly' })
    expect(link).toHaveAttribute('href', '/jobs/j1/runs/jr1')
    expect(cells[1]).toHaveTextContent(/^—$/)
    // The link opens the job run; it never toggles the row.
    fireEvent.click(link)
    expect(screen.queryByText(/worker w1/)).toBeNull()
    // An opened row spans the column too.
    fireEvent.click(screen.getAllByText('Succeeded')[0])
    expect(document.querySelector('td[colspan]')).toHaveAttribute('colspan', '8')
  })

  it("says the job under the pipeline's name too, for a phone's cards, which hide the column", () => {
    const inJob = run({ job_run_id: 'jr1', job: { id: 'j1', name: 'nightly' } })
    render(<RunsTable runs={[inJob, run({ id: 'r2' })]} showPipeline />)
    const cells = document.querySelectorAll('td.pipeline-cell')
    expect(cells[0].querySelector('.job-note')).toHaveTextContent('job nightly')
    expect(cells[1].querySelector('.job-note')).toBeNull()
  })

  it("names a run's job without a link for someone who can't open jobs", () => {
    signInAs(['runs:view'])
    render(<RunsTable runs={[run({ job_run_id: 'jr1', job: { id: 'j1', name: 'nightly' } })]} showPipeline />)
    expect(document.querySelector('td.job-cell')).toHaveTextContent('nightly')
    expect(screen.queryByRole('link', { name: 'nightly' })).toBeNull()
  })

  it('scrolls the table inside its own wrapper', () => {
    // UX-17: without a wrapper a wide table scrolled the whole content pane sideways at 375px.
    render(<RunsTable runs={[run()]} />)
    expect(document.querySelector('table.grid')?.parentElement).toHaveClass('table-scroll')
  })

  it('marks a time as the queue time when the run never started', () => {
    // UX-23: Started fell back to queued_at with nothing saying so.
    render(<RunsTable runs={[run({ status: 'QUEUED', started_at: null, completed_at: null })]} />)
    const cell = screen.getAllByRole('cell')[1]
    expect(cell).toHaveTextContent(/queued, not started yet$/)
  })

  it('says a canceled run never started, and one that failed before reading that it ended there', () => {
    const { unmount } = render(<RunsTable runs={[run({ status: 'CANCELED', started_at: null })]} />)
    expect(screen.getAllByRole('cell')[1]).toHaveTextContent(/queued, never started$/)
    unmount()
    // A run gets its start when it begins reading: one that failed while connecting has none.
    render(<RunsTable runs={[run({ status: 'FAILED', started_at: null })]} />)
    expect(screen.getAllByRole('cell')[1]).toHaveTextContent(/queued, ended before it began reading$/)
  })

  it('labels only the phases the run reached', () => {
    // UX-24: a run that never started read "— queue wait / — extract + stage / — merge".
    render(
      <RunsTable
        runs={[
          run({
            status: 'CONFIG_ERROR',
            started_at: null,
            staged_at: null,
            completed_at: '2026-08-08T10:00:01Z',
          }),
        ]}
      />,
    )
    fireEvent.click(screen.getByText('Config error'))
    expect(screen.queryByText(/queue wait|extract \+ stage|merge$/)).toBeNull()
  })

  it('renders record counts, using a dash for zero', () => {
    render(<RunsTable runs={[run({ records_extracted: 0, records_written: 5, records_skipped: 0 })]} />)
    expect(screen.getByText('5')).toBeInTheDocument()
    expect(screen.getAllByText('—').length).toBeGreaterThan(0)
  })

  it('shows a real zero for what a succeeded run extracted and wrote', () => {
    // `|| '—'` made an empty-but-successful run look the same as one that never got there.
    // A failed run's zero stays a dash: its counts default to 0 whether or not it reached
    // the phase, so there a zero says nothing.
    const cells = (status: string) => {
      const { container, unmount } = render(
        <RunsTable
          runs={[
            run({ status, records_extracted: 0, records_written: 0, records_skipped: 0 } as Partial<Run>),
          ]}
        />,
      )
      const texts = [...container.querySelectorAll('td.num')].map((c) => c.textContent)
      unmount()
      return texts
    }
    expect(cells('SUCCEEDED')).toEqual(['0', '0', '—'])
    expect(cells('FAILED')).toEqual(['—', '—', '—'])
  })

  it('shows where a run in flight is, and nothing for a finished one', () => {
    render(
      <RunsTable
        runs={[
          run({ id: 'a', status: 'MERGING', completed_at: null }),
          run({ id: 'b', status: 'SUCCEEDED' }),
        ]}
      />,
    )
    const bars = screen.getAllByRole('progressbar')
    expect(bars).toHaveLength(1)
    expect(bars[0]).toHaveAttribute('aria-valuetext', 'Merging, step 5 of 5')
  })

  it('expands a row to reveal detail, and collapses it again', () => {
    render(<RunsTable runs={[run()]} />)
    expect(screen.queryByText(/worker w1/)).toBeNull()

    fireEvent.click(screen.getByText('Succeeded'))
    expect(screen.getByText(/worker w1/)).toBeInTheDocument()

    fireEvent.click(screen.getByText('Succeeded'))
    expect(screen.queryByText(/worker w1/)).toBeNull()
  })

  it("copies a run's id and its whole error, and says so beside the buttons", async () => {
    // #291: both were select-by-hand inside the expanded row.
    const writeText = vi.fn().mockResolvedValue(undefined)
    vi.stubGlobal('navigator', { ...navigator, clipboard: { writeText } })
    render(<RunsTable runs={[run({ status: 'FAILED', error_message: 'boom\nTraceback: line 1' })]} />)
    fireEvent.click(screen.getByRole('button', { expanded: false }))
    const status = screen.getByRole('status')
    expect(status).toBeEmptyDOMElement()

    fireEvent.click(screen.getByRole('button', { name: 'Copy run id' }))
    await waitFor(() => expect(status).toHaveTextContent('Run id copied to the clipboard.'))
    expect(writeText).toHaveBeenLastCalledWith('r1')

    fireEvent.click(screen.getByRole('button', { name: 'Copy error' }))
    await waitFor(() => expect(status).toHaveTextContent('Error copied to the clipboard.'))
    expect(writeText).toHaveBeenLastCalledWith('boom\nTraceback: line 1')
    vi.unstubAllGlobals()
  })

  it('offers no error to copy for a run without one, and says when a copy is refused', async () => {
    vi.stubGlobal('navigator', {
      ...navigator,
      clipboard: { writeText: vi.fn().mockRejectedValue(new Error('denied')) },
    })
    render(<RunsTable runs={[run()]} />)
    fireEvent.click(screen.getByRole('button', { expanded: false }))
    expect(screen.queryByRole('button', { name: 'Copy error' })).toBeNull()
    fireEvent.click(screen.getByRole('button', { name: 'Copy run id' }))
    await waitFor(() =>
      expect(screen.getByRole('status')).toHaveTextContent(
        'Could not copy the run id. Select it and copy it.',
      ),
    )
    vi.unstubAllGlobals()
  })

  it('shows only one expanded row at a time', () => {
    render(<RunsTable runs={[run(), run({ id: 'r2', worker_id: 'w2' })]} />)
    const rows = screen.getAllByText('Succeeded')

    fireEvent.click(rows[0])
    expect(screen.getByText(/worker w1/)).toBeInTheDocument()

    fireEvent.click(rows[1])
    expect(screen.getByText(/worker w2/)).toBeInTheDocument()
    expect(screen.queryByText(/worker w1/)).toBeNull()
  })

  it('surfaces the error message for a failed run', () => {
    render(<RunsTable runs={[run({ status: 'FAILED', error_message: 'boom: connection refused' })]} />)
    fireEvent.click(screen.getByText('Failed'))
    expect(screen.getByText(/connection refused/)).toBeInTheDocument()
  })

  it('leads a failure with its verdict and folds the traceback away', () => {
    // UX-08: the actionable line was the last of a 12-line traceback, and nothing said
    // whether the run would be retried.
    const trace =
      'Traceback (most recent call last):\n  File "x.py", line 1, in run\n    go()\n' +
      'ferryman.errors.PipelineConfigError: logical decoding requires wal_level >= logical\n'
    render(<RunsTable runs={[run({ status: 'CONFIG_ERROR', error_message: trace })]} />)
    fireEvent.click(screen.getByText('Config error'))
    expect(screen.getByText('logical decoding requires wal_level >= logical')).toHaveClass('err-headline')
    expect(screen.getByText(/won't be retried/)).toBeInTheDocument()
    const details = screen.getByText('Details').closest('details')
    expect(details).not.toHaveAttribute('open')
    expect(details?.querySelector('pre')?.textContent).toBe(trace)
  })

  it('says what a queued run waits on, where a failed run says whether it is retried', () => {
    render(
      <RunsTable
        runs={[
          run({
            status: 'QUEUED',
            waiting_on: { connection_id: 'c1', connection_name: 'Orders DB', limit: 2, reason: 'limit' },
          }),
        ]}
      />,
    )
    fireEvent.click(screen.getByText('Queued'))
    expect(screen.getByText('Waiting: Orders DB runs at most 2 at once')).toHaveClass('muted')
  })

  it('shows a queued run its connection holds as paused, and says which connection', () => {
    render(
      <RunsTable
        runs={[
          run({
            status: 'QUEUED',
            waiting_on: { connection_id: 'c1', connection_name: 'Orders DB', limit: null, reason: 'paused' },
          }),
        ]}
      />,
    )
    expect(screen.queryByText('Queued')).toBeNull()
    const pill = screen.getByText('Paused')
    expect(pill).toHaveClass('pill', 'paused')
    fireEvent.click(pill)
    expect(screen.getByText('Waiting: Orders DB is paused')).toBeInTheDocument()
  })

  it('shows one held by a disabled connection as disabled', () => {
    render(
      <RunsTable
        runs={[
          run({
            status: 'QUEUED',
            waiting_on: {
              connection_id: 'c1',
              connection_name: 'Orders DB',
              limit: null,
              reason: 'disabled',
            },
          }),
        ]}
      />,
    )
    expect(screen.getByText('Disabled')).toHaveClass('pill', 'disabled')
  })

  it('says nothing more of a queued run that waits on no limit', () => {
    render(<RunsTable runs={[run({ status: 'QUEUED', waiting_on: null })]} />)
    fireEvent.click(screen.getByText('Queued'))
    expect(screen.queryByText(/^Waiting:/)).toBeNull()
  })

  it('shows the attempt count and retry state of a failed run', () => {
    render(
      <RunsTable runs={[run({ status: 'FAILED', attempt: 4, retry: 'exhausted', error_message: 'x' })]} />,
    )
    expect(screen.getByText(/attempt 4 of 4/)).toBeInTheDocument()
    fireEvent.click(screen.getByText('Failed'))
    expect(screen.getByText('Attempt 4 of 4 · retries exhausted')).toBeInTheDocument()
    expect(screen.queryByText('Details')).toBeNull()
  })

  it("gives no attempt total for a run past the pipeline's current limit", () => {
    render(
      <RunsTable
        runs={[
          run({ status: 'FAILED', attempt: 4, max_attempts: null, retry: 'exhausted', error_message: 'x' }),
        ]}
      />,
    )
    expect(screen.getByText(/· attempt 4$/)).toBeInTheDocument()
    expect(screen.queryByText(/ of /)).toBeNull()
  })

  it('renders checkpoint data when present', () => {
    render(<RunsTable runs={[run({ checkpoint_data: { cursor_column: 'updated_at' } })]} />)
    fireEvent.click(screen.getByText('Succeeded'))
    expect(screen.getByText(/cursor_column/)).toBeInTheDocument()
  })

  // UX-21: a status filter that matched nothing said "No runs yet."
  it('says the filters matched nothing, and offers to clear them', () => {
    const clear = vi.fn()
    render(<RunsTable runs={[]} onClearFilters={clear} />)
    expect(screen.queryByText('No runs yet')).toBeNull()
    expect(screen.getByText(/No runs match these filters/)).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: 'Clear filters' }))
    expect(clear).toHaveBeenCalled()
  })

  it('renders an empty table without crashing', () => {
    render(<RunsTable runs={[]} />)
    expect(screen.getByText('Status')).toBeInTheDocument()
  })
})

describe('RunsTable cancel', () => {
  afterEach(() => vi.restoreAllMocks())

  const open = () => fireEvent.click(screen.getByText('Running'))

  it('offers Cancel on an active run, behind a confirm', async () => {
    const cancel = vi.spyOn(api, 'cancelRun').mockResolvedValue(run({ status: 'CANCELED' }))
    const done = vi.fn()
    render(<RunsTable runs={[run({ status: 'RUNNING', completed_at: null })]} onCanceled={done} />)
    open()
    fireEvent.click(screen.getByRole('button', { name: 'Cancel run' }))
    expect(cancel).not.toHaveBeenCalled()
    fireEvent.click(screen.getByRole('button', { name: 'Cancel this run' }))
    await waitFor(() => expect(cancel).toHaveBeenCalledWith('r1'))
    await waitFor(() => expect(done).toHaveBeenCalled())
  })

  it('shows why a cancel was refused', async () => {
    vi.spyOn(api, 'cancelRun').mockRejectedValue(new ApiError(409, 'The run has already finished'))
    render(<RunsTable runs={[run({ status: 'RUNNING', completed_at: null })]} onCanceled={() => {}} />)
    open()
    fireEvent.click(screen.getByRole('button', { name: 'Cancel run' }))
    fireEvent.click(screen.getByRole('button', { name: 'Cancel this run' }))
    expect(await screen.findByText('The run has already finished')).toBeInTheDocument()
  })

  it('offers no Cancel on finished runs or without a handler', () => {
    const { rerender } = render(<RunsTable runs={[run({ status: 'RUNNING' })]} />)
    open()
    expect(screen.queryByRole('button', { name: 'Cancel run' })).toBeNull()
    rerender(<RunsTable runs={[run({ status: 'SUCCEEDED' })]} onCanceled={() => {}} />)
    fireEvent.click(screen.getByText('Succeeded'))
    expect(screen.queryByRole('button', { name: 'Cancel run' })).toBeNull()
  })
})

describe('RunsTable keyboard access', () => {
  it('expands a run from a real button that reports its state', () => {
    // M-24: only the <tr> was clickable, so run details (errors, Cancel) were mouse-only.
    render(<RunsTable runs={[run({ status: 'FAILED', error_message: 'boom' })]} />)
    const toggle = screen.getByRole('button', { name: /Failed/ })
    expect(toggle).toHaveAttribute('aria-expanded', 'false')
    fireEvent.click(toggle)
    expect(toggle).toHaveAttribute('aria-expanded', 'true')
    expect(screen.getByText('boom')).toBeInTheDocument()
    fireEvent.click(toggle)
    expect(screen.queryByText('boom')).toBeNull()
  })
})

describe('RunsTable source statistics', () => {
  it("shows what the source said of its size in a run's expanded row", () => {
    render(<RunsTable runs={[run({ source_stats: { documents: 1204, size_kb: 2048 } })]} />)
    fireEvent.click(screen.getByText('Succeeded'))
    expect(screen.getByText('Source when this run read it')).toBeInTheDocument()
    expect(screen.getByText('1,204 documents · 2.0 MB')).toBeInTheDocument()
  })

  it('shows no section for a run whose source said nothing', () => {
    render(<RunsTable runs={[run({ source_stats: null })]} />)
    fireEvent.click(screen.getByText('Succeeded'))
    expect(screen.queryByText('Source when this run read it')).toBeNull()
  })
})

describe('RunsTable schema changes', () => {
  const changed = run({
    schema_changes: [
      { column: 'email', change: 'added', to: 'text' },
      { column: 'legacy', change: 'no_longer_in_source' },
    ],
  })

  it('lists what a run changed in its expanded row, each column name in bold', () => {
    render(<RunsTable runs={[changed]} />)
    fireEvent.click(screen.getByText('Succeeded'))
    expect(screen.getByText('Schema changes')).toBeInTheDocument()
    const items = screen.getAllByRole('listitem').map((li) => li.textContent)
    expect(items).toEqual(['Column email added (text)', 'Column legacy no longer in the source'])
    expect(screen.getByText('email').tagName).toBe('STRONG')
  })

  it('marks the row of a run that changed the schema, and no other', () => {
    render(<RunsTable runs={[changed, run({ id: 'r2', schema_changes: null })]} />)
    expect(screen.getAllByText('Schema changed')).toHaveLength(1)
  })

  it('shows no changes section for a run that changed nothing', () => {
    render(<RunsTable runs={[run({ schema_changes: null })]} />)
    fireEvent.click(screen.getByText('Succeeded'))
    expect(screen.queryByText('Schema changes')).toBeNull()
    expect(screen.queryByText('Schema changed')).toBeNull()
  })

  it('shows a run opened from the start when it is named', () => {
    render(<RunsTable runs={[changed]} openId={changed.id} />)
    expect(screen.getByText('Schema changes')).toBeInTheDocument()
  })
})
