import { describe, expect, it } from 'vitest'
import type { JobRun, JobStep } from '../api/client'
import {
  besideText,
  groupOf,
  heldSteps,
  jobProblem,
  namedValues,
  firstRunStep,
  givenValues,
  parametersProblem,
  parameterValue,
  progressText,
  retryText,
  stepBody,
  stepPill,
  stepStatusClass,
  stepStatusLabel,
  stepsText,
  stoppedSteps,
} from './jobs'

const pipeline = (name: string, status = 'ACTIVE'): JobStep => ({
  kind: 'PIPELINE',
  pipeline_id: `p-${name}`,
  pipeline_name: name,
  pipeline_status: status,
})
const sql: JobStep = {
  kind: 'SQL',
  name: 'refresh',
  connection_id: 'c1',
  connection_name: 'warehouse',
  statement: 'SELECT 1',
  max_retries: 2,
  retry_delay_seconds: 30,
}

describe('stepsText', () => {
  it('names up to three steps', () => {
    expect(stepsText([pipeline('orders'), sql])).toBe('orders, refresh')
  })

  it('names the first two of more and counts the rest', () => {
    expect(stepsText([pipeline('a'), pipeline('b'), pipeline('c'), sql])).toBe('a, b, 2 more')
  })
})

describe("a step's status", () => {
  it('is grey and in words before the job run reaches it and when it never did', () => {
    expect(stepStatusClass('PENDING')).toBe('pill canceled')
    expect(stepStatusLabel('PENDING')).toBe('Not started')
    expect(stepStatusClass('NOT_RUN')).toBe('pill canceled')
    expect(stepStatusLabel('NOT_RUN')).toBe('Not run')
  })

  it('is Waiting while only a person can start it, whatever its status', () => {
    expect(stepPill({ status: 'PENDING', waiting_on: 'its pipeline is paused' })).toEqual({
      label: 'Waiting',
      className: 'pill waiting',
    })
    expect(stepPill({ status: 'PENDING' })).toEqual({ label: 'Not started', className: 'pill canceled' })
  })

  it("is its run's otherwise", () => {
    expect(stepStatusClass('FAILED')).toBe('pill fail')
    expect(stepStatusLabel('SUCCEEDED')).toBe('Succeeded')
    expect(stepStatusLabel('CONFIG_ERROR')).toBe('Error')
  })
})

describe('progressText', () => {
  const run = (current_step: number | null) =>
    ({ current_step, steps: [{ ...pipeline('orders') }, { ...sql }] }) as JobRun

  it('says which step a running job run is on', () => {
    expect(progressText(run(2))).toBe('Step 2 of 2: refresh')
  })

  it('says nothing once it has ended', () => {
    expect(progressText(run(null))).toBeNull()
  })

  it('names every step of those it is on side by side', () => {
    const beside = (name: string) => ({ ...pipeline(name), with_previous: true })
    const two = { current_step: 1, steps: [pipeline('orders'), beside('customers'), sql] } as JobRun
    expect(progressText(two)).toBe('Steps 1 and 2 of 3: orders, customers')
    const three = { current_step: 2, steps: [sql, pipeline('a'), beside('b'), beside('c')] } as JobRun
    expect(progressText(three)).toBe('Steps 2 to 4 of 4: a, b, c')
  })

  it('leaves out the steps a retry left out of those side by side', () => {
    const beside = (name: string, status: string) => ({ ...pipeline(name), with_previous: true, status })
    const run = (statuses: string[]) =>
      ({
        current_step: 1,
        steps: [
          { ...pipeline('a'), status: statuses[0] },
          beside('b', statuses[1]),
          beside('c', statuses[2]),
          beside('d', statuses[3]),
        ],
      }) as JobRun
    expect(progressText(run(['SKIPPED', 'RUNNING', 'SKIPPED', 'SKIPPED']))).toBe('Step 2 of 4: b')
    expect(progressText(run(['RUNNING', 'SKIPPED', 'RUNNING', 'SKIPPED']))).toBe('Steps 1 and 3 of 4: a, c')
    expect(progressText(run(['RUNNING', 'SKIPPED', 'RUNNING', 'QUEUED']))).toBe(
      'Steps 1, 3 and 4 of 4: a, c, d',
    )
  })
})

describe('a retry', () => {
  const beside = (name: string) => ({ ...pipeline(name), with_previous: true })

  it('began at the first step it did not leave out', () => {
    const steps = [
      { ...pipeline('a'), status: 'SKIPPED' },
      { ...beside('b'), status: 'SUCCEEDED' },
    ]
    expect(firstRunStep({ start_step: 1, steps } as JobRun)).toBe(2)
    expect(firstRunStep({ start_step: 1, steps: [pipeline('a')] } as JobRun)).toBe(1)
  })

  it('never promises to run again a step alone that had finished before a cancel', () => {
    // Canceled after its SQL succeeded and before the run moved on: the retry leaves it out.
    const steps = [{ ...sql, status: 'SUCCEEDED' }, pipeline('a')]
    expect(retryText({ retry_step: 1, steps } as JobRun)).toContain('runs again unless it had finished')
  })

  it('says what it would run again and leave out, by the group the run stopped at', () => {
    const alone = [pipeline('a'), pipeline('b'), sql]
    expect(retryText({ retry_step: 1, steps: alone } as JobRun)).toBe(
      'It picks up at step 1, which runs again unless it had finished, then runs the steps after it.',
    )
    expect(retryText({ retry_step: 3, steps: alone } as JobRun)).toBe(
      'It picks up at step 3, which runs again unless it had finished. The steps before it are left out.',
    )
    // The failed step is the group's second: "begins at step 1" named the one left out.
    const group = [sql, pipeline('a'), beside('b'), sql]
    expect(retryText({ retry_step: 2, steps: group } as JobRun)).toBe(
      'It picks up at steps 2 and 3, which run side by side: those that had not finished run again, then the steps after them. Those that had, and the steps before them, are left out.',
    )
  })
})

describe('steps that run side by side', () => {
  const steps = [{}, { with_previous: true }, { with_previous: true }, {}, {}]

  it('are a group from the first of them to the last', () => {
    expect([0, 1, 2].map((i) => groupOf(steps, i))).toEqual([
      [0, 3],
      [0, 3],
      [0, 3],
    ])
    expect(groupOf(steps, 3)).toEqual([3, 4])
  })

  it('each say which step they start with, and a step that waits says nothing', () => {
    expect(steps.map((_, i) => besideText(steps, i))).toEqual([
      null,
      'starts with step 1',
      'starts with step 1',
      null,
      null,
    ])
  })
})

describe('stepBody', () => {
  it("sends a pipeline step as its pipeline's id alone", () => {
    expect(stepBody(pipeline('orders'))).toEqual({
      kind: 'PIPELINE',
      with_previous: false,
      pipeline_id: 'p-orders',
    })
  })

  it('sends a SQL step back whole', () => {
    expect(stepBody({ ...sql, with_previous: true })).toEqual({
      kind: 'SQL',
      with_previous: true,
      name: 'refresh',
      connection_id: 'c1',
      statement: 'SELECT 1',
      max_retries: 2,
      retry_delay_seconds: 30,
    })
  })
})

describe('jobProblem', () => {
  const step = stepBody(sql)

  it('asks for a name, then a step, then each SQL step in turn', () => {
    expect(jobProblem(' ', [step])).toBe('Give the job a name.')
    expect(jobProblem('nightly', [])).toBe('Add at least one step.')
    expect(jobProblem('nightly', [{ ...step, name: '' }])).toBe('Give step 1 a name.')
    expect(jobProblem('nightly', [stepBody(pipeline('a')), { ...step, connection_id: '' }])).toBe(
      'Choose the connection step 2 runs on.',
    )
    expect(jobProblem('nightly', [{ ...step, statement: '  ' }])).toBe('Write the SQL of step 1.')
  })

  it('refuses retries that are not a whole number in range', () => {
    const said = 'Give step 1 a whole number of retries from 0 to 10.'
    expect(jobProblem('nightly', [{ ...step, max_retries: Number.NaN }])).toBe(said)
    expect(jobProblem('nightly', [{ ...step, max_retries: 11 }])).toBe(said)
    expect(jobProblem('nightly', [{ ...step, max_retries: 1.5 }])).toBe(said)
  })

  it('finds none in a job that can be saved', () => {
    expect(jobProblem('nightly', [stepBody(pipeline('a')), step])).toBeNull()
  })
})

describe('stoppedSteps', () => {
  it('names the pipelines a run would fail on', () => {
    expect(
      stoppedSteps({ steps: [pipeline('a'), pipeline('b', 'PAUSED'), pipeline('c', 'DISABLED'), sql] }),
    ).toEqual(['c'])
  })
})

describe('heldSteps', () => {
  it('names the paused pipelines, which a run waits at wherever their step is', () => {
    const steps = [
      pipeline('a', 'PAUSED'),
      pipeline('b'),
      { ...pipeline('c', 'PAUSED'), with_previous: true },
      { ...pipeline('d', 'DISABLED'), with_previous: true },
    ]
    expect(heldSteps({ steps })).toEqual(['a', 'c'])
    // Disabled, a step still fails the run.
    expect(stoppedSteps({ steps })).toEqual(['d'])
  })
})

describe("a job's parameters", () => {
  const day = { name: 'day', type: 'DATE', default: '2026-01-31' }

  it('asks for a name the API would take, once', () => {
    expect(parametersProblem([day])).toBeNull()
    expect(parametersProblem([{ ...day, name: '' }])).toBe('Give parameter 1 a name.')
    expect(parametersProblem([day, { ...day, name: 'Day' }])).toMatch(/^Name parameter 2 in lowercase/)
    expect(parametersProblem([day, { ...day, name: 'a'.repeat(64) }])).toMatch(/^Name parameter 2/)
    expect(parametersProblem([day, day])).toBe('Two parameters are named day.')
  })

  it('refuses a default past the limit, counted in bytes', () => {
    expect(parametersProblem([{ name: 'note', type: 'TEXT', default: 'a'.repeat(256) }])).toBeNull()
    expect(parametersProblem([{ name: 'note', type: 'TEXT', default: 'é'.repeat(129) }])).toBe(
      'Give note a value of at most 256 bytes.',
    )
  })

  it("is part of the form's one check, after the steps", () => {
    const steps = [{ kind: 'PIPELINE' as const, pipeline_id: 'p1' }]
    expect(jobProblem('nightly', steps, [{ ...day, name: '' }])).toBe('Give parameter 1 a name.')
    expect(jobProblem('nightly', [], [{ ...day, name: '' }])).toBe('Add at least one step.')
  })

  it('gives a run only the values that differ from the defaults, an empty box as NULL', () => {
    const limit = { name: 'limit', type: 'INTEGER', default: null }
    expect(givenValues([day, limit], { day: '2026-01-31', limit: '' })).toBeUndefined()
    expect(givenValues([day, limit], { day: '2026-02-01', limit: ' ' })).toEqual({ day: '2026-02-01' })
    expect(givenValues([day, limit], { day: '', limit: '5' })).toEqual({ day: null, limit: '5' })
  })

  it('leaves a blank text default as it is while its box is untouched', () => {
    const blank = { name: 'tag', type: 'TEXT', default: ' ' }
    expect(givenValues([blank], { tag: ' ' })).toBeUndefined()
    expect(givenValues([blank], { tag: '' })).toEqual({ tag: null })
    expect(parameterValue('', '')).toBe('')
    expect(parameterValue('', null)).toBeNull()
  })

  it('gives a run the value of a parameter named __proto__', () => {
    const proto = { name: '__proto__', type: 'TEXT', default: null }
    const texts = Object.fromEntries([['__proto__', 'x']])
    const given = givenValues([proto], texts)
    expect(JSON.stringify(given)).toBe('{"__proto__":"x"}')
  })
})

describe('what a SQL step can name', () => {
  const steps = [
    { kind: 'PIPELINE', name: 'orders' },
    { kind: 'SQL', name: 'refresh' },
    { kind: 'SQL', name: 'report', with_previous: true },
    { kind: 'SQL', name: 'log' },
  ]

  it("lists the run's values, the job's parameters and each step that finishes first, as typed", () => {
    const groups = namedValues(steps, 3, [{ name: 'day', type: 'DATE' }])
    expect(groups.map((g) => g.heading)).toEqual([
      'This run',
      "The job's parameters",
      'Step 1: orders (pipeline)',
      'Step 2: refresh (SQL)',
      'Step 3: report (SQL)',
    ])
    expect(groups[0].values.map((v) => v.reference)).toEqual([
      '{{ run.id }}',
      '{{ run.scheduled_for }}',
      '{{ run.started_at }}',
    ])
    expect(groups[1].values).toEqual([
      { reference: '{{ params.day }}', type: 'DATE', what: expect.any(String) },
    ])
    expect(groups[2].values).toHaveLength(9)
    expect(groups[2].values[1]).toMatchObject({
      reference: '{{ steps["orders"].rows_written }}',
      type: 'INTEGER',
    })
    expect(groups[3].values.map((v) => v.reference)).toContain('{{ steps["refresh"].rows_affected }}')
  })

  it('never offers a step it runs beside, and says so of a first step', () => {
    expect(namedValues(steps, 2, []).map((g) => g.heading)).toEqual([
      'This run',
      "The job's parameters",
      'Step 1: orders (pipeline)',
    ])
    const first = namedValues([{ kind: 'SQL', name: 'only' }], 0, [])
    expect(first[1].none).toMatch(/None yet/)
    expect(first[2]).toMatchObject({ heading: 'Earlier steps', values: [] })
  })

  it('offers no value of a step whose name a reference could not hold', () => {
    const named = [
      { kind: 'PIPELINE', name: 'say "hi"' },
      { kind: 'SQL', name: 'a }} b' },
      { kind: 'SQL', name: 'last' },
    ]
    const groups = namedValues(named, 2, [])
    expect(groups[2]).toMatchObject({ values: [], none: expect.stringMatching(/Rename the pipeline/) })
    expect(groups[3]).toMatchObject({ values: [], none: expect.stringMatching(/Rename the step/) })
  })

  it('offers no value of a step that shares its name, or has none yet', () => {
    const twice = [
      { kind: 'SQL', name: 'a' },
      { kind: 'SQL', name: 'a' },
      { kind: 'SQL', name: '' },
      { kind: 'SQL', name: 'z' },
    ]
    const groups = namedValues(twice, 3, [])
    expect(groups[2]).toMatchObject({
      values: [],
      none: expect.stringMatching(/Another step has the same name/),
    })
    expect(groups[4]).toMatchObject({ heading: 'Step 3: not named yet (SQL)', values: [] })
  })
})
