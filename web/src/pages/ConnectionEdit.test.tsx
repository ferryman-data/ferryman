import { fireEvent, render, screen } from '@testing-library/react'
import { MemoryRouter } from 'react-router-dom'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { signInAs } from '../test/signIn'
import { api, type Connection, type ConnectionUpdated } from '../api/client'
import { ToastProvider } from '../toast/ToastContext'
import ConnectionEdit from './ConnectionEdit'

// The page reads who is signed in: its pause and disable actions are for whoever may edit.
beforeEach(() => {
  signInAs('ADMIN')
})

const navigate = vi.fn()
vi.mock('react-router-dom', async (orig) => {
  const actual = await orig<typeof import('react-router-dom')>()
  return { ...actual, useNavigate: () => navigate, useParams: () => ({ id: 'c1' }) }
})

const conn: Connection = {
  id: 'c1',
  name: 'warehouse',
  roles: ['destination'],
  connector: 'postgres',
  database_key: 'c1',
  access_roles: null,
  cloud_credential: null,
  usable: true,
  config: { host: 'db' },
}

// The form is under test in its own file; here only what the page does with a save.
let saved: ConnectionUpdated
vi.mock('../components/ConnectionForm', () => ({
  default: ({ onCreated }: { onCreated: (s: ConnectionUpdated) => void }) => (
    <button type="button" onClick={() => onCreated(saved)}>
      Save changes
    </button>
  ),
}))

const show = () =>
  render(
    <MemoryRouter>
      <ToastProvider>
        <ConnectionEdit />
      </ToastProvider>
    </MemoryRouter>,
  )

describe('ConnectionEdit', () => {
  afterEach(() => {
    vi.restoreAllMocks()
    navigate.mockClear()
  })

  it('says which pipelines a save restarted, and keeps what it could not clean up on screen', async () => {
    vi.spyOn(api, 'catalogConnectors').mockResolvedValue([])
    vi.spyOn(api, 'getConnection').mockResolvedValue(conn)
    saved = {
      ...conn,
      restarted: [
        { id: 'p1', name: 'orders', ends: ['destination'], drops_slot: false, deletes_missing: false },
      ],
      warnings: ['Drop dr_slot_x by hand.'],
    }
    show()
    fireEvent.click(await screen.findByText('Save changes'))
    expect(
      await screen.findByText('Restarted from the beginning, since this change moves them: orders'),
    ).toBeInTheDocument()
    expect(screen.getByText('Drop dr_slot_x by hand.')).toBeInTheDocument()
    expect(navigate).toHaveBeenCalledWith('/connections')
  })

  it('says nothing more for a save that moved nothing', async () => {
    vi.spyOn(api, 'catalogConnectors').mockResolvedValue([])
    vi.spyOn(api, 'getConnection').mockResolvedValue(conn)
    saved = { ...conn, restarted: [], warnings: [] }
    show()
    fireEvent.click(await screen.findByText('Save changes'))
    expect(navigate).toHaveBeenCalledWith('/connections')
    expect(screen.queryByText(/Restarted from the beginning/)).not.toBeInTheDocument()
  })
})
