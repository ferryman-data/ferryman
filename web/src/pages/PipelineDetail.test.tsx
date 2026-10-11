import { act, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { MemoryRouter } from 'react-router-dom'
import PipelineDetail from './PipelineDetail'
import { api, type CatalogOptions, type Connection, type Pipeline, type Run } from '../api/client'
import { ToastProvider } from '../toast/ToastContext'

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
  stream: 'orders',
  read_strategy: 'FULL_LOAD',
  write_mode: 'MERGE',
  delete_strategy: 'SOFT_DELETE',
  primary_key_columns: ['id', 'region'],
  read_config: null,
  schedule_type: 'FIXED_INTERVAL',
  schedule_config: { interval_seconds: 900 },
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
  error_message: null,
  checkpoint_data: null,
} as Run

const options = {
  read_strategies: [],
  write_modes: [],
  delete_strategies: [],
  schedule_types: [],
  run_statuses: [{ value: 'FAILED', description: 'broke' }],
  constraints: {},
} as unknown as CatalogOptions

function stub(over: { pipeline?: Pipeline | null; runs?: Run[]; total?: number } = {}) {
  vi.spyOn(api, 'getPipeline').mockResolvedValue(over.pipeline ?? pipeline)
  const pr = vi
    .spyOn(api, 'pipelineRuns')
    .mockResolvedValue({ items: over.runs ?? [run], total: over.total ?? 1 })
  vi.spyOn(api, 'listConnections').mockResolvedValue([
    { id: 's1', name: 'pg-src', role: 'source', connector: 'postgres', config: {} },
    { id: 'd1', name: 'pg-dst', role: 'destination', connector: 'postgres', config: {} },
  ] as Connection[])
  vi.spyOn(api, 'catalogOptions').mockResolvedValue(options)
  return pr
}

const renderPage = () =>
  render(
    <MemoryRouter>
      <ToastProvider>
        <PipelineDetail />
      </ToastProvider>
    </MemoryRouter>,
  )

describe('PipelineDetail', () => {
  it('shows the pipeline configuration', async () => {
    stub()
    renderPage()
    await waitFor(() => expect(screen.getByText('Demo')).toBeInTheDocument())
    expect(screen.getByText('FULL_LOAD')).toBeInTheDocument()
    expect(screen.getByText('SOFT_DELETE')).toBeInTheDocument()
    // Each key column is its own tag rather than a joined string.
    const tags = [...document.querySelectorAll('.tag.accent')].map((t) => t.textContent)
    expect(tags).toEqual(['id', 'region'])
  })

  it('resolves the source and destination connection names', async () => {
    stub()
    renderPage()
    await waitFor(() => expect(screen.getByText(/pg-src/)).toBeInTheDocument())
    expect(screen.getByText(/pg-dst/)).toBeInTheDocument()
  })

  it('requests only this pipeline runs, paged', async () => {
    const pr = stub()
    renderPage()
    await waitFor(() =>
      expect(pr).toHaveBeenCalledWith('p1', expect.objectContaining({ limit: 10, offset: 0 })),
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
    await waitFor(() => expect(screen.getByLabelText('Run now')).toBeInTheDocument())
    expect(screen.getByLabelText('Delete pipeline')).toBeInTheDocument()
  })

  it('ignores a slow runs page the user has already left', async () => {
    stub({ total: 100 })
    let releasePage2: (v: { items: Run[]; total: number }) => void = () => {}
    vi.spyOn(api, 'pipelineRuns').mockImplementation((_id, p) => {
      const page = (p?.offset ?? 0) / 10 + 1
      if (page === 2) return new Promise((resolve) => (releasePage2 = resolve))
      return Promise.resolve({ items: [{ ...run, id: `r${page}`, records_extracted: page * 100 }], total: 100 })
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
})
