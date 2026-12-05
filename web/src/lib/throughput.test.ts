import { describe, expect, it } from 'vitest'
import type { Run } from '../api/client'
import { comparedText, rated, slowdown, slowdownText, throughputNote, withRated } from './throughput'

// A successful run that started `hour` hours into a day, read `rows` rows and worked for
// `extract` then `merge` seconds.
function run(hour: number, rows: number, extract: number, merge: number, over: Partial<Run> = {}): Run {
  const at = (seconds: number) => new Date(Date.UTC(2026, 9, 1, hour, 0, seconds)).toISOString()
  return {
    id: `r${hour}`,
    pipeline_id: 'p',
    pipeline_name: 'P',
    status: 'SUCCEEDED',
    attempt: 1,
    max_attempts: 4,
    retry: null,
    next_attempt_at: null,
    scheduled_for: null,
    worker_id: null,
    queued_at: at(-5),
    started_at: at(0),
    staged_at: at(extract),
    completed_at: at(extract + merge),
    records_extracted: rows,
    records_written: 0,
    records_skipped: 0,
    records_inserted: 0,
    records_updated: 0,
    records_deleted: 0,
    error_message: null,
    checkpoint_data: null,
    ...over,
  }
}

// The API lists runs newest first.
const newestFirst = (runs: Run[]) => [...runs].reverse()
const steady = (count: number) => Array.from({ length: count }, (_, i) => run(i, 100_000, 6, 4))

describe('rated', () => {
  it('rates a run by the rows it read over the time it worked, the queue left out', () => {
    const [point] = rated([run(0, 100_000, 6, 4)])
    expect(point.rate).toBe(10_000)
    expect(point.seconds).toBe(10)
  })

  it('does not rate a run that worked for under five seconds, or read nothing', () => {
    expect(rated([run(0, 500, 2, 1)])[0].rate).toBeNull()
    expect(rated([run(0, 0, 6, 4)])[0].rate).toBeNull()
  })

  it('has no trend until five runs before a run were rated', () => {
    const points = rated(newestFirst(steady(6)))
    expect(points.map((p) => p.typical)).toEqual([null, null, null, null, null, 10_000])
  })

  it('takes the trend from the median of the runs before, so one odd run moves nothing', () => {
    const runs = [...steady(5), run(5, 100_000, 60, 40), run(6, 100_000, 6, 4)]
    const points = rated(newestFirst(runs))
    expect(points[5].slow).toBe(true)
    expect(points[6].typical).toBe(10_000)
    expect(points[6].slow).toBe(false)
  })

  it('leaves an unrated run out of the trend', () => {
    const runs = [...steady(4), run(4, 10, 1, 1), run(5, 100_000, 6, 4)]
    expect(rated(newestFirst(runs))[5].typical).toBeNull()
  })

  it('marks a run under 60% of its trend, and none above it', () => {
    const at = (extract: number) => rated(newestFirst([...steady(5), run(5, 100_000, extract, 4)]))[5].slow
    // 100,000 rows in 16 seconds is 62.5% of 10,000 a second; in 17, 59%.
    expect(at(12)).toBe(false)
    expect(at(13)).toBe(true)
    expect(at(1)).toBe(false)
  })
})

describe('withRated', () => {
  it('gives a run among empty ones the trend of rated runs from before the runs shown', () => {
    // Six runs that read nothing since the last rated one, and five rated runs before any shown.
    const empty = [7, 8, 9, 10, 11, 12].map((h) => run(h, 0, 6, 4))
    const shown = newestFirst([run(6, 100_000, 6, 4), ...empty, run(13, 100_000, 6, 4)])
    const earlier = newestFirst(steady(5))
    expect(rated(shown).at(-1)?.typical).toBeNull()

    const all = withRated(shown, [shown[0], shown.at(-1) as Run, ...earlier])

    expect(all.map((r) => r.id)).toEqual([13, 12, 11, 10, 9, 8, 7, 6, 4, 3, 2, 1, 0].map((h) => `r${h}`))
    const points = rated(all)
    expect(points.at(-1)).toMatchObject({ id: 'r13', typical: 10_000, baseline: 6 })
    // The newest of the answer are the runs shown, which a chart cuts it back to.
    expect(points.slice(-shown.length).map((p) => p.id)).toEqual(newestFirst(shown).map((r) => r.id))
  })

  it('is the runs shown when no rated run answered', () => {
    const shown = newestFirst(steady(3))
    expect(withRated(shown, [])).toEqual(shown)
  })

  it('orders two runs queued at one moment as the API does, by id', () => {
    const twin = { ...run(1, 100_000, 6, 4), id: 'r1b' }
    expect(withRated([run(1, 100_000, 6, 4)], [twin]).map((r) => r.id)).toEqual(['r1b', 'r1'])
  })
})

describe('slowdown', () => {
  it('is null while the latest rated run is on trend, whatever came before', () => {
    const runs = [...steady(5), run(5, 100_000, 60, 4), run(6, 100_000, 6, 4)]
    expect(slowdown(rated(newestFirst(runs)))).toBeNull()
  })

  it('says how far under the trend the latest run was, and which stage took the extra time', () => {
    const found = slowdown(rated(newestFirst([...steady(5), run(5, 100_000, 6, 34)])))
    expect(found).toMatchObject({ rate: 2500, typical: 10_000, below: 75, streak: 1, stage: 'merge' })
    expect(slowdownText(found!)).toBe(
      "The last successful run moved 2,500 rows per second, 75% below this pipeline's trend of 10,000. Most of the extra time went to the merge.",
    )
  })

  it('tells reading from staging for runs that say how long each took', () => {
    const split = (hour: number, read: number, stage: number) =>
      run(hour, 100_000, read + stage, 4, { read_seconds: read, stage_seconds: stage })
    const runs = [...Array.from({ length: 5 }, (_, i) => split(i, 4, 2)), split(5, 4, 32)]
    expect(slowdown(rated(newestFirst(runs)))?.stage).toBe('stage')
  })

  it('names no stage for a run whose stages the runs before it did not record', () => {
    // The first run after an upgrade: reading took 30 seconds more, the merge two. The runs before
    // have only Extract, so Read and Staging compare with nothing and the merge must not be blamed.
    const runs = [...steady(5), run(5, 100_000, 36, 6, { read_seconds: 34, stage_seconds: 2 })]
    const found = slowdown(rated(newestFirst(runs)))
    expect(found).toMatchObject({ streak: 1, stage: null })
  })

  it('names no stage when the extra time is spread over them', () => {
    const found = slowdown(rated(newestFirst([...steady(5), run(5, 100_000, 21, 19)])))
    expect(found?.stage).toBeNull()
    expect(slowdownText(found!)).not.toMatch(/extra time/)
  })

  it('counts the slow runs in a row, and keeps the stage costs of the runs before them', () => {
    const runs = [...steady(5), run(5, 100_000, 6, 34), run(6, 100_000, 6, 34), run(7, 100_000, 6, 34)]
    const found = slowdown(rated(newestFirst(runs)))
    expect(found).toMatchObject({ streak: 3, stage: 'merge' })
    expect(slowdownText(found!)).toMatch(/^The last 3 successful runs were anomalies\. The latest moved/)
  })

  it('looks past a run too short to rate for the latest rated one', () => {
    const runs = [...steady(5), run(5, 100_000, 6, 34), run(6, 10, 1, 1)]
    expect(slowdown(rated(newestFirst(runs)))?.streak).toBe(1)
  })
})

describe('throughputNote', () => {
  it('gives the latest rate and its trend', () => {
    expect(throughputNote(rated(newestFirst(steady(6))))).toBe(
      'Latest: 10,000 rows per second. Trend: 10,000, the median of the 5 rated runs before it.',
    )
  })

  it('speaks of the runs charted, with the trend the earlier ones gave them', () => {
    // Two unrated runs, then six rated: charting the last three, the note counts no unrated run
    // and still says the latest run's trend is of the five before it.
    const all = rated(newestFirst([run(0, 10, 1, 1), run(1, 0, 90, 4), ...steady(8).slice(2)]))
    expect(throughputNote(all.slice(-3))).toBe(
      'Latest: 10,000 rows per second. Trend: 10,000, the median of the 5 rated runs before it.',
    )
  })

  it('says when the trend will show, and how many runs were not rated', () => {
    expect(throughputNote(rated(newestFirst([run(0, 100_000, 6, 4), run(1, 10, 1, 1)])))).toBe(
      'Latest: 10,000 rows per second. Trend shows once 5 runs have been rated. 1 run that read no rows or worked under 5 seconds is not rated.',
    )
  })

  it('says why there is nothing to show when no run was long enough', () => {
    expect(throughputNote(rated([run(0, 10, 1, 1)]))).toBe(
      'Every run here read no rows or worked under 5 seconds: such a run is not rated.',
    )
  })
})

describe('comparedText', () => {
  it('words a run against its trend', () => {
    const points = rated(
      newestFirst([...steady(5), run(5, 100_000, 6, 34), run(6, 10, 1, 1), run(7, 100_000, 5, 3)]),
    )
    expect(comparedText(points[0])).toBe('—')
    expect(comparedText(points[5])).toBe('75% slower (anomaly)')
    expect(comparedText(points[6])).toBe('Not rated')
    expect(comparedText(points[7])).toBe('25% faster')
  })
})
