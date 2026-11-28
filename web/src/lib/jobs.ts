import type { Job, JobRun, JobRunStep, JobStep, JobStepBody } from '../api/client'
import { statusClass } from './runs'
import { MAX_RETRIES } from './schedule'

// What a step is called wherever one is listed: its pipeline's name, or the name its SQL was given.
export function stepName(step: JobStep): string {
  return (step.kind === 'PIPELINE' ? step.pipeline_name : step.name) ?? ''
}

// "3 steps: orders, customers, refresh"; past three, the first two and a count.
export function stepsText(steps: JobStep[]): string {
  const names = steps.map(stepName)
  const shown = names.length <= 3 ? names : [...names.slice(0, 2), `${names.length - 2} more`]
  return shown.join(', ')
}

// A step of a job run: a run's own color once it has one, grey before the job run reaches it and
// when it never did.
export function stepStatusClass(status: string): string {
  return status === 'PENDING' || status === 'NOT_RUN' ? 'pill canceled' : statusClass(status)
}

export function stepStatusLabel(status: string): string {
  if (status === 'PENDING') return 'Waiting'
  if (status === 'NOT_RUN') return 'Not run'
  if (status === 'CONFIG_ERROR') return 'Error'
  const s = status.replace(/_/g, ' ').toLowerCase()
  return s.charAt(0).toUpperCase() + s.slice(1)
}

// A job run has four statuses, each a run status's color: RUNNING, SUCCEEDED, FAILED, CANCELED.
export const jobRunActive = (run: Pick<JobRun, 'status'>): boolean => run.status === 'RUNNING'

// "Step 2 of 3: customers" while it runs.
export function progressText(run: JobRun): string | null {
  if (run.current_step === null) return null
  const step: JobRunStep | undefined = run.steps[run.current_step - 1]
  return `Step ${run.current_step} of ${run.steps.length}${step ? `: ${stepName(step)}` : ''}`
}

// A job's stored steps as a save sends them back.
export function stepBody(step: JobStep): JobStepBody {
  if (step.kind === 'PIPELINE') return { kind: 'PIPELINE', pipeline_id: step.pipeline_id ?? '' }
  return {
    kind: 'SQL',
    name: step.name ?? '',
    connection_id: step.connection_id ?? '',
    statement: step.statement ?? '',
    max_retries: step.max_retries ?? 0,
    retry_delay_seconds: step.retry_delay_seconds ?? 60,
  }
}

// api/schemas.py: MAX_JOB_STEPS, SqlText's length and MaxRetries.
export const MAX_JOB_STEPS = 50
export const MAX_SQL_LENGTH = 100_000

// Why a job can't be saved as it stands, in the order the form shows its fields; null when it can.
export function jobProblem(name: string, steps: JobStepBody[]): string | null {
  if (!name.trim()) return 'Give the job a name.'
  if (steps.length === 0) return 'Add at least one step.'
  for (const [i, step] of steps.entries()) {
    if (step.kind !== 'SQL') continue
    if (!step.name?.trim()) return `Give step ${i + 1} a name.`
    if (!step.connection_id) return `Choose the connection step ${i + 1} runs on.`
    if (!step.statement?.trim()) return `Write the SQL of step ${i + 1}.`
    const retries = step.max_retries ?? 0
    if (!Number.isInteger(retries) || retries < 0 || retries > MAX_RETRIES)
      return `Give step ${i + 1} a whole number of retries from 0 to ${MAX_RETRIES}.`
  }
  return null
}

// A job whose pipeline step is paused or disabled fails when it reaches it: said before it runs.
export function stoppedSteps(job: Pick<Job, 'steps'>): string[] {
  return job.steps
    .filter((s) => s.kind === 'PIPELINE' && s.pipeline_status && s.pipeline_status !== 'ACTIVE')
    .map(stepName)
}
