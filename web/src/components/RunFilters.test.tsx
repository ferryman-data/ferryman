import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { describe, expect, it, vi } from 'vitest'
import RunFilters from './RunFilters'
import type { Pipeline } from '../api/client'

const pipelines = [
  { id: 'p1', name: 'Demo' },
  { id: 'p2', name: 'Other' },
] as Pipeline[]

async function open(label: string) {
  fireEvent.click(screen.getByLabelText(label))
  await waitFor(() => expect(document.querySelectorAll('[role=option]').length).toBeGreaterThan(0))
}

const optionText = () =>
  [...document.querySelectorAll('[role=option] .select-label')].map((o) => o.textContent)

// The trigger shows the selected label too, so match inside the listbox only.
function clickOption(text: string) {
  const opt = [...document.querySelectorAll<HTMLElement>('[role=option]')].find(
    (o) => o.querySelector('.select-label')?.textContent === text,
  )
  fireEvent.click(opt as HTMLElement)
}

const refresh = () => Promise.resolve()
// The date range as a page with neither day set gives it.
const days = { from: '', onFrom: () => {}, to: '', onTo: () => {} }

describe('RunFilters', () => {
  it('omits the pipeline filter when no pipelines are supplied', () => {
    render(<RunFilters onRefresh={refresh} {...days} status="" onStatus={() => {}} />)
    expect(screen.queryByLabelText('Filter by pipeline')).toBeNull()
    expect(screen.getByLabelText('Filter by status')).toBeInTheDocument()
  })

  it('shows the pipeline filter when they are', () => {
    render(
      <RunFilters
        onRefresh={refresh}
        {...days}
        status=""
        onStatus={() => {}}
        pipelines={pipelines}
        pipelineId=""
        onPipeline={() => {}}
      />,
    )
    expect(screen.getByLabelText('Filter by pipeline')).toBeInTheDocument()
  })

  it('offers an all-statuses escape hatch alongside each status', async () => {
    render(<RunFilters onRefresh={refresh} {...days} status="" onStatus={() => {}} />)
    await open('Filter by status')
    // UX-25: options were raw enums while the table says "Failed". One Running for every stage of a
    // run under way, as the Pipelines page has it.
    expect(optionText()).toEqual(['All statuses', 'Running', 'Succeeded', 'Failed', 'Canceled'])
  })

  it('reports the chosen status, and empty string for all', async () => {
    const onStatus = vi.fn()
    render(<RunFilters onRefresh={refresh} {...days} status="" onStatus={onStatus} />)

    await open('Filter by status')
    clickOption('Failed')
    expect(onStatus).toHaveBeenCalledWith('failed')

    await open('Filter by status')
    clickOption('All statuses')
    expect(onStatus).toHaveBeenLastCalledWith('')
  })

  it('reports each day of the range as it is picked, and empty for none', () => {
    const onFrom = vi.fn()
    const onTo = vi.fn()
    render(
      <RunFilters
        onRefresh={refresh}
        status=""
        onStatus={() => {}}
        from="2026-12-01"
        onFrom={onFrom}
        to=""
        onTo={onTo}
      />,
    )
    const from = screen.getByLabelText('From this day')
    const to = screen.getByLabelText('To this day')
    expect(from).toHaveValue('2026-12-01')
    expect(to).toHaveValue('')
    // Each end is bounded by the other, so the range can't be picked backwards.
    expect(to).toHaveAttribute('min', '2026-12-01')
    expect(from).not.toHaveAttribute('max')

    fireEvent.change(to, { target: { value: '2026-12-05' } })
    expect(onTo).toHaveBeenLastCalledWith('2026-12-05')
    fireEvent.change(from, { target: { value: '' } })
    expect(onFrom).toHaveBeenLastCalledWith('')
  })

  it('clears a picked day from the button beside it, offered only while a day is picked', () => {
    // A date box shows no way to empty it: only the Delete key did.
    const onFrom = vi.fn()
    render(
      <RunFilters
        onRefresh={refresh}
        status=""
        onStatus={() => {}}
        from="2026-12-01"
        onFrom={onFrom}
        to=""
        onTo={() => {}}
      />,
    )
    expect(screen.queryByRole('button', { name: 'Clear the To day' })).toBeNull()
    fireEvent.click(screen.getByRole('button', { name: 'Clear the From day' }))
    expect(onFrom).toHaveBeenCalledWith('')
  })

  it('has no floor on rows or seconds', () => {
    render(<RunFilters onRefresh={refresh} {...days} status="" onStatus={() => {}} />)
    expect(screen.queryByRole('spinbutton')).toBeNull()
  })

  it('offers no date range while one run is shown alone', () => {
    render(<RunFilters onRefresh={refresh} {...days} status="" onStatus={() => {}} onAllRuns={() => {}} />)
    expect(screen.queryByLabelText('From this day')).toBeNull()
  })

  it('reports the chosen pipeline by id', async () => {
    const onPipeline = vi.fn()
    render(
      <RunFilters
        onRefresh={refresh}
        {...days}
        status=""
        onStatus={() => {}}
        pipelines={pipelines}
        pipelineId=""
        onPipeline={onPipeline}
      />,
    )
    await open('Filter by pipeline')
    clickOption('Other')
    expect(onPipeline).toHaveBeenCalledWith('p2')
  })
})
