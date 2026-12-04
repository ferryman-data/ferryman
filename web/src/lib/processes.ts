import type { Process, ProcessWork, Processes } from '../api/client'
import { sizeText } from './destinationCatalog'

export const ROLE_LABEL: Record<Process['role'], string> = { SCHEDULER: 'Scheduler', WORKER: 'Worker' }

// A scheduler blue, a worker violet: kinds of thing, as a source and a destination are.
export const ROLE_TONE: Record<Process['role'], string> = { SCHEDULER: 'tone-blue', WORKER: 'tone-violet' }

// How long ago, or for how long, to the second while that says something: a heartbeat is seconds
// old, a worker's run hours. Measured between two of the server's own times, never the browser's
// clock, which may be minutes off the database's.
export function span(fromIso: string | null, toIso: string): string {
  if (!fromIso) return '—'
  const s = Math.max(0, Math.round((new Date(toIso).getTime() - new Date(fromIso).getTime()) / 1000))
  if (!Number.isFinite(s)) return '—'
  if (s < 60) return `${s}s`
  if (s < 3600) return `${Math.floor(s / 60)}m ${s % 60}s`
  if (s < 86400) return `${Math.floor(s / 3600)}h ${Math.floor((s % 3600) / 60)}m`
  return `${Math.floor(s / 86400)}d ${Math.floor((s % 86400) / 3600)}h`
}

// A process's memory and CPU as of its last heartbeat. One that stopped responding has none: the
// last figures it sent say nothing of now.
export function memoryText(p: Process): string {
  return p.responding ? sizeText(p.memory_bytes) : '—'
}

export function cpuText(p: Process): string {
  if (!p.responding || p.cpu_percent === null) return '—'
  return `${p.cpu_percent.toLocaleString('en-US', { maximumFractionDigits: p.cpu_percent < 10 ? 1 : 0 })}%`
}

export function tickTook(seconds: number | null): string | null {
  if (seconds === null) return null
  if (seconds < 1) return `${Math.max(1, Math.round(seconds * 1000)).toLocaleString('en-US')} ms`
  return `${seconds.toLocaleString('en-US', { maximumFractionDigits: 1 })} s`
}

// What a scheduler says of its own loop, in one line.
export function tickText(p: Process, checkedAt: string): string {
  if (!p.last_tick_at) return p.tick_errors ? 'No tick has finished yet' : 'Starting'
  const took = tickTook(p.tick_seconds)
  return `Last tick ${span(p.last_tick_at, checkedAt)} ago${took ? `, took ${took}` : ''}`
}

export function tickErrorsText(p: Process): string | null {
  if (!p.tick_errors) return null
  return `${p.tick_errors.toLocaleString('en-US')} failed ${p.tick_errors === 1 ? 'tick' : 'ticks'} since it started`
}

// What a worker's piece of work is called, and where it leads for someone who may open it.
export function workName(w: ProcessWork): string {
  if (w.kind === 'pipeline') return w.pipeline_name ?? 'A pipeline'
  return `${w.job_name ?? 'A job'}: ${w.step_name ?? 'SQL step'}`
}

export function workLink(w: ProcessWork): { to: string; needs: string } | null {
  if (w.kind === 'pipeline')
    return w.pipeline_id ? { to: `/pipelines/${w.pipeline_id}`, needs: 'pipelines:view' } : null
  return w.job_id && w.job_run_id
    ? { to: `/jobs/${w.job_id}/runs/${w.job_run_id}`, needs: 'jobs:view' }
    : null
}

export const count = (n: number, one: string, many: string) =>
  `${n.toLocaleString('en-US')} ${n === 1 ? one : many}`

// The figures over the list, counted from the server's rows.
export function summary(answer: Processes) {
  const of = (role: Process['role']) => answer.processes.filter((p) => p.role === role)
  const schedulers = of('SCHEDULER')
  const workers = of('WORKER')
  const up = (list: Process[]) => list.filter((p) => p.responding)
  const liveWorkers = up(workers)
  return {
    schedulers: up(schedulers).length,
    silentSchedulers: schedulers.length - up(schedulers).length,
    workers: liveWorkers.length,
    silentWorkers: workers.length - liveWorkers.length,
    busyWorkers: liveWorkers.filter((p) => p.work.length > 0).length,
    waiting: answer.queue.waiting + answer.queue.sql_steps_waiting,
    running: answer.queue.running + answer.queue.sql_steps_running,
  }
}

// What stops work altogether, said above the list: nothing else on the page is as urgent. Said
// of none running, which the page can't know: a process that can't write its report may still work.
export function stoppages(answer: Processes): { title: string; body: string }[] {
  const s = summary(answer)
  const found = []
  if (s.schedulers === 0)
    found.push({
      title: 'No scheduler is responding',
      body: 'With none running, nothing is scheduled or retried, no job moves to its next step and no alert is sent until one is back.',
    })
  if (s.workers === 0)
    found.push({
      title: 'No worker is responding',
      body: 'With none running, runs stay queued until one is back.',
    })
  return found
}
