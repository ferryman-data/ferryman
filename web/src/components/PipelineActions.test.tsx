import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { signInAs } from '../test/signIn'
import PipelineActions from './PipelineActions'
import { ApiError, api, type Pipeline } from '../api/client'
import { ToastProvider } from '../toast/ToastContext'

// Actions report through toasts, so every render needs the provider.
const withToasts = (ui: React.ReactElement) => <ToastProvider>{ui}</ToastProvider>

afterEach(() => vi.restoreAllMocks())
beforeEach(() => {
  signInAs('ADMIN')
})

function pipeline(over: Partial<Pipeline> = {}): Pipeline {
  return {
    id: 'p1',
    name: 'Demo',
    description: null,
    source_connection_id: 's',
    destination_connection_id: 'd',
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

describe('PipelineActions', () => {
  it('offers nothing on a pipeline whose connections are for teams the user is not in', () => {
    // #525: they still see it; the API refuses every one of these (require_pipeline_use).
    render(withToasts(<PipelineActions pipeline={pipeline({ usable: false })} onChanged={() => {}} />))
    expect(screen.queryAllByRole('button')).toEqual([])
  })

  // UX-14: every row's buttons were "Run now", "Pause schedule", ... so a screen reader tabbing
  // the Pipelines table heard the same five names over and over.
  it('names each action after its pipeline', () => {
    render(
      withToasts(
        <>
          <PipelineActions pipeline={pipeline()} onChanged={() => {}} />
          <PipelineActions
            pipeline={pipeline({ id: 'p2', name: 'Orders', status: 'DISABLED' })}
            onChanged={() => {}}
          />
        </>,
      ),
    )
    for (const name of [
      'Run Demo now',
      'Pause schedule for Demo',
      'Disable Demo',
      'Delete Demo',
      'Run Orders now',
      'Pause schedule for Orders',
      'Enable Orders',
      'Delete Orders',
    ]) {
      expect(screen.getByRole('button', { name })).toBeInTheDocument()
    }
  })

  it('offers Pause while active and Resume while paused', () => {
    const { rerender } = render(withToasts(<PipelineActions pipeline={pipeline()} onChanged={() => {}} />))
    expect(screen.getByRole('button', { name: /pause schedule/i })).toBeTruthy()

    rerender(withToasts(<PipelineActions pipeline={pipeline({ status: 'PAUSED' })} onChanged={() => {}} />))
    expect(screen.getByRole('button', { name: /resume schedule/i })).toBeTruthy()
  })

  it('queues a run and notifies the parent', async () => {
    const trigger = vi.spyOn(api, 'triggerRun').mockResolvedValue({ id: 'r1' } as never)
    const onChanged = vi.fn()
    render(withToasts(<PipelineActions pipeline={pipeline()} onChanged={onChanged} />))

    fireEvent.click(screen.getByRole('button', { name: /run demo now/i }))

    await waitFor(() => expect(onChanged).toHaveBeenCalled())
    expect(trigger).toHaveBeenCalledWith('p1')
    expect(screen.getByText('Demo: run queued')).toBeTruthy()
  })

  it('shows the server message when a run is already in progress', async () => {
    vi.spyOn(api, 'triggerRun').mockRejectedValue(new ApiError(409, 'A run is already in progress'))
    render(withToasts(<PipelineActions pipeline={pipeline()} onChanged={() => {}} />))

    fireEvent.click(screen.getByRole('button', { name: /run demo now/i }))

    await waitFor(() => expect(screen.getByText('Demo: A run is already in progress')).toBeTruthy())
  })

  it('resumes a paused pipeline', async () => {
    const resume = vi.spyOn(api, 'resumePipeline').mockResolvedValue(pipeline() as never)
    const onChanged = vi.fn()
    render(withToasts(<PipelineActions pipeline={pipeline({ status: 'PAUSED' })} onChanged={onChanged} />))

    fireEvent.click(screen.getByRole('button', { name: /resume schedule/i }))

    await waitFor(() => expect(onChanged).toHaveBeenCalled())
    expect(resume).toHaveBeenCalledWith('p1')
  })
})

describe('PipelineActions — disable', () => {
  it('disables an active pipeline', async () => {
    const disable = vi.spyOn(api, 'disablePipeline').mockResolvedValue(pipeline() as never)
    const onChanged = vi.fn()
    render(withToasts(<PipelineActions pipeline={pipeline()} onChanged={onChanged} />))

    fireEvent.click(screen.getByRole('button', { name: 'Disable Demo' }))

    await waitFor(() => expect(onChanged).toHaveBeenCalled())
    expect(disable).toHaveBeenCalledWith('p1')
  })

  it('blocks run and pause while disabled, and offers enable', () => {
    render(withToasts(<PipelineActions pipeline={pipeline({ status: 'DISABLED' })} onChanged={() => {}} />))

    // #309: aria-disabled, not disabled, so the keyboard reaches the button and its reason.
    const run = screen.getByRole('button', { name: /run demo now/i })
    const pause = screen.getByRole('button', { name: /pause schedule/i })
    for (const button of [run, pause]) {
      expect(button).toHaveAttribute('aria-disabled', 'true')
      expect(button).not.toBeDisabled()
      expect(button).toHaveAccessibleDescription('Pipeline is disabled')
    }
    expect(screen.getByRole('button', { name: 'Enable Demo' })).toBeTruthy()
  })

  it('blocks Delete on a step of a job, and says which job', () => {
    const step = pipeline({ job: { id: 'j1', name: 'nightly' } })
    render(withToasts(<PipelineActions pipeline={step} onChanged={() => {}} />))
    const remove = screen.getByRole('button', { name: 'Delete Demo' })
    expect(remove).toHaveAttribute('aria-disabled', 'true')
    expect(remove).toHaveAccessibleDescription('A step of the job nightly: take it out of the job first')
    fireEvent.click(remove)
    expect(screen.queryByRole('dialog')).toBeNull()
  })

  it('blocks Run now while a connection holds the pipeline, and says which', () => {
    const held = pipeline({ held_by: { connection_id: 'c1', connection_name: 'Orders DB', state: 'PAUSED' } })
    render(withToasts(<PipelineActions pipeline={held} onChanged={() => {}} />))

    const run = screen.getByRole('button', { name: /run demo now/i })
    expect(run).toHaveAttribute('aria-disabled', 'true')
    expect(run).toHaveAccessibleDescription('Orders DB is paused: nothing runs through it')
    // The pipeline's own schedule can still be paused or resumed: that is its own state.
    expect(screen.getByRole('button', { name: /pause schedule/i })).not.toHaveAttribute('aria-disabled')
  })

  it('does not ask for a run a held connection would refuse', () => {
    const trigger = vi.spyOn(api, 'triggerRun').mockResolvedValue({} as never)
    const held = pipeline({
      held_by: { connection_id: 'c1', connection_name: 'Orders DB', state: 'DISABLED' },
    })
    render(withToasts(<PipelineActions pipeline={held} onChanged={() => {}} />))

    fireEvent.click(screen.getByRole('button', { name: /run demo now/i }))

    expect(trigger).not.toHaveBeenCalled()
  })

  it('does nothing when a blocked action is activated', () => {
    const trigger = vi.spyOn(api, 'triggerRun').mockResolvedValue({} as never)
    render(withToasts(<PipelineActions pipeline={pipeline({ status: 'DISABLED' })} onChanged={() => {}} />))

    fireEvent.click(screen.getByRole('button', { name: /run demo now/i }))

    expect(trigger).not.toHaveBeenCalled()
  })

  it('enables a disabled pipeline', async () => {
    const enable = vi.spyOn(api, 'enablePipeline').mockResolvedValue(pipeline() as never)
    const onChanged = vi.fn()
    render(withToasts(<PipelineActions pipeline={pipeline({ status: 'DISABLED' })} onChanged={onChanged} />))

    fireEvent.click(screen.getByRole('button', { name: 'Enable Demo' }))

    await waitFor(() => expect(onChanged).toHaveBeenCalled())
    expect(enable).toHaveBeenCalledWith('p1')
  })
})

describe('PipelineActions — delete', () => {
  it('opens the modal and deletes without dropping the table', async () => {
    const del = vi.spyOn(api, 'deletePipeline').mockResolvedValue(undefined)
    const onDeleted = vi.fn()
    render(withToasts(<PipelineActions pipeline={pipeline()} onChanged={() => {}} onDeleted={onDeleted} />))

    fireEvent.click(screen.getByRole('button', { name: 'Delete Demo' }))
    fireEvent.click(screen.getByRole('button', { name: 'Delete' }))

    await waitFor(() => expect(del).toHaveBeenCalledWith('p1', false))
    await waitFor(() => expect(onDeleted).toHaveBeenCalled())
  })

  it('says a delete succeeded even when it left something behind, and keeps that on screen', async () => {
    vi.spyOn(api, 'deletePipeline').mockResolvedValue({
      warnings: ['Replication slot for Demo could not be dropped: it is in use'],
    })
    const onDeleted = vi.fn()
    render(withToasts(<PipelineActions pipeline={pipeline()} onChanged={() => {}} onDeleted={onDeleted} />))

    fireEvent.click(screen.getByRole('button', { name: 'Delete Demo' }))
    fireEvent.click(screen.getByRole('button', { name: 'Delete' }))

    expect(await screen.findByRole('status')).toHaveTextContent('Demo: deleted')
    expect(screen.getByRole('alert')).toHaveTextContent(
      'Demo: Replication slot for Demo could not be dropped: it is in use',
    )
    expect(onDeleted).toHaveBeenCalled()
  })

  it('passes the toggle through and requires the destination table typed exactly', async () => {
    const del = vi.spyOn(api, 'deletePipeline').mockResolvedValue(undefined)
    // A name that is hard to type, and a destination that differs from the source stream.
    const p = pipeline({
      name: 'Orders → DW (EU) ✓',
      writes_to: { namespace: 'analytics', table: 'orders_eu' },
      reads_from: { namespace: 'src', table: 'orders' },
    })
    render(withToasts(<PipelineActions pipeline={p} onChanged={() => {}} />))

    fireEvent.click(screen.getByRole('button', { name: `Delete ${p.name}` }))
    fireEvent.click(screen.getByRole('switch', { name: /destination table/i }))
    expect(screen.getByText('Also drop the destination table (analytics.orders_eu)')).toBeInTheDocument()

    const confirm = screen.getByRole('button', { name: 'Delete' })
    const typed = screen.getByLabelText(/type/i)
    expect(confirm).toBeDisabled()
    for (const wrong of [p.name, 'src.orders', 'Analytics.Orders_EU', 'orders_eu']) {
      fireEvent.change(typed, { target: { value: wrong } })
      expect(confirm).toBeDisabled()
    }
    fireEvent.change(typed, { target: { value: 'analytics.orders_eu' } })
    fireEvent.click(confirm)

    await waitFor(() => expect(del).toHaveBeenCalledWith('p1', true))
  })

  it('asks for the bare table when the destination has no namespace', () => {
    render(
      withToasts(
        <PipelineActions
          pipeline={pipeline({ writes_to: { namespace: null, table: 'orders' } })}
          onChanged={() => {}}
        />,
      ),
    )
    fireEvent.click(screen.getByRole('button', { name: 'Delete Demo' }))
    fireEvent.click(screen.getByRole('switch', { name: /destination table/i }))
    fireEvent.change(screen.getByLabelText(/type/i), { target: { value: 'orders' } })
    expect(screen.getByRole('button', { name: 'Delete' })).toBeEnabled()
  })

  it('shows a server 409 inside the modal', async () => {
    vi.spyOn(api, 'deletePipeline').mockRejectedValue(new Error('run in progress'))
    render(withToasts(<PipelineActions pipeline={pipeline()} onChanged={() => {}} />))

    fireEvent.click(screen.getByRole('button', { name: 'Delete Demo' }))
    fireEvent.click(screen.getByRole('button', { name: 'Delete' }))

    expect(await screen.findByText('run in progress')).toBeInTheDocument()
    expect(screen.getByRole('dialog')).toBeInTheDocument()
  })
})
