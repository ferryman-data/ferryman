import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { useEffect } from 'react'
import { MemoryRouter, Route, Routes, useLocation } from 'react-router-dom'
import { signInAs } from '../test/signIn'
import { ToastProvider } from '../toast/ToastContext'
import { api } from '../api/client'
import ConnectionNew from './ConnectionNew'

// The page's part is where it goes back to; the form is its own test's.
vi.mock('../components/ConnectionForm', () => ({
  default: ({ onCancel }: { onCancel: () => void }) => (
    <button type="button" onClick={onCancel}>
      Cancel
    </button>
  ),
}))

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
          <Route path="/connections/new" element={<ConnectionNew />} />
          <Route path="*" element={null} />
        </Routes>
        <LocationProbe />
      </MemoryRouter>
    </ToastProvider>,
  )
}

beforeEach(() => {
  signInAs('ADMIN')
  vi.spyOn(api, 'catalogConnectors').mockResolvedValue([])
})
afterEach(() => {
  vi.restoreAllMocks()
})

// Where Cancel (and a connection made) goes back to.
async function cancelFrom(at: string) {
  renderPage(at)
  fireEvent.click(await screen.findByRole('button', { name: 'Cancel' }))
  await waitFor(() => expect(location).not.toContain('/connections/new'))
  return location
}

describe('ConnectionNew, where it returns to', () => {
  it('goes back to the connections by default', async () => {
    expect(await cancelFrom('/connections/new')).toBe('/connections')
  })

  it('goes back to the wizard it was opened from', async () => {
    expect(await cancelFrom('/connections/new?from=wizard')).toBe('/pipelines/new')
  })

  it('goes back to the wizard of several tables when that is the one it was opened from', async () => {
    expect(await cancelFrom('/connections/new?from=wizard&tables=many')).toBe('/pipelines/new?tables=many')
  })
})
