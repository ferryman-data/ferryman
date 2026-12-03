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

describe('RunFilters', () => {
  it('omits the pipeline filter when no pipelines are supplied', () => {
    render(<RunFilters onRefresh={refresh} status="" onStatus={() => {}} />)
    expect(screen.queryByLabelText('Filter by pipeline')).toBeNull()
    expect(screen.getByLabelText('Filter by status')).toBeInTheDocument()
  })

  it('shows the pipeline filter when they are', () => {
    render(
      <RunFilters
        onRefresh={refresh}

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
    render(<RunFilters onRefresh={refresh} status="" onStatus={() => {}} />)
    await open('Filter by status')
    // UX-25: options were raw enums while the table says "Failed". One Running for every stage of a
    // run under way, as the Pipelines page has it.
    expect(optionText()).toEqual(['All statuses', 'Running', 'Succeeded', 'Failed', 'Canceled'])
  })

  it('reports the chosen status, and empty string for all', async () => {
    const onStatus = vi.fn()
    render(<RunFilters onRefresh={refresh} status="" onStatus={onStatus} />)

    await open('Filter by status')
    clickOption('Failed')
    expect(onStatus).toHaveBeenCalledWith('failed')

    await open('Filter by status')
    clickOption('All statuses')
    expect(onStatus).toHaveBeenLastCalledWith('')
  })

  it('reports the chosen pipeline by id', async () => {
    const onPipeline = vi.fn()
    render(
      <RunFilters
        onRefresh={refresh}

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
