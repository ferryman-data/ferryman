import { afterEach, describe, expect, it, vi } from 'vitest'
import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { api, type SchemaChangeEvent } from '../api/client'
import SchemaHistory from './SchemaHistory'

afterEach(() => vi.restoreAllMocks())

const events: SchemaChangeEvent[] = [
  {
    id: 'e2',
    changed_at: '2026-12-08T02:30:00Z',
    run_id: 'r9',
    changes: [
      { column: 'discount_code', change: 'added', to: 'text' },
      { column: 'total', change: 'widened', from: 'numeric(10,2)', to: 'numeric(14,2)' },
    ],
  },
  {
    id: 'e1',
    changed_at: '2026-07-20T11:05:00Z',
    run_id: null,
    changes: [{ column: 'nn', change: 'not_null_set' }],
  },
]

function show(over: { page?: number; pageSize?: number; total?: number; items?: SchemaChangeEvent[] } = {}) {
  const asked = vi
    .spyOn(api, 'pipelineSchemaChanges')
    .mockResolvedValue({ items: over.items ?? events, total: over.total ?? (over.items ?? events).length })
  const onRun = vi.fn()
  render(
    <SchemaHistory
      pipelineId="p1"
      createdAt="2025-10-03T11:42:00Z"
      page={over.page ?? 1}
      pageSize={over.pageSize ?? 50}
      onPage={() => {}}
      onPageSize={() => {}}
      onRun={onRun}
    />,
  )
  return { asked, onRun }
}

describe('SchemaHistory', () => {
  it('lists a row a run, with every change of that run in it and its column names in bold', async () => {
    show()
    await waitFor(() => expect(screen.getByText('discount_code')).toBeInTheDocument())
    const rows = screen.getAllByRole('row').slice(1)
    expect(rows).toHaveLength(3)
    expect(rows[0]).toHaveTextContent(
      'Column discount_code added (text)Column total changed from numeric(10,2) to numeric(14,2)',
    )
    expect(screen.getByText('total').tagName).toBe('STRONG')
  })

  it('opens the run that made a change, and says when that run is no longer kept', async () => {
    const { onRun } = show()
    fireEvent.click(await screen.findByRole('button', { name: 'View run' }))
    expect(onRun).toHaveBeenCalledWith('r9')
    expect(screen.getByText('No longer kept')).toBeInTheDocument()
    expect(screen.getAllByRole('button', { name: 'View run' })).toHaveLength(1)
  })

  it('ends with the pipeline being created, with or without changes', async () => {
    show({ items: [] })
    const last = await screen.findByText('Pipeline created')
    expect(last.closest('tr')).toHaveTextContent('2025')
  })

  it('asks for its page, and says where the pipeline was created only on the last one', async () => {
    const { asked } = show({ page: 1, pageSize: 10, total: 25 })
    await waitFor(() => expect(screen.getByText('discount_code')).toBeInTheDocument())
    expect(asked).toHaveBeenCalledWith('p1', { limit: 10, offset: 0 })
    expect(screen.queryByText('Pipeline created')).toBeNull()
  })

  it('shows a failed load as an error, with no rows', async () => {
    vi.spyOn(api, 'pipelineSchemaChanges').mockRejectedValue(new Error('boom'))
    render(
      <SchemaHistory
        pipelineId="p1"
        createdAt={null}
        page={1}
        pageSize={50}
        onPage={() => {}}
        onPageSize={() => {}}
        onRun={() => {}}
      />,
    )
    await waitFor(() => expect(screen.getByRole('alert')).toHaveTextContent('boom'))
  })
})
