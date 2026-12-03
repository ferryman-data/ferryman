import type { Job, JobParameter, JobRecentRun, JobRun, JobStep, JobStepBody } from '../api/client'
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
  return status === 'PENDING' || status === 'NOT_RUN' || status === 'SKIPPED'
    ? 'pill canceled'
    : statusClass(status)
}

export function stepStatusLabel(status: string): string {
  // Still ahead of the run. Never "Waiting": that is a step held until a person acts.
  if (status === 'PENDING') return 'Not started'
  if (status === 'NOT_RUN') return 'Not run'
  if (status === 'SKIPPED') return 'Left out'
  if (status === 'CONFIG_ERROR') return 'Error'
  const s = status.replace(/_/g, ' ').toLowerCase()
  return s.charAt(0).toUpperCase() + s.slice(1)
}

// The tag naming a step's kind, wherever a step is listed: a hue per kind, neither a status
// color nor the accent.
export const STEP_KIND_TAG = { PIPELINE: 'tag word tone-blue', SQL: 'tag word tone-violet' } as const

// A step's badge, in a job run's flow and its list of steps alike: Waiting while only a person
// can start it (`waiting_on`), whatever its status says, else its status.
export function stepPill(step: { status: string; waiting_on?: string | null }): {
  label: string
  className: string
} {
  if (step.waiting_on) return { label: 'Waiting', className: 'pill waiting' }
  return { label: stepStatusLabel(step.status), className: stepStatusClass(step.status) }
}

// A job run has four statuses, each a run status's color: RUNNING, SUCCEEDED, FAILED, CANCELED.
export const jobRunActive = (run: Pick<JobRun, 'status'>): boolean => run.status === 'RUNNING'

// The steps that run side by side with the one at `index`, as [first, past the last]: it, the
// steps before it back to one that isn't joined to its own, and those after it joined to theirs
// (jobs.group_at). A step alone is a group of one.
export function groupOf(steps: Pick<JobStep, 'with_previous'>[], index: number): [number, number] {
  let first = index
  while (first > 0 && steps[first].with_previous) first--
  let end = index + 1
  while (end < steps.length && steps[end].with_previous) end++
  return [first, end]
}

// A job's steps as the groups they run in, in order: each [first, past the last].
export function groupsOf(steps: Pick<JobStep, 'with_previous'>[]): [number, number][] {
  const groups: [number, number][] = []
  for (let at = 0; at < steps.length;) {
    const group = groupOf(steps, at)
    groups.push(group)
    at = group[1]
  }
  return groups
}

// The steps a run can be started from, by number from 1: the first of each group (the API
// refuses a step that runs beside the one before it).
export function startSteps(steps: JobStep[]): { step: number; label: string }[] {
  return groupsOf(steps).map(([first, end]) => ({
    step: first + 1,
    label: `Step ${first + 1}: ${steps.slice(first, end).map(stepName).join(', ')}`,
  }))
}

// How a job run shows: a run still going that waits on a person is Waiting, as a queued run
// held by its connection is on the Runs page.
export function jobRunStatus(run: { status: string; waiting_since?: string | null }): {
  label: string
  className: string
} {
  if (run.status === 'RUNNING' && run.waiting_since) return { label: 'Waiting', className: 'pill waiting' }
  return { label: stepStatusLabel(run.status), className: statusClass(run.status) }
}

// "7 of the last 10 succeeded", counting only runs that have ended; null with none.
export function recentText(recent: JobRecentRun[]): string | null {
  const ended = recent.filter((r) => r.status !== 'RUNNING')
  if (ended.length === 0) return null
  const ok = ended.filter((r) => r.status === 'SUCCEEDED').length
  if (ended.length === 1) return ok === 1 ? 'The last run succeeded' : 'The last run did not succeed'
  return `${ok} of the last ${ended.length} succeeded`
}

// The middle duration of its latest successful runs, as an ISO pair formatBetween takes; null
// with none to go by.
export function usualDuration(recent: JobRecentRun[]): number | null {
  const took = recent
    .filter((r) => r.status === 'SUCCEEDED' && r.queued_at && r.completed_at)
    .map((r) => new Date(r.completed_at ?? '').getTime() - new Date(r.queued_at ?? '').getTime())
    .filter((ms) => Number.isFinite(ms) && ms >= 0)
    .sort((a, b) => a - b)
  if (took.length === 0) return null
  const mid = Math.floor(took.length / 2)
  return took.length % 2 ? took[mid] : Math.round((took[mid - 1] + took[mid]) / 2)
}

// What a step joined to the one before it says of when it starts: "starts with step 1", the
// first of the steps it runs beside. Null for a step that waits for the one before it.
export function besideText(steps: Pick<JobStep, 'with_previous'>[], index: number): string | null {
  if (index === 0 || !steps[index].with_previous) return null
  return `starts with step ${groupOf(steps, index)[0] + 1}`
}

// "Step 2 of 3: customers" while it runs; "Steps 1 and 2 of 3: orders, customers" and "Steps 1
// to 3 of 4: …" while it is on steps that run side by side.
export function progressText(run: JobRun): string | null {
  if (run.current_step === null) return null
  const at = run.current_step - 1
  if (at >= run.steps.length) return `Step ${run.current_step} of ${run.steps.length}`
  const [first, end] = groupOf(run.steps, at)
  // A retry leaves out the steps of the group that had finished: the run is not on those.
  const on = run.steps
    .slice(first, end)
    .map((step, i) => ({ step, n: first + i + 1 }))
    .filter(({ step }) => step.status !== 'SKIPPED')
  const of = `of ${run.steps.length}: ${on.map(({ step }) => stepName(step)).join(', ')}`
  const ns = on.map(({ n }) => n)
  if (ns.length <= 1) return `Step ${ns[0] ?? first + 1} ${of}`
  if (ns.length === 2) return `Steps ${ns[0]} and ${ns[1]} ${of}`
  if (ns[ns.length - 1] - ns[0] === ns.length - 1) return `Steps ${ns[0]} to ${ns[ns.length - 1]} ${of}`
  return `Steps ${ns.slice(0, -1).join(', ')} and ${ns[ns.length - 1]} ${of}`
}

// The first step a run took, from 1: past `start_step` when a retry left out the steps of that
// group that had finished.
export function firstRunStep(run: Pick<JobRun, 'steps' | 'start_step'>): number {
  const at = run.steps.findIndex((s) => s.status !== 'SKIPPED')
  return at < 0 ? (run.start_step ?? 1) : at + 1
}

// What a retry of a run would do, by the group it stopped at (`retry_step` is its first step).
// Which steps had finished is the server's to say (a capped step that still owes a part shows as
// succeeded, and a run canceled just after a step succeeded stopped at that step), so the retry
// is described, a step alone included, never worked out from the steps' statuses.
export function retryText(run: Pick<JobRun, 'steps' | 'retry_step'>): string {
  const [first, end] = groupOf(run.steps, Math.min((run.retry_step ?? 1) - 1, run.steps.length - 1))
  const before = first > 0
  const after = end < run.steps.length
  if (end - first === 1)
    return `It picks up at step ${first + 1}, which runs again unless it had finished${after ? ', then runs the steps after it' : ''}.${before ? ' The steps before it are left out.' : ''}`
  const group = `steps ${first + 1} ${end - first === 2 ? 'and' : 'to'} ${end}`
  return `It picks up at ${group}, which run side by side: those that had not finished run again${after ? ', then the steps after them' : ''}. Those that had${before ? ', and the steps before them,' : ''} are left out.`
}

// A job's stored steps as a save sends them back.
export function stepBody(step: JobStep): JobStepBody {
  const with_previous = Boolean(step.with_previous)
  if (step.kind === 'PIPELINE')
    return { kind: 'PIPELINE', with_previous, pipeline_id: step.pipeline_id ?? '' }
  return {
    kind: 'SQL',
    with_previous,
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

// parameters.py: MAX_PARAMETERS, NAME_PATTERN and MAX_VALUE_BYTES; enums.ParameterType.
export const MAX_JOB_PARAMETERS = 20
export const PARAMETER_NAME = /^[a-z_][a-z0-9_]{0,62}$/
export const MAX_PARAMETER_BYTES = 256
export const PARAMETER_TYPES = [
  { value: 'TEXT', label: 'Text' },
  { value: 'INTEGER', label: 'Whole number' },
  { value: 'NUMBER', label: 'Number' },
  { value: 'DATE', label: 'Date' },
  { value: 'TIMESTAMP', label: 'Date and time' },
  { value: 'BOOLEAN', label: 'True or false' },
]

export const parameterTypeName = (type: string): string =>
  PARAMETER_TYPES.find((t) => t.value === type)?.label ?? type

// How a value of each type is written, shown in its empty box.
export function parameterExample(type: string): string {
  if (type === 'INTEGER') return '30'
  if (type === 'NUMBER') return '0.25'
  if (type === 'DATE') return '2026-01-31'
  if (type === 'TIMESTAMP') return '2026-01-31T08:00:00Z'
  return ''
}

// A box's text as the value sent: an empty box is NULL. Only the length is checked here; whether
// the text is a value of its type is the server's to say (parameters.canonical).
// `saved`: the value the box was filled from. Text left as it was is that value still: a blank
// text default set through the API stays blank, never NULL, until someone changes it.
export const parameterValue = (text: string, saved?: string | null): string | null =>
  saved != null && text === saved ? saved : text.trim() === '' ? null : text

export function valueProblem(name: string, text: string): string | null {
  return new TextEncoder().encode(text).length > MAX_PARAMETER_BYTES
    ? `Give ${name || 'the parameter'} a value of at most ${MAX_PARAMETER_BYTES} bytes.`
    : null
}

// A value as a page shows it: NULL in words, never an empty space.
export const shownValue = (value: string | null | undefined): string => value ?? 'NULL'

export function parametersProblem(parameters: JobParameter[]): string | null {
  const seen = new Set<string>()
  for (const [i, parameter] of parameters.entries()) {
    if (!parameter.name) return `Give parameter ${i + 1} a name.`
    if (!PARAMETER_NAME.test(parameter.name))
      return `Name parameter ${i + 1} in lowercase letters, digits and underscores, starting with a letter or an underscore, at most 63 characters.`
    if (seen.has(parameter.name)) return `Two parameters are named ${parameter.name}.`
    seen.add(parameter.name)
    const problem = valueProblem(parameter.name, parameter.default ?? '')
    if (problem) return problem
  }
  return null
}

// The values a run is given: only those that differ from the job's defaults.
export function givenValues(
  parameters: JobParameter[],
  texts: Record<string, string>,
): Record<string, string | null> | undefined {
  // From entries, never by assignment: a parameter may be named __proto__, which assigned to
  // an object sets nothing.
  const given = parameters
    .filter((parameter) => Object.hasOwn(texts, parameter.name))
    .map((parameter) => [parameter.name, parameterValue(texts[parameter.name], parameter.default)] as const)
    .filter(([name, value]) => value !== parameters.find((p) => p.name === name)?.default)
  return given.length > 0 ? Object.fromEntries(given) : undefined
}

// What a SQL step's text can name, by where it comes from (parameters.py: RUN_FIELDS,
// PIPELINE_FIELDS, SQL_FIELDS): each value's name, its type and what it is.
type ValueField = [name: string, type: string, what: string]
const RUN_VALUES: ValueField[] = [
  ['id', 'TEXT', "the job run's id"],
  ['scheduled_for', 'TIMESTAMP', 'the time its schedule set for it; NULL for a run started by hand'],
  ['started_at', 'TIMESTAMP', 'when the run was queued'],
]
const PIPELINE_VALUES: ValueField[] = [
  ['rows_read', 'INTEGER', 'rows read from the source'],
  ['rows_written', 'INTEGER', 'rows written to the destination'],
  ['rows_inserted', 'INTEGER', 'rows inserted'],
  ['rows_updated', 'INTEGER', 'rows changed'],
  ['rows_deleted', 'INTEGER', 'rows deleted'],
  ['started_at', 'TIMESTAMP', 'when its run started'],
  ['completed_at', 'TIMESTAMP', 'when its run ended'],
  ['watermark_before', 'TEXT', 'where an incremental read began; cast it in your SQL'],
  ['watermark_after', 'TEXT', 'where an incremental read ended; cast it in your SQL'],
]
const SQL_VALUES: ValueField[] = [
  ['rows_affected', 'INTEGER', 'rows its last statement changed'],
  ['started_at', 'TIMESTAMP', 'when it started'],
  ['completed_at', 'TIMESTAMP', 'when it ended'],
]

export interface NamedValues {
  heading: string
  // Said in place of the values when there are none to name.
  none?: string
  values: { reference: string; type: string; what: string }[]
}

// Everything the SQL step at `index` can name, each as it is written in the text: the run's own
// values, the job's parameters, and what each step that finishes before it produced. A step is
// named by its name, so one that shares its name with another can't be, nor one whose name holds
// what ends the name (") or the reference (}}), as the engine reads them (parameters.py: _STEP).
export function namedValues(
  steps: { kind: string; name: string; with_previous?: boolean }[],
  index: number,
  parameters: { name: string; type: string }[],
): NamedValues[] {
  const of = (fields: ValueField[], reference: (name: string) => string) =>
    fields.map(([name, type, what]) => ({ reference: `{{ ${reference(name)} }}`, type, what }))
  const defined = parameters.filter((p) => p.name)
  const groups: NamedValues[] = [
    { heading: 'This run', values: of(RUN_VALUES, (name) => `run.${name}`) },
    {
      heading: "The job's parameters",
      none: defined.length === 0 ? 'None yet. Add them under Parameters.' : undefined,
      values: defined.map((p) => ({
        reference: `{{ params.${p.name} }}`,
        type: p.type,
        what: 'can be changed for a single run',
      })),
    },
  ]
  const [first] = groupOf(steps, index)
  for (const [i, step] of steps.slice(0, first).entries()) {
    const pipeline = step.kind === 'PIPELINE'
    const heading = `Step ${i + 1}: ${step.name || 'not named yet'} (${pipeline ? 'pipeline' : 'SQL'})`
    if (!step.name) groups.push({ heading, none: 'Give it a name first.', values: [] })
    else if (steps.filter((s) => s.name === step.name).length > 1)
      groups.push({
        heading,
        none: "Another step has the same name, so this one's values can't be used.",
        values: [],
      })
    else if (step.name.includes('"') || step.name.includes('}}'))
      groups.push({
        heading,
        none: `Its name has a " or }} in it, so its values can't be used. ${pipeline ? 'Rename the pipeline' : 'Rename the step'} to use them.`,
        values: [],
      })
    else
      groups.push({
        heading,
        values: of(pipeline ? PIPELINE_VALUES : SQL_VALUES, (name) => `steps["${step.name}"].${name}`),
      })
  }
  if (first === 0)
    groups.push({
      heading: 'Earlier steps',
      none: 'No steps finish before this one starts. A step can use values only from steps that run before it.',
      values: [],
    })
  return groups
}

// Why a job can't be saved as it stands, in the order the form shows its fields; null when it can.
export function jobProblem(
  name: string,
  steps: JobStepBody[],
  parameters: JobParameter[] = [],
): string | null {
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
  return parametersProblem(parameters)
}

// A step whose pipeline is paused: a run waits there until it is resumed (jobs._pipeline_step),
// and so does every step after it.
const waitsAt = (step: JobStep): boolean => step.kind === 'PIPELINE' && step.pipeline_status === 'PAUSED'

// A job whose pipeline step is disabled fails when it reaches it: said before it runs.
export function stoppedSteps(job: Pick<Job, 'steps'>): string[] {
  return job.steps
    .filter(
      (s) => s.kind === 'PIPELINE' && s.pipeline_status && s.pipeline_status !== 'ACTIVE' && !waitsAt(s),
    )
    .map(stepName)
}

// The steps a run would wait at, until their pipeline is resumed.
export function heldSteps(job: Pick<Job, 'steps'>): string[] {
  return job.steps.filter(waitsAt).map(stepName)
}
