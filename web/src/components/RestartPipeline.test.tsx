import { fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { RestartButton, RestartNotice } from './RestartPipeline'
import { api, type Pipeline, type RestartPoint } from '../api/client'
import { signInAs } from '../test/signIn'
import { ToastProvider } from '../toast/ToastContext'

afterEach(() => vi.restoreAllMocks())

const pipeline = (over: Partial<Pipeline> = {}): Pipeline =>
  ({
    id: 'p1',
    name: 'orders',
    description: null,
    source_connection_id: 's1',
    destination_connection_id: 'd1',
    stream: 'orders',
    read_strategy: 'INCREMENTAL',
    write_mode: 'MERGE',
    delete_strategy: 'IGNORE',
    primary_key_columns: ['id'],
    read_config: { cursor_column: 'updated_at' },
    schedule_type: 'MANUAL',
    schedule_config: {},
    status: 'ACTIVE',
    ...over,
  }) as Pipeline

const POINTS: RestartPoint[] = [
  {
    run_id: 'r2',
    completed_at: '2026-10-20T10:01:00Z',
    cursor_value: '2026-10-20T10:00:00+00:00',
    cursor_text: '2026-10-20T10:00:00+00:00',
    later_runs: 2,
  },
  {
    run_id: 'r1',
    completed_at: '2026-10-18T10:01:00Z',
    cursor_value: '2026-10-18T10:00:00+00:00',
    cursor_text: '2026-10-18T10:00:00+00:00',
    later_runs: 0,
  },
]

function open(p: Pipeline, points: RestartPoint[] = POINTS) {
  vi.spyOn(api, 'restartPoints').mockResolvedValue(points)
  const set = vi.spyOn(api, 'setRestart').mockResolvedValue({ ...p, restart: { from: 'start', set_at: 'x' } })
  const trigger = vi.spyOn(api, 'triggerRun').mockResolvedValue({} as never)
  const changed = vi.fn()
  render(
    <ToastProvider>
      <RestartButton pipeline={p} onChanged={changed} />
    </ToastProvider>,
  )
  fireEvent.click(screen.getByRole('button', { name: `Restart ${p.name} from…` }))
  return { set, trigger, changed, dialog: screen.getByRole('dialog', { name: `Restart ${p.name}` }) }
}

describe('RestartButton', () => {
  it('restarts from the beginning and runs now', async () => {
    signInAs('ADMIN')
    const { set, trigger, changed, dialog } = open(pipeline())
    expect(within(dialog).getByText('Reads the whole table again.')).toBeInTheDocument()
    fireEvent.click(within(dialog).getByRole('button', { name: 'Restart' }))
    await waitFor(() => expect(changed).toHaveBeenCalled())
    expect(set).toHaveBeenCalledWith('p1', { from: 'start' })
    expect(trigger).toHaveBeenCalledWith('p1')
  })

  it('rewinds to the past watermark chosen, newest offered first', async () => {
    signInAs('ADMIN')
    const { set, dialog } = open(pipeline())
    fireEvent.click(within(dialog).getByLabelText(/A past watermark/))
    const pick = await within(dialog).findByLabelText('Watermark to restart from')
    // The watermark as stored and nothing else: no run's time beside it, no count of runs.
    expect(pick).toHaveTextContent(/^2026-10-20T10:00:00\+00:00$/)
    fireEvent.click(pick)
    const options = await screen.findAllByRole('option')
    expect(options.map((o) => o.textContent)).toEqual([
      '2026-10-20T10:00:00+00:00',
      '2026-10-18T10:00:00+00:00',
    ])
    const option = options[1]
    fireEvent.click(option)
    fireEvent.click(within(dialog).getByRole('switch', { name: 'Run now' }))
    fireEvent.click(within(dialog).getByRole('button', { name: 'Restart' }))
    await waitFor(() => expect(set).toHaveBeenCalledWith('p1', { from: 'run', run_id: 'r1' }))
  })

  it('offers a past watermark only once its list is on screen, and forgets the last choice on reopening', async () => {
    // #312: the run chosen the last time the dialog was open stayed, so on reopening Restart was
    // enabled for a run that was nowhere on screen, before the list arrived or when it failed.
    signInAs('ADMIN')
    const p = pipeline()
    const { dialog, set } = open(p)
    await waitFor(() => expect(within(dialog).getByRole('radio', { name: /A past watermark/ })).toBeEnabled())
    fireEvent.click(within(dialog).getByRole('button', { name: 'Cancel' }))

    vi.spyOn(api, 'restartPoints').mockReturnValue(new Promise(() => {}))
    fireEvent.click(screen.getByRole('button', { name: `Restart ${p.name} from…` }))
    const again = screen.getByRole('dialog', { name: `Restart ${p.name}` })
    const past = within(again).getByRole('radio', { name: /A past watermark/ })

    expect(past).toBeDisabled()
    expect(within(again).getByText('Loading past watermarks…')).toBeInTheDocument()
    fireEvent.click(within(again).getByRole('button', { name: 'Restart' }))
    await waitFor(() => expect(set).toHaveBeenCalledWith('p1', { from: 'start' }))
    expect(set).toHaveBeenCalledTimes(1)
  })

  it('shows a failed load of past watermarks under their choice, and loads them again on request', async () => {
    // #312: the failure showed as the dialog's own error, the choice stayed selectable and led
    // nowhere, and only closing and reopening tried again.
    signInAs('ADMIN')
    const p = pipeline()
    const load = vi.spyOn(api, 'restartPoints').mockRejectedValueOnce(new Error('boom'))
    render(
      <ToastProvider>
        <RestartButton pipeline={p} onChanged={() => {}} />
      </ToastProvider>,
    )
    fireEvent.click(screen.getByRole('button', { name: `Restart ${p.name} from…` }))
    const dialog = screen.getByRole('dialog', { name: `Restart ${p.name}` })

    expect(await within(dialog).findByRole('alert')).toHaveTextContent('boom')
    expect(within(dialog).getByRole('radio', { name: /A past watermark/ })).toBeDisabled()
    expect(within(dialog).getByText('The past watermarks could not be loaded.')).toBeInTheDocument()
    // The beginning is still on offer.
    expect(within(dialog).getByRole('button', { name: 'Restart' })).toBeEnabled()

    load.mockResolvedValue(POINTS)
    fireEvent.click(within(dialog).getByRole('button', { name: 'Try again' }))
    await waitFor(() => expect(within(dialog).getByRole('radio', { name: /A past watermark/ })).toBeEnabled())
    expect(within(dialog).queryByRole('alert')).toBeNull()
  })

  it('says when no run has a watermark to go back to', async () => {
    signInAs('ADMIN')
    const { dialog } = open(pipeline(), [])
    expect(await within(dialog).findByText(/No successful run has left a watermark/)).toBeInTheDocument()
    expect(within(dialog).getByLabelText(/A past watermark/)).toBeDisabled()
  })

  it('offers a CDC pipeline only the beginning, and says a hard delete follows', () => {
    signInAs('ADMIN')
    const restartPoints = vi.spyOn(api, 'restartPoints')
    const { dialog } = open(
      pipeline({ read_strategy: 'CDC', delete_strategy: 'HARD_DELETE', read_config: null }),
    )
    expect(within(dialog).queryByLabelText(/A past watermark/)).toBeNull()
    expect(within(dialog).getByText(/Rows the source no longer has are deleted/)).toBeInTheDocument()
    expect(restartPoints).not.toHaveBeenCalled()
  })

  it("keeps the dialog open with the server's reason and starts no run", async () => {
    signInAs('ADMIN')
    const p = pipeline()
    vi.spyOn(api, 'restartPoints').mockResolvedValue(POINTS)
    vi.spyOn(api, 'setRestart').mockRejectedValue(new Error('Pipeline has a run in progress'))
    const trigger = vi.spyOn(api, 'triggerRun')
    render(
      <ToastProvider>
        <RestartButton pipeline={p} onChanged={vi.fn()} />
      </ToastProvider>,
    )
    fireEvent.click(screen.getByRole('button', { name: 'Restart orders from…' }))
    fireEvent.click(screen.getByRole('button', { name: 'Restart' }))
    expect(await screen.findByText('Pipeline has a run in progress')).toBeInTheDocument()
    expect(screen.getByRole('dialog')).toBeInTheDocument()
    expect(trigger).not.toHaveBeenCalled()
  })

  it("doesn't offer to run now to someone who can't run pipelines", async () => {
    signInAs(['pipelines:view', 'pipelines:update', 'runs:view'])
    const { trigger, changed, dialog } = open(pipeline())
    expect(within(dialog).queryByRole('switch', { name: 'Run now' })).toBeNull()
    fireEvent.click(within(dialog).getByRole('button', { name: 'Restart' }))
    await waitFor(() => expect(changed).toHaveBeenCalled())
    expect(trigger).not.toHaveBeenCalled()
  })
})

describe('RestartNotice', () => {
  const pending = pipeline({
    restart: {
      from: 'run',
      run_id: 'r1',
      cursor_column: 'updated_at',
      cursor_value: '2026-10-18T10:00:00+00:00',
      cursor_text: '2026-10-18T10:00:00+00:00',
      completed_at: '2026-10-18T10:01:00Z',
      set_at: '2026-10-24T10:00:00Z',
    },
  })

  it('says where the next run starts and cancels it', async () => {
    signInAs('ADMIN')
    const cancel = vi.spyOn(api, 'cancelRestart').mockResolvedValue(pipeline())
    const changed = vi.fn()
    render(
      <ToastProvider>
        <RestartNotice pipeline={pending} onChanged={changed} />
      </ToastProvider>,
    )
    expect(screen.getByRole('status')).toHaveTextContent('reads past updated_at 2026-10-18T10:00:00+00:00')
    fireEvent.click(screen.getByRole('button', { name: 'Cancel restart' }))
    await waitFor(() => expect(changed).toHaveBeenCalled())
    expect(cancel).toHaveBeenCalledWith('p1')
  })

  it('offers no cancel for a restart set because a delete may have dropped the table', () => {
    signInAs('ADMIN')
    const left = pipeline({ restart: { from: 'start', set_at: '2026-10-31T10:00:00Z', because: 'table' } })
    render(
      <ToastProvider>
        <RestartNotice pipeline={left} onChanged={vi.fn()} />
      </ToastProvider>,
    )
    expect(screen.getByRole('status')).toHaveTextContent(
      'since a delete that did not finish may have dropped its destination table',
    )
    expect(screen.queryByRole('button', { name: 'Cancel restart' })).not.toBeInTheDocument()
  })

  it('offers no cancel for a restart set because the connection moved', () => {
    signInAs('ADMIN')
    const moved = pipeline({
      restart: { from: 'start', set_at: '2026-10-31T10:00:00Z', because: 'connection' },
    })
    render(
      <ToastProvider>
        <RestartNotice pipeline={moved} onChanged={vi.fn()} />
      </ToastProvider>,
    )
    expect(screen.getByRole('status')).toHaveTextContent(
      'The next run starts from the beginning, since its connection now points somewhere else',
    )
    expect(screen.queryByRole('button', { name: 'Cancel restart' })).not.toBeInTheDocument()
  })

  it('shows nothing without a pending restart, and no cancel to someone who may only look', () => {
    signInAs(['pipelines:view', 'runs:view'])
    const { container, rerender } = render(
      <ToastProvider>
        <RestartNotice pipeline={pipeline()} onChanged={vi.fn()} />
      </ToastProvider>,
    )
    expect(container).toBeEmptyDOMElement()
    rerender(
      <ToastProvider>
        <RestartNotice pipeline={pending} onChanged={vi.fn()} />
      </ToastProvider>,
    )
    expect(screen.getByRole('status')).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'Cancel restart' })).toBeNull()
  })
})
