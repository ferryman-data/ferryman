import { render, screen, within } from '@testing-library/react'
import { describe, expect, it } from 'vitest'
import type { Run } from '../api/client'
import css from '../index.css?raw'
import RunCharts, {
  QueueWaitChart,
  RowsChart,
  RunCountsChart,
  ThroughputChart,
  TimeShareCard,
  TimingChart,
} from './RunCharts'
import source from './RunCharts.tsx?raw'

function run(over: Partial<Run>): Run {
  return {
    id: 'r',
    pipeline_id: 'p',
    pipeline_name: 'P',
    status: 'SUCCEEDED',
    attempt: 1,
    max_attempts: 4,
    retry: null,
    next_attempt_at: null,
    scheduled_for: null,
    worker_id: null,
    queued_at: '2026-10-01T10:00:00Z',
    started_at: '2026-10-01T10:00:10Z',
    staged_at: '2026-10-01T10:01:10Z',
    completed_at: '2026-10-01T10:01:40Z',
    records_extracted: 1200,
    records_written: 0,
    records_skipped: 0,
    records_inserted: 7,
    records_updated: 1193,
    records_deleted: 4,
    error_message: null,
    checkpoint_data: null,
    ...over,
  }
}

const tableOf = (title: string) => {
  const card = screen.getByRole('heading', { name: title }).closest('section') as HTMLElement
  return within(card).getByRole('table') as HTMLTableElement
}

describe('RowsChart', () => {
  it('names every series in a legend, so no color has to be matched alone', () => {
    render(<RowsChart runs={[run({})]} />)
    const legend = document.querySelector('.chart-legend') as HTMLElement
    expect([...legend.querySelectorAll('li')].map((li) => li.textContent)).toEqual([
      'Read',
      'Inserted',
      'Updated',
      'Deleted',
    ])
  })

  it('gives Updated a square swatch, its cue beside a color close to Inserted green', () => {
    render(<RowsChart runs={[run({})]} />)
    const legend = document.querySelector('.chart-legend') as HTMLElement
    const square = [...legend.querySelectorAll('li')].filter((li) => li.querySelector('.swatch.square'))
    expect(square.map((li) => li.textContent)).toEqual(['Updated'])
  })

  it('carries every value in a table, newest run first like the run history', () => {
    render(
      <RowsChart
        runs={[run({ id: 'new', records_extracted: 20 }), run({ id: 'old', records_extracted: 10 })]}
      />,
    )
    const table = tableOf('Rows per run')
    const reads = [...table.querySelectorAll('tbody tr')].map((tr) => tr.children[1].textContent)
    expect(reads).toEqual(['20', '10'])
    expect(within(table).getAllByText('1,193')).toHaveLength(2)
  })

  it('keeps the table for a screen reader and shows nobody a switch to it', () => {
    render(<RowsChart runs={[run({})]} />)
    expect(tableOf('Rows per run').closest('.visually-hidden')).not.toBeNull()
    expect(screen.queryByText('View as table')).toBeNull()
    expect(document.querySelector('details')).toBeNull()
  })

  it('says why older runs have no change counts instead of drawing them as zero', () => {
    render(
      <RowsChart runs={[run({ records_inserted: null, records_updated: null, records_deleted: null })]} />,
    )
    expect(screen.getByText(/Older runs have no inserted, updated or deleted counts/)).toBeInTheDocument()
    const cells = [...tableOf('Rows per run').querySelectorAll('tbody td')].map((td) => td.textContent)
    expect(cells.slice(2)).toEqual(['—', '—', '—'])
  })

  it('says nothing about older runs when every run has its counts', () => {
    render(<RowsChart runs={[run({})]} />)
    expect(screen.queryByText(/Older runs/)).toBeNull()
  })

  it('describes the plot for a screen reader', () => {
    render(<RowsChart runs={[run({}), run({ id: 'r2' })]} />)
    expect(screen.getByRole('img').getAttribute('aria-label')).toMatch(/last 2 successful runs/)
  })
})

describe('TimingChart', () => {
  it('stacks the phases in the order a run passes through them', () => {
    render(<TimingChart runs={[run({})]} />)
    const legend = document.querySelector('.chart-legend') as HTMLElement
    expect([...legend.querySelectorAll('li')].map((li) => li.textContent)).toEqual([
      'Queued',
      'Extract',
      'Merge',
    ])
  })

  it('shows each phase as a duration in its table', () => {
    render(<TimingChart runs={[run({})]} />)
    const table = tableOf('Timing')
    const cells = [...table.querySelectorAll('tbody td')].slice(1).map((td) => td.textContent)
    expect(cells).toEqual(['10s', '1m 0s', '30s'])
  })
})

describe('TimingChart with runs that say how long they read and staged', () => {
  const split = run({ read_seconds: 40, stage_seconds: 15 })

  it('draws Extract as Read and Staging', () => {
    render(<TimingChart runs={[split]} />)
    const legend = document.querySelector('.chart-legend') as HTMLElement
    expect([...legend.querySelectorAll('li')].map((li) => li.textContent)).toEqual([
      'Queued',
      'Read',
      'Staging',
      'Merge',
    ])
    const cells = [...tableOf('Timing').querySelectorAll('tbody td')].slice(1).map((td) => td.textContent)
    expect(cells).toEqual(['10s', '40s', '15s', '30s'])
  })

  it('keeps Extract for the runs from before the two were recorded', () => {
    render(<TimingChart runs={[split, run({ id: 'old' })]} />)
    const rows = [...tableOf('Timing').querySelectorAll('tbody tr')].map((tr) =>
      [...tr.querySelectorAll('td')].slice(1).map((td) => td.textContent),
    )
    // Queued, Extract, Read, Staging, Merge.
    expect(rows).toEqual([
      ['10s', '—', '40s', '15s', '30s'],
      ['10s', '1m 0s', '—', '—', '30s'],
    ])
  })

  it('counts a run queued ahead of its time as waiting only from when it was due', () => {
    render(<TimingChart runs={[run({ scheduled_for: '2026-10-01T10:00:04Z' })]} />)
    const cells = [...tableOf('Timing').querySelectorAll('tbody td')].slice(1).map((td) => td.textContent)
    expect(cells[0]).toBe('6s')
  })
})

describe('TimeShareCard', () => {
  const split = run({ read_seconds: 40, stage_seconds: 15 })

  it('keeps Extract for the runs from before read and staging were recorded apart', () => {
    render(<TimeShareCard runs={[split, run({ id: 'old' })]} />)
    // 20s queued, 60s extract, 40s read, 15s staging and 60s merge of 195s.
    expect(
      screen.getByRole('img', {
        name: 'On average: Queued 10%, Extract 31%, Read 21%, Staging 8%, Merge 31%.',
      }),
    ).toBeInTheDocument()
  })

  it("says each stage's average share of a run's time, the queue included", () => {
    render(<TimeShareCard runs={[split, { ...split, id: 'r2' }]} />)
    // 10s queued, 40s read, 15s staging and 30s merge of 95s.
    expect(
      screen.getByRole('img', { name: 'On average: Queued 11%, Read 42%, Staging 16%, Merge 32%.' }),
    ).toBeInTheDocument()
    expect(
      screen.getByRole('heading', { level: 2, name: "Average share of a run's time" }),
    ).toBeInTheDocument()
  })

  it('is a card of its own above the charts, never part of one', () => {
    const { container } = render(<RunCharts runs={[split]} history={[split]} />)
    const card = container.querySelector('.share-card') as HTMLElement
    const grid = container.querySelector('.chart-grid') as HTMLElement
    expect(grid.contains(card)).toBe(false)
    expect(card.compareDocumentPosition(grid) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy()
  })

  it('is left out when no run charted took any time', () => {
    const { container } = render(<TimeShareCard runs={[]} />)
    expect(container).toBeEmptyDOMElement()
  })
})

describe('ThroughputChart', () => {
  // Six runs an hour apart, each 1,200 rows in 90 seconds, then one that took 15 minutes.
  const at = (hour: number, seconds: number) => new Date(Date.UTC(2026, 9, 1, hour, 0, seconds)).toISOString()
  const hourly = (hour: number, worked: number) =>
    run({
      id: `r${hour}`,
      queued_at: at(hour, 0),
      started_at: at(hour, 10),
      staged_at: at(hour, 10 + worked - 30),
      completed_at: at(hour, 10 + worked),
      records_extracted: 9000,
    })
  const history = [hourly(6, 900), ...[5, 4, 3, 2, 1, 0].map((h) => hourly(h, 90))]

  it('names the rate, the trend and an anomaly in its legend, each with its own mark', () => {
    render(<ThroughputChart runs={history} history={history} />)
    const legend = document.querySelector('.chart-legend') as HTMLElement
    expect([...legend.querySelectorAll('li')].map((li) => li.textContent)).toEqual([
      'Rows per second',
      'Trend',
      'Anomaly',
    ])
    expect(legend.querySelector('.swatch.dashed')?.parentElement?.textContent).toBe('Trend')
    expect(legend.querySelector('.swatch.diamond')?.parentElement?.textContent).toBe('Anomaly')
  })

  it('leaves Anomaly out of the legend when no run charted is one', () => {
    render(<ThroughputChart runs={history.slice(1)} history={history.slice(1)} />)
    expect(screen.queryByText('Anomaly')).toBeNull()
  })

  it('lists every run with its rate, its trend and how they compare', () => {
    render(<ThroughputChart runs={history} history={history} />)
    const table = tableOf('Throughput')
    const first = [...table.querySelectorAll('tbody tr')[0].querySelectorAll('td')].slice(1)
    expect(first.map((td) => td.textContent)).toEqual([
      '9,000',
      '15m 0s',
      '10',
      '100',
      '90% slower (anomaly)',
    ])
  })

  it('compares the oldest run charted with runs before it that are not charted', () => {
    render(<ThroughputChart runs={history.slice(0, 1)} history={history} />)
    const rows = tableOf('Throughput').querySelectorAll('tbody tr')
    expect(rows).toHaveLength(1)
    expect(rows[0]).toHaveTextContent('90% slower (anomaly)')
  })

  it('charts the runs it was given when the history holds a newer one', () => {
    // The 15-minute run finished after the runs to chart were asked for.
    render(<ThroughputChart runs={history.slice(1, 3)} history={history} />)
    const rows = tableOf('Throughput').querySelectorAll('tbody tr')
    expect(rows).toHaveLength(2)
    for (const row of rows) expect(row).not.toHaveTextContent('15m 0s')
  })

  it('says so in place of a plot when no run was long enough to rate', () => {
    const quick = [run({})].map((r) => ({
      ...r,
      completed_at: '2026-10-01T10:00:12Z',
      staged_at: '2026-10-01T10:00:11Z',
    }))
    render(<ThroughputChart runs={quick} history={quick} />)
    expect(screen.getByText('No rated run yet')).toBeInTheDocument()
    expect(screen.getByText(/such a run is not rated/)).toBeInTheDocument()
  })
})

describe('QueueWaitChart', () => {
  it('lists each hour with the runs started and how long they waited', () => {
    render(
      <QueueWaitChart
        hours={[
          { at: '2026-10-01T09:00:00Z', runs: 0, median_seconds: null, max_seconds: null },
          { at: '2026-10-01T10:00:00Z', runs: 12, median_seconds: 4, max_seconds: 95 },
        ]}
      />,
    )
    const table = tableOf('Queue wait')
    const rows = [...table.querySelectorAll('tbody tr')].map((tr) =>
      [...tr.querySelectorAll('td')].slice(1).map((td) => td.textContent),
    )
    expect(rows).toEqual([
      ['12', '4s', '1m 35s'],
      ['0', '—', '—'],
    ])
  })
})

describe('RunCountsChart', () => {
  const counted = (succeeded: number, failed: number) => ({
    checked_at: '2026-10-01T10:20:00Z',
    window: '4h' as const,
    since: '2026-10-01T10:00:00Z',
    bucket_seconds: 900,
    latest_run_at: '2026-10-01T10:16:00Z',
    succeeded,
    failed,
    canceled: 0,
    active: succeeded ? 1 : 0,
    buckets: [
      { at: '2026-10-01T10:00:00Z', succeeded, failed, canceled: 0, active: 0 },
      { at: '2026-10-01T10:15:00Z', succeeded: 0, failed: 0, canceled: 0, active: succeeded ? 1 : 0 },
    ],
  })

  it('lists each bar from its start with the runs queued in it by what became of them', () => {
    render(<RunCountsChart counts={counted(1200, 2)} />)
    const table = tableOf('Runs')
    expect([...table.querySelectorAll('th')].map((th) => th.textContent)).toEqual([
      'From',
      'Succeeded',
      'Failed',
      'Canceled',
      'In flight',
    ])
    const rows = [...table.querySelectorAll('tbody tr')].map((tr) =>
      [...tr.querySelectorAll('td')].slice(1).map((td) => td.textContent),
    )
    expect(rows).toEqual([
      ['0', '0', '0', '1'],
      ['1,200', '2', '0', '0'],
    ])
    expect(screen.getByText('Each bar is 15 minutes, and holds the runs queued in it.')).toBeInTheDocument()
  })

  it('says so when the window holds no run', () => {
    render(<RunCountsChart counts={counted(0, 0)} />)
    expect(screen.getByText('No run was queued in the last 4 hours.')).toBeInTheDocument()
  })
})

describe('RESIZE_THROTTLE_MS', () => {
  // The charts must not redraw while the sidebar folds: the throttle outlasts both slides.
  it('is longer than the sidebar fold in either direction (index.css)', () => {
    const throttle = /const RESIZE_THROTTLE_MS = (\d+)/.exec(source)
    expect(throttle, 'RESIZE_THROTTLE_MS is not a number constant any more').not.toBeNull()
    for (const token of ['--dur-slide-in', '--dur-slide-out']) {
      const found = new RegExp(`${token}: (\\d+)ms;`).exec(css)
      expect(found, token).not.toBeNull()
      expect(Number(throttle![1])).toBeGreaterThan(Number(found![1]))
    }
  })
})
