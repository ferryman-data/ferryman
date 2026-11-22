import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { useEffect } from 'react'
import { MemoryRouter, Route, Routes, useLocation } from 'react-router-dom'
import { signInAs } from '../test/signIn'
import { ToastProvider } from '../toast/ToastContext'
import { api, type CatalogOptions } from '../api/client'
import PipelineNew from './PipelineNew'

let location = ''
function LocationProbe() {
  const { pathname, search } = useLocation()
  useEffect(() => {
    location = pathname + search
  }, [pathname, search])
  return null
}

function renderPage(at: string) {
  return render(
    <ToastProvider>
      <MemoryRouter initialEntries={[at]}>
        <Routes>
          <Route path="/pipelines/new" element={<PipelineNew />} />
        </Routes>
        <LocationProbe />
      </MemoryRouter>
    </ToastProvider>,
  )
}

const steps = () => [...document.querySelectorAll('ol.steps .step-name')].map((n) => n.textContent)
const ONE = ['Route', 'Columns & key', 'Behavior', 'Schedule & review']
const MANY = ['Route', 'Behavior', 'Schedule', 'Review & create']

const options: CatalogOptions = {
  read_strategies: [{ value: 'FULL_LOAD', description: 'whole table' }],
  write_modes: [{ value: 'MERGE', description: 'upsert' }],
  delete_strategies: [{ value: 'IGNORE', description: 'keep' }],
  type_change_policies: [{ value: 'STOP', description: 'stop' }],
  schedule_types: [{ value: 'MANUAL', description: 'on demand' }],
  run_statuses: [{ value: 'SUCCEEDED', description: 'ok' }],
  run_timeout_default_seconds: 86400,
  constraints: {
    read_strategy_forces_write_mode: {},
    write_mode_requires_read_strategy: {},
    delete_strategy_requires_read_strategy: {},
    delete_strategy_requires_write_mode: {},
    primary_key_required: true,
  },
}

beforeEach(() => {
  signInAs('ADMIN')
  vi.spyOn(api, 'listConnections').mockResolvedValue([])
  vi.spyOn(api, 'catalogConnectors').mockResolvedValue([])
  vi.spyOn(api, 'catalogOptions').mockResolvedValue(options)
})
afterEach(() => {
  vi.restoreAllMocks()
  sessionStorage.clear()
})

describe('PipelineNew', () => {
  it('is the wizard of one table by default, with the choice of several above its steps', async () => {
    renderPage('/pipelines/new')
    expect(steps()).toEqual(ONE)
    expect(screen.getByRole('radiogroup', { name: 'Tables' })).toBeInTheDocument()
    expect(screen.getByRole('radio', { name: 'One table' })).toBeChecked()
    await waitFor(() => expect(api.listConnections).toHaveBeenCalled())
  })

  it('goes to the wizard of several tables, and back, dropping the step', async () => {
    renderPage('/pipelines/new?step=1')
    fireEvent.click(screen.getByRole('radio', { name: 'Several tables' }))
    await waitFor(() => expect(steps()).toEqual(MANY))
    expect(screen.getByRole('radio', { name: 'Several tables' })).toBeChecked()
    await waitFor(() => expect(location).toMatch(/^\/pipelines\/new\?tables=many/))
    fireEvent.click(screen.getByRole('radio', { name: 'One table' }))
    await waitFor(() => expect(steps()).toEqual(ONE))
    await waitFor(() => expect(location).not.toContain('tables='))
  })

  it('opens on several tables from the address', () => {
    renderPage('/pipelines/new?tables=many')
    expect(steps()).toEqual(MANY)
  })

  it('takes any other value of tables for one table', () => {
    renderPage('/pipelines/new?tables=other')
    expect(steps()).toEqual(ONE)
  })
})
