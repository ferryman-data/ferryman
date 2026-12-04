import { describe, expect, it } from 'vitest'
import type { Process, Processes } from '../api/client'
import {
  cpuText,
  memoryText,
  span,
  stoppages,
  summary,
  tickErrorsText,
  tickText,
  tickTook,
  workLink,
  workName,
} from './processes'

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

const answer = (processes: Process[], queue: Partial<Processes['queue']> = {}): Processes => ({
  checked_at: at,
  silent_after_seconds: 90,
  processes,
  queue: {
    waiting: 0,
    oldest_waiting_since: null,
    running: 0,
    sql_steps_waiting: 0,
    sql_steps_running: 0,
    alerts_pending: 0,
    oldest_pending_alert_since: null,
    ...queue,
  },
})

describe('span', () => {
  it('is to the second under a minute and coarser as it grows', () => {
    expect(span('2026-12-03T11:59:56Z', at)).toBe('4s')
    expect(span('2026-12-03T11:57:30Z', at)).toBe('2m 30s')
    expect(span('2026-12-03T09:15:00Z', at)).toBe('2h 45m')
    expect(span('2026-12-01T06:00:00Z', at)).toBe('2d 6h')
  })

  it('is never negative, and a dash for no time', () => {
    expect(span('2026-12-03T12:00:05Z', at)).toBe('0s')
    expect(span(null, at)).toBe('—')
  })
})

describe('memory and CPU', () => {
  it('are said in units, CPU to a tenth under ten percent', () => {
    expect(memoryText(proc({ id: 'w' }))).toBe('87 MB')
    expect(cpuText(proc({ id: 'w' }))).toBe('1.5%')
    expect(cpuText(proc({ id: 'w', cpu_percent: 187.4 }))).toBe('187%')
  })

  it('are a dash for a process that could not read them, or that stopped responding', () => {
    expect(memoryText(proc({ id: 'w', memory_bytes: null }))).toBe('—')
    expect(cpuText(proc({ id: 'w', cpu_percent: null }))).toBe('—')
    expect(memoryText(proc({ id: 'w', responding: false }))).toBe('—')
    expect(cpuText(proc({ id: 'w', responding: false }))).toBe('—')
  })
})

describe('a scheduler in words', () => {
  it('says when it last ticked and how long that took', () => {
    const p = proc({ id: 's', role: 'SCHEDULER', last_tick_at: '2026-12-03T11:59:57Z', tick_seconds: 0.042 })
    expect(tickText(p, at)).toBe('Last tick 3s ago, took 42 ms')
    expect(tickTook(2.345)).toBe('2.3 s')
  })

  it('says it is starting before its first tick, and that none finished once one failed', () => {
    expect(tickText(proc({ id: 's', role: 'SCHEDULER', tick_errors: 0 }), at)).toBe('Starting')
    expect(tickText(proc({ id: 's', role: 'SCHEDULER', tick_errors: 2 }), at)).toBe(
      'No tick has finished yet',
    )
  })

  it('counts failed ticks only when there are some', () => {
    expect(tickErrorsText(proc({ id: 's', tick_errors: 0 }))).toBeNull()
    expect(tickErrorsText(proc({ id: 's', tick_errors: 1 }))).toBe('1 failed tick since it started')
    expect(tickErrorsText(proc({ id: 's', tick_errors: 12 }))).toBe('12 failed ticks since it started')
  })
})

describe("a worker's work", () => {
  const run = {
    kind: 'pipeline' as const,
    run_id: 'r1',
    status: 'MERGING',
    since: at,
    pipeline_id: 'p1',
    pipeline_name: 'orders',
    job_id: null,
    job_name: null,
    job_run_id: null,
    step_name: null,
  }
  const step = {
    ...run,
    kind: 'sql_step' as const,
    pipeline_id: null,
    pipeline_name: null,
    job_id: 'j1',
    job_name: 'nightly',
    job_run_id: 'jr1',
    step_name: 'Refresh totals',
  }

  it('is named for its pipeline, or its job and step', () => {
    expect(workName(run)).toBe('orders')
    expect(workName(step)).toBe('nightly: Refresh totals')
  })

  it('leads to the pipeline or the job run, each with the permission that page needs', () => {
    expect(workLink(run)).toEqual({ to: '/pipelines/p1', needs: 'pipelines:view' })
    expect(workLink(step)).toEqual({ to: '/jobs/j1/runs/jr1', needs: 'jobs:view' })
  })
})

describe('summary and stoppages', () => {
  it('counts only the processes that respond, and both queues', () => {
    const s = summary(
      answer(
        [
          proc({ id: 's1', role: 'SCHEDULER' }),
          proc({ id: 's2', role: 'SCHEDULER', responding: false }),
          proc({
            id: 'w1',
            work: [
              {
                kind: 'pipeline',
                run_id: 'r',
                status: 'RUNNING',
                since: at,
                pipeline_id: 'p',
                pipeline_name: 'orders',
                job_id: null,
                job_name: null,
                job_run_id: null,
                step_name: null,
              },
            ],
          }),
          proc({ id: 'w2' }),
          proc({ id: 'w3', responding: false }),
        ],
        { waiting: 3, sql_steps_waiting: 1, running: 1, sql_steps_running: 2 },
      ),
    )
    expect(s).toEqual({
      schedulers: 1,
      silentSchedulers: 1,
      workers: 2,
      silentWorkers: 1,
      busyWorkers: 1,
      waiting: 4,
      running: 3,
    })
  })

  it('says nothing while a scheduler and a worker respond', () => {
    expect(stoppages(answer([proc({ id: 's', role: 'SCHEDULER' }), proc({ id: 'w' })]))).toEqual([])
  })

  it('names each kind of process none of which responds', () => {
    const found = stoppages(answer([proc({ id: 's', role: 'SCHEDULER', responding: false })]))
    expect(found.map((f) => f.title)).toEqual(['No scheduler is responding', 'No worker is responding'])
  })
})
