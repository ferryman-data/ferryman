import { render, screen, within } from '@testing-library/react'
import { describe, expect, it } from 'vitest'
import type { Run } from '../api/client'
import { expectCardLabels } from '../test/cards'
import css from '../index.css?raw'
import { RowsChart, TimingChart } from './RunCharts'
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
    expectCardLabels(table)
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
    const table = tableOf('Run timing')
    const cells = [...table.querySelectorAll('tbody td')].slice(1).map((td) => td.textContent)
    expect(cells).toEqual(['10s', '1m 0s', '30s'])
    expectCardLabels(table)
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
