import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { afterEach, describe, expect, it, vi } from 'vitest'
import PipelineEditForm from './PipelineEditForm'
import { api, type CatalogOptions, type Pipeline } from '../api/client'
import { ToastProvider } from '../toast/ToastContext'

afterEach(() => vi.restoreAllMocks())

const options: CatalogOptions = {
  read_strategies: [
    { value: 'FULL_LOAD', description: 'whole table' },
    { value: 'INCREMENTAL', description: 'past a cursor' },
  ],
  write_modes: [
    { value: 'MERGE', description: 'upsert' },
    { value: 'REPLACE', description: 'truncate and load' },
  ],
  delete_strategies: [{ value: 'IGNORE', description: 'keep deletes' }],
  schedule_types: [
    { value: 'FIXED_INTERVAL', description: 'every N seconds' },
    { value: 'SLA_DRIVEN', description: 'keep data fresh' },
    { value: 'MANUAL', description: 'on demand' },
  ],
  run_statuses: [{ value: 'SUCCEEDED', description: 'ok' }],
  constraints: {
    read_strategy_forces_write_mode: {},
    write_mode_requires_read_strategy: { REPLACE: ['FULL_LOAD'] },
    delete_strategy_requires_read_strategy: {},
    delete_strategy_requires_write_mode: {},
    primary_key_required: true,
  },
}

function pipeline(over: Partial<Pipeline> = {}): Pipeline {
  return {
    id: 'p1',
    name: 'Demo',
    description: null,
    source_connection_id: 's1',
    destination_connection_id: 'd1',
    stream: 'orders',
    read_strategy: 'INCREMENTAL',
    write_mode: 'MERGE',
    delete_strategy: 'IGNORE',
    primary_key_columns: ['id'],
    read_config: { cursor_column: 'updated_at' },
    schedule_type: 'FIXED_INTERVAL',
    schedule_config: { interval_seconds: 900 },
    status: 'ACTIVE',
    ...over,
  }
}

function stubCatalog() {
  vi.spyOn(api, 'catalogOptions').mockResolvedValue(options)
  vi.spyOn(api, 'catalogConnectors').mockResolvedValue([])
  vi.spyOn(api, 'listConnections').mockResolvedValue([
    { id: 's1', name: 'src-db', role: 'source', connector: 'postgres', config: {} },
    { id: 'd1', name: 'warehouse', role: 'destination', connector: 'postgres', config: {} },
  ])
  vi.spyOn(api, 'streamSchema').mockResolvedValue({
    columns: { id: 'integer', updated_at: 'timestamp without time zone' },
  } as never)
}

const renderForm = (p: Pipeline, onSaved = () => {}) =>
  render(
    <ToastProvider>
      <PipelineEditForm pipeline={p} onSaved={onSaved} onCancel={() => {}} />
    </ToastProvider>,
  )

describe('PipelineEditForm', () => {
  it('shows the locked route as read-only context', async () => {
    stubCatalog()
    renderForm(pipeline())
    await waitFor(() => expect(screen.getByText(/not editable/i)).toBeTruthy())
    expect(screen.getByText(/src-db\.orders/)).toBeTruthy()
    expect(screen.getByText(/warehouse/)).toBeTruthy()
    // the stream is context, not an editable field
    expect(screen.queryByDisplayValue('orders')).toBeNull()
  })

  it('disables a write mode the read strategy forbids, with the reason', async () => {
    stubCatalog()
    renderForm(pipeline())
    await waitFor(() => expect(screen.getByText('REPLACE')).toBeTruthy())
    const replace = screen.getByText('REPLACE').closest('label') as HTMLElement
    expect(replace.className).toContain('option-card')
    expect(replace.querySelector('input')?.disabled).toBe(true)
    expect(replace.textContent).toContain('requires read strategy FULL_LOAD')
  })

  it('warns only once the primary key actually changes', async () => {
    stubCatalog()
    const { container } = renderForm(pipeline())
    // The PK picker is the shared ColumnTable, same as the create wizard.
    await waitFor(() =>
      expect(container.querySelectorAll('table input[type=checkbox]').length).toBe(2),
    )
    expect(screen.queryByText(/unique index on the new key/i)).toBeNull()

    const rows = [...container.querySelectorAll('table tbody tr')] as HTMLElement[]
    const updatedAtRow = rows.find((r) => r.textContent?.includes('updated_at'))!
    fireEvent.click(updatedAtRow.querySelector('input[type=checkbox]')!)

    expect(screen.getByText(/unique index on the new key/i)).toBeTruthy()
  })

  it('sets the SLA and its floor when SLA_DRIVEN is chosen', async () => {
    stubCatalog()
    const update = vi.spyOn(api, 'updatePipeline').mockResolvedValue(pipeline())
    const onSaved = vi.fn()
    renderForm(pipeline(), onSaved)
    await waitFor(() => expect(screen.getByText('SLA_DRIVEN')).toBeTruthy())

    fireEvent.click(screen.getByText('SLA_DRIVEN').closest('label')!.querySelector('input')!)
    // Both durations are settable — omitting them silently used the scheduler defaults.
    expect(screen.getByText(/no staler than/i)).toBeTruthy()
    fireEvent.click(screen.getByRole('button', { name: '4h' }))
    fireEvent.click(screen.getByRole('button', { name: '5m' }))
    fireEvent.click(screen.getByRole('button', { name: /save changes/i }))

    await waitFor(() => expect(onSaved).toHaveBeenCalled())
    expect(update).toHaveBeenCalledWith('p1', expect.objectContaining({
      schedule_type: 'SLA_DRIVEN',
      schedule_config: { sla_seconds: 14400, min_interval_seconds: 300 },
    }))
  })

  it('submits the edited configuration', async () => {
    stubCatalog()
    const update = vi.spyOn(api, 'updatePipeline').mockResolvedValue(pipeline())
    const onSaved = vi.fn()
    renderForm(pipeline(), onSaved)
    await waitFor(() => expect(screen.getByDisplayValue('Demo')).toBeTruthy())

    fireEvent.change(screen.getByDisplayValue('Demo'), { target: { value: 'Renamed' } })
    fireEvent.click(screen.getByRole('button', { name: '1h' }))
    fireEvent.click(screen.getByRole('button', { name: /save changes/i }))

    await waitFor(() => expect(onSaved).toHaveBeenCalled())
    expect(update).toHaveBeenCalledWith('p1', expect.objectContaining({
      name: 'Renamed',
      schedule_config: { interval_seconds: 3600 },
      read_config: { cursor_column: 'updated_at' },
      primary_key_columns: ['id'],
    }))
  })
})
