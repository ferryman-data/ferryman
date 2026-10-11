import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { MemoryRouter } from 'react-router-dom'
import Pipelines from './Pipelines'
import { api, type Pipeline } from '../api/client'
import { ToastProvider } from '../toast/ToastContext'

afterEach(() => vi.restoreAllMocks())

const navigate = vi.fn()
vi.mock('react-router-dom', async (orig) => {
  const actual = await orig<typeof import('react-router-dom')>()
  return { ...actual, useNavigate: () => navigate }
})

function pipeline(over: Partial<Pipeline> = {}): Pipeline {
  return {
    id: 'p1',
    name: 'Demo',
    description: null,
    source_connection_id: 's1',
    destination_connection_id: 'd1',
    stream: 'orders',
    read_strategy: 'FULL_LOAD',
    write_mode: 'MERGE',
    delete_strategy: 'IGNORE',
    primary_key_columns: ['id'],
    read_config: null,
    schedule_type: 'FIXED_INTERVAL',
    schedule_config: { interval_seconds: 900 },
    status: 'ACTIVE',
    ...over,
  } as Pipeline
}

const renderPage = () =>
  render(
    <MemoryRouter>
      <ToastProvider>
        <Pipelines />
      </ToastProvider>
    </MemoryRouter>,
  )

describe('Pipelines page', () => {
  it('lists pipelines with their configuration', async () => {
    vi.spyOn(api, 'listPipelines').mockResolvedValue([pipeline()])
    renderPage()
    await waitFor(() => expect(screen.getByText('Demo')).toBeInTheDocument())
    expect(screen.getByText('orders')).toBeInTheDocument()
    expect(screen.getByText('FULL_LOAD')).toBeInTheDocument()
    expect(screen.getByText('Active')).toBeInTheDocument()
  })

  it('shows an empty state rather than a bare table', async () => {
    vi.spyOn(api, 'listPipelines').mockResolvedValue([])
    renderPage()
    await waitFor(() => expect(screen.getByText('No pipelines yet')).toBeInTheDocument())
  })

  it('surfaces a load failure instead of looking empty', async () => {
    vi.spyOn(api, 'listPipelines').mockRejectedValue(new Error('503 unavailable'))
    renderPage()
    await waitFor(() => expect(screen.getByText(/503 unavailable/)).toBeInTheDocument())
  })

  it('navigates to the detail page when the row is clicked', async () => {
    vi.spyOn(api, 'listPipelines').mockResolvedValue([pipeline()])
    renderPage()
    await waitFor(() => expect(screen.getByText('Demo')).toBeInTheDocument())

    fireEvent.click(screen.getByText('orders'))
    expect(navigate).toHaveBeenCalledWith('/pipelines/p1')
  })

  it('does not navigate when an action button is clicked', async () => {
    vi.spyOn(api, 'listPipelines').mockResolvedValue([pipeline()])
    renderPage()
    await waitFor(() => expect(screen.getByText('Demo')).toBeInTheDocument())
    navigate.mockClear()

    fireEvent.click(screen.getByLabelText('Pause schedule'))
    expect(navigate).not.toHaveBeenCalled()
  })

  it('renders a disabled pipeline with its own status', async () => {
    vi.spyOn(api, 'listPipelines').mockResolvedValue([pipeline({ status: 'DISABLED' })])
    renderPage()
    await waitFor(() => expect(screen.getByText('Disabled')).toBeInTheDocument())
  })

  it('swaps the list for the wizard when creating', async () => {
    vi.spyOn(api, 'listPipelines').mockResolvedValue([pipeline()])
    vi.spyOn(api, 'listConnections').mockResolvedValue([])
    vi.spyOn(api, 'catalogConnectors').mockResolvedValue([])
    vi.spyOn(api, 'catalogOptions').mockResolvedValue({
      read_strategies: [],
      write_modes: [],
      delete_strategies: [],
      schedule_types: [],
      run_statuses: [],
      constraints: {
        read_strategy_forces_write_mode: {},
        write_mode_requires_read_strategy: {},
        delete_strategy_requires_read_strategy: {},
        delete_strategy_requires_write_mode: {},
        primary_key_required: true,
      },
    })
    renderPage()
    await waitFor(() => expect(screen.getByText('Demo')).toBeInTheDocument())

    fireEvent.click(screen.getByText('+ New pipeline'))
    await waitFor(() => expect(screen.getByText('New pipeline')).toBeInTheDocument())
    expect(screen.queryByText('Demo')).toBeNull()
  })
})

describe('Pipelines empty state', () => {
  // L-23: "No pipelines yet" showed while loading and beside a load error.
  it('says loading, not empty, before the list arrives', () => {
    vi.spyOn(api, 'listPipelines').mockReturnValue(new Promise<never>(() => {}))
    renderPage()
    expect(screen.getByText('Loading…')).toBeInTheDocument()
    expect(screen.queryByText('No pipelines yet')).toBeNull()
  })

  it('does not claim there are none when the load failed', async () => {
    vi.spyOn(api, 'listPipelines').mockRejectedValue(new Error('gateway timeout'))
    renderPage()
    await waitFor(() => expect(screen.getByText(/gateway timeout/)).toBeInTheDocument())
    expect(screen.queryByText('No pipelines yet')).toBeNull()
    expect(screen.queryByText('Loading…')).toBeNull()
  })
})
