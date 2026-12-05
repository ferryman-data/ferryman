import { render, screen, waitFor, within } from '@testing-library/react'
import { MemoryRouter } from 'react-router-dom'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { api, ApiError, type Process, type Processes as Answer, type QueueWait } from '../api/client'
import { expectCardLabels } from '../test/cards'
import { signInAs } from '../test/signIn'
import Processes from './Processes'

beforeEach(() => signInAs('ADMIN'))
afterEach(() => vi.restoreAllMocks())

const at = '2026-12-03T12:00:00Z'

const proc = (over: Partial<Process> & { id: string }): Process => ({
  role: 'WORKER',
  name: over.id,
  version: '0.63.0',
  started_at: '2026-12-03T09:00:00Z',
  last_seen_at: '2026-12-03T11:59:50Z',
  responding: true,
  memory_bytes: 91226112,
  cpu_percent: 1.5,
  last_tick_at: null,
  tick_seconds: null,
  tick_errors: null,
  work: [],
  ...over,
})

const run = {
  kind: 'pipeline' as const,
  run_id: 'r1',
  status: 'MERGING',
  since: '2026-12-03T11:58:00Z',
  pipeline_id: 'p1',
  pipeline_name: 'orders',
  job_id: null,
  job_name: null,
  job_run_id: null,
  step_name: null,
}

const answer = (over: Partial<Answer> = {}): Answer => ({
  checked_at: at,
  silent_after_seconds: 90,
  processes: [
    proc({
      id: 'scheduler-0',
      role: 'SCHEDULER',
      last_tick_at: '2026-12-03T11:59:57Z',
      tick_seconds: 0.042,
      tick_errors: 2,
    }),
    proc({ id: 'worker-0', work: [run] }),
    proc({ id: 'worker-1' }),
    proc({ id: 'worker-2', responding: false, last_seen_at: '2026-12-03T11:40:00Z' }),
  ],
  queue: {
    waiting: 3,
    oldest_waiting_since: '2026-12-03T11:55:00Z',
    running: 1,
    sql_steps_waiting: 1,
    sql_steps_running: 0,
    alerts_pending: 0,
    oldest_pending_alert_since: null,
  },
  ...over,
})

const noWait: QueueWait = { checked_at: '2026-12-03T12:00:00Z', hours: [] }

function open(result: Answer | Error = answer(), wait: QueueWait | Error = noWait) {
  const asked = vi.spyOn(api, 'queueWait')
  if (wait instanceof Error) asked.mockRejectedValue(wait)
  else asked.mockResolvedValue(wait)
  const call = vi.spyOn(api, 'processes')
  if (result instanceof Error) call.mockRejectedValue(result)
  else call.mockResolvedValue(result)
  render(
    <MemoryRouter>
      <Processes />
    </MemoryRouter>,
  )
  return call
}

const row = (name: string) => screen.getByText(name).closest('tr')!

describe('Processes', () => {
  it('lists each process with its role, whether it responds and what it is doing', async () => {
    open()

    await screen.findByText('scheduler-0')
    expect(within(row('scheduler-0')).getByText('Scheduler')).toBeInTheDocument()
    expect(within(row('scheduler-0')).getByRole('img', { name: 'Running' })).toBeInTheDocument()
    expect(
      within(row('scheduler-0')).getByText('Last tick 3s ago, took 42 ms · 2 failed ticks since it started'),
    ).toBeInTheDocument()
    expect(within(row('worker-0')).getByRole('link', { name: 'orders' })).toHaveAttribute(
      'href',
      '/pipelines/p1',
    )
    expect(row('worker-0')).toHaveTextContent('orders · Merging, started 2m 0s ago')
    expect(within(row('worker-1')).getByText('Idle')).toBeInTheDocument()
    expect(within(row('worker-1')).getByText('87 MB')).toBeInTheDocument()
    expect(within(row('worker-1')).getByText('1.5%')).toBeInTheDocument()
    expect(within(row('worker-2')).getByRole('img', { name: 'Not responding' })).toBeInTheDocument()
    expect(row('worker-2')).toHaveTextContent('20m 0s ago')
  })

  it('says a worker that went silent still holds its run, not for how long it has run', async () => {
    open(answer({ processes: [proc({ id: 'worker-0', responding: false, work: [run] })] }))

    await screen.findByText('worker-0')
    expect(row('worker-0')).toHaveTextContent('Still holds orders')
    expect(row('worker-0')).not.toHaveTextContent('started')
  })

  it('says only the status of a run that has not started', async () => {
    open(
      answer({
        processes: [proc({ id: 'worker-0', work: [{ ...run, status: 'CLAIMED', since: null }] })],
      }),
    )

    await screen.findByText('worker-0')
    expect(row('worker-0')).toHaveTextContent('orders · Claimed10s ago')
  })

  it('sends no poll while a request is still unanswered', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true })
    try {
      const call = open()
      await screen.findByText('scheduler-0')
      let settle: (a: Answer) => void = () => {}
      call.mockReturnValue(new Promise<Answer>((resolve) => (settle = resolve)))

      await vi.advanceTimersByTimeAsync(5000)
      expect(call).toHaveBeenCalledTimes(2)
      await vi.advanceTimersByTimeAsync(15000)
      expect(call).toHaveBeenCalledTimes(2)

      settle(answer({ processes: [proc({ id: 'worker-9' })] }))
      await screen.findByText('worker-9')
      await vi.advanceTimersByTimeAsync(5000)
      expect(call).toHaveBeenCalledTimes(3)
    } finally {
      vi.useRealTimers()
    }
  })

  it('polls on after Refresh superseded a request that never answers', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true })
    try {
      const call = open()
      await screen.findByText('scheduler-0')
      call.mockReturnValueOnce(new Promise<Answer>(() => {}))
      await vi.advanceTimersByTimeAsync(5000)
      expect(call).toHaveBeenCalledTimes(2)

      call.mockResolvedValue(answer({ processes: [proc({ id: 'worker-9' })] }))
      screen.getByRole('button', { name: /Refresh/ }).click()
      await screen.findByText('worker-9')
      await vi.advanceTimersByTimeAsync(5000)
      expect(call).toHaveBeenCalledTimes(4)
    } finally {
      vi.useRealTimers()
    }
  })

  it('asks again after a first request that failed', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true })
    try {
      const call = open(new ApiError(503, 'unavailable'))
      await screen.findByRole('alert')
      call.mockResolvedValue(answer())

      await vi.advanceTimersByTimeAsync(5000)
      await screen.findByText('scheduler-0')
      expect(screen.queryByRole('alert')).not.toBeInTheDocument()
    } finally {
      vi.useRealTimers()
    }
  })

  it('counts what responds and what waits, in the figures over the list', async () => {
    open()

    await screen.findByText('scheduler-0')
    const card = (label: string) => screen.getByText(label).closest('.cell') as HTMLElement
    expect(card('Schedulers')).toHaveTextContent('1responding')
    expect(card('Workers')).toHaveTextContent('21 busy · 1 not responding')
    expect(card('Waiting for a worker')).toHaveTextContent('4oldest for 5m 0s · 1 running')
    expect(card('Alerts to send')).toHaveTextContent('0none waiting')
  })

  it('says what the page cannot see, and when a process counts as not responding', async () => {
    open()

    expect(
      await screen.findByText(/not responding after 90 seconds without a heartbeat.*can't show that the API/),
    ).toBeInTheDocument()
  })

  it('warns when no scheduler responds', async () => {
    open(answer({ processes: [proc({ id: 'worker-0' })] }))

    expect(await screen.findByText('No scheduler is responding')).toBeInTheDocument()
    expect(screen.queryByText('No worker is responding')).not.toBeInTheDocument()
  })

  it('names work as text for someone who may not open its page', async () => {
    signInAs(['processes:view', 'runs:view'])
    open()

    await screen.findByText('worker-0')
    expect(row('worker-0')).toHaveTextContent('orders · Merging, started 2m 0s ago')
    expect(within(row('worker-0')).queryByRole('link')).not.toBeInTheDocument()
  })

  it('says so when nothing has reported', async () => {
    open(answer({ processes: [] }))

    expect(await screen.findByText('No scheduler or worker has reported')).toBeInTheDocument()
  })

  it('shows a failed load as an error, with neither rows nor the empty state', async () => {
    open(new ApiError(500, 'boom'))

    expect(await screen.findByRole('alert')).toHaveTextContent('boom')
    expect(screen.queryByText('No scheduler or worker has reported')).not.toBeInTheDocument()
    await waitFor(() => expect(screen.getAllByText('not loaded')).toHaveLength(4))
  })

  it('labels every cell for the phone cards', async () => {
    open()

    await screen.findByText('scheduler-0')
    expectCardLabels(screen.getByRole('table'))
  })

  it('charts how long runs waited for a worker, once any started in the day', async () => {
    open(answer(), {
      checked_at: '2026-12-03T12:00:00Z',
      hours: [
        { at: '2026-12-03T10:00:00Z', runs: 0, median_seconds: null, max_seconds: null },
        { at: '2026-12-03T11:00:00Z', runs: 4, median_seconds: 3, max_seconds: 61 },
      ],
    })

    expect(await screen.findByRole('heading', { level: 2, name: 'Queue wait' })).toBeInTheDocument()
  })

  it('draws no queue wait chart when no run started in the day', async () => {
    open(answer(), {
      checked_at: '2026-12-03T12:00:00Z',
      hours: [{ at: '2026-12-03T11:00:00Z', runs: 0, median_seconds: null, max_seconds: null }],
    })

    await screen.findByText('scheduler-0')
    expect(screen.queryByRole('heading', { name: 'Queue wait' })).toBeNull()
  })

  it('says the queue wait failed to load, and still lists the processes', async () => {
    open(answer(), new Error('boom'))

    expect(await screen.findByRole('alert')).toHaveTextContent(/the queue wait/)
    expect(screen.getByText('scheduler-0')).toBeInTheDocument()
  })
})
