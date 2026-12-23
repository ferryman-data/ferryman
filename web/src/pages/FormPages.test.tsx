import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { signInAs } from '../test/signIn'
import { MemoryRouter } from 'react-router-dom'
import ConnectionNew from './ConnectionNew'
import ConnectionEdit from './ConnectionEdit'
import PipelineEdit from './PipelineEdit'
import PipelineNew from './PipelineNew'
import RoleEdit from './RoleEdit'
import CloudCredentialEdit from './CloudCredentialEdit'
import { api, type Connection, type Pipeline } from '../api/client'
import { ToastProvider } from '../toast/ToastContext'

afterEach(() => vi.restoreAllMocks())
beforeEach(() => {
  signInAs('ADMIN')
})

const navigate = vi.fn()
vi.mock('react-router-dom', async (orig) => {
  const actual = await orig<typeof import('react-router-dom')>()
  return { ...actual, useNavigate: () => navigate, useParams: () => ({ id: 'x1' }) }
})

const wrap = (ui: React.ReactElement) =>
  render(
    <MemoryRouter>
      <ToastProvider>{ui}</ToastProvider>
    </MemoryRouter>,
  )

const conn: Connection = {
  id: 'x1',
  name: 'localhost',
  roles: ['source'],
  connector: 'postgres',
  database_key: 'x1',
  access_teams: null,
  cloud_credential: null,
  usable: true,
  config: { host: 'db' },
}

const pipeline = {
  id: 'x1',
  name: 'Demo',
  description: null,
  source_connection_id: 's1',
  destination_connection_id: 'd1',
  stream: 'orders',
  read_strategy: 'FULL_LOAD',
  write_mode: 'MERGE',
  delete_strategy: 'IGNORE',
  primary_key_columns: ['id'],
  read_config: null,
  schedule_type: 'MANUAL',
  schedule_config: null,
  status: 'ACTIVE',
  data_loss_acknowledged: [] as Pipeline['data_loss_acknowledged'],
  data_loss_unacknowledged: [] as Pipeline['data_loss_unacknowledged'],
} as Pipeline

// These pages are thin: fetch what the form needs, show a heading, and route away when
// done. The value in testing them is that a fetch failure is visible rather than silent.
describe('ConnectionNew', () => {
  it('renders the form once the catalog loads', async () => {
    vi.spyOn(api, 'catalogConnectors').mockResolvedValue([])
    wrap(<ConnectionNew />)
    await waitFor(() => expect(screen.getByText('New connection')).toBeInTheDocument())
  })

  it('returns to the pipeline wizard when the wizard sent the user here', async () => {
    // UX-07: the wizard's "Add a connection" link used to end the wizard.
    vi.spyOn(api, 'catalogConnectors').mockResolvedValue([
      {
        name: 'postgres',
        display_name: 'PostgreSQL',
        role: 'source',
        config_schema: { type: 'object', properties: {} },
      },
    ])
    render(
      <MemoryRouter initialEntries={['/connections/new?from=wizard']}>
        <ToastProvider>
          <ConnectionNew />
        </ToastProvider>
      </MemoryRouter>,
    )
    fireEvent.click(await screen.findByRole('button', { name: 'PostgreSQL' }))
    fireEvent.click(await screen.findByText('Cancel'))
    expect(navigate).toHaveBeenCalledWith('/pipelines/new')
  })

  it('reports a catalog load failure, with no empty form under it', async () => {
    vi.spyOn(api, 'catalogConnectors').mockRejectedValue(new Error('offline'))
    wrap(<ConnectionNew />)
    await waitFor(() =>
      expect(screen.getByText(/Could not load the connector catalog: offline/)).toBeInTheDocument(),
    )
    expect(screen.queryByRole('button', { name: 'Cancel' })).toBeNull()
  })

  it('says it is loading, not an empty connector picker, until the catalog arrives', () => {
    // #140: the form rendered at once, with no connectors to pick.
    vi.spyOn(api, 'catalogConnectors').mockImplementation(() => new Promise(() => {}))
    wrap(<ConnectionNew />)
    expect(screen.getByRole('heading', { level: 1 })).toHaveTextContent('New connection')
    expect(screen.getByText('Loading the connectors…')).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'Cancel' })).toBeNull()
  })

  // The picker's cards stand on the page, loaded or not: the bars are inside them, never on the
  // page's background.
  it("loads as the picker's own cards, the bars inside them", () => {
    vi.spyOn(api, 'catalogConnectors').mockImplementation(() => new Promise(() => {}))
    const { container } = wrap(<ConnectionNew />)
    expect(container.querySelectorAll('.picker-page .choice-grid .option-card').length).toBeGreaterThan(0)
    for (const bar of container.querySelectorAll('.choice-grid .skeleton'))
      expect(bar.closest('.option-card')).not.toBeNull()
  })
})

describe('PipelineNew', () => {
  it('hosts the wizard and leaves for the list on cancel', async () => {
    vi.spyOn(api, 'listConnections').mockResolvedValue([])
    vi.spyOn(api, 'catalogConnectors').mockResolvedValue([])
    vi.spyOn(api, 'catalogOptions').mockReturnValue(new Promise<never>(() => {}))
    wrap(<PipelineNew />)
    expect(screen.getByText('New pipeline')).toBeInTheDocument()
    fireEvent.click(await screen.findByText('Cancel'))
    expect(navigate).toHaveBeenCalledWith('/pipelines')
  })
})

describe('ConnectionEdit', () => {
  it('shows the connection name once loaded', async () => {
    vi.spyOn(api, 'catalogConnectors').mockResolvedValue([])
    vi.spyOn(api, 'getConnection').mockResolvedValue(conn)
    wrap(<ConnectionEdit />)
    await waitFor(() => expect(screen.getByText(/localhost/)).toBeInTheDocument())
  })

  // UX-13: this page had "Edit connection" and a subtitle; the pipeline pages had crumbs.
  it('uses the Section / Object / Action breadcrumb', async () => {
    vi.spyOn(api, 'catalogConnectors').mockResolvedValue([])
    vi.spyOn(api, 'getConnection').mockResolvedValue(conn)
    wrap(<ConnectionEdit />)
    await waitFor(() =>
      expect(screen.getByRole('heading', { level: 1 }).textContent).toBe('Connections/localhost/Edit'),
    )
    expect(screen.getByRole('link', { name: 'Connections' })).toHaveAttribute('href', '/connections')
  })

  it('reports a failure to load the connection under its section heading', async () => {
    // #140: the error was a bare paragraph, with no h1 and no way back.
    vi.spyOn(api, 'catalogConnectors').mockResolvedValue([])
    vi.spyOn(api, 'getConnection').mockRejectedValue(new Error('404 not found'))
    wrap(<ConnectionEdit />)
    await waitFor(() => expect(screen.getByText(/404 not found/)).toBeInTheDocument())
    expect(screen.getByRole('heading', { level: 1 }).textContent).toBe('Connections')
    expect(screen.getByRole('link', { name: 'Connections' })).toHaveAttribute('href', '/connections')
  })

  it('waits for the catalog as well as the connection', async () => {
    vi.spyOn(api, 'catalogConnectors').mockImplementation(() => new Promise(() => {}))
    vi.spyOn(api, 'getConnection').mockResolvedValue(conn)
    wrap(<ConnectionEdit />)
    await waitFor(() => expect(api.getConnection).toHaveBeenCalled())
    expect(screen.getByText('Loading the connection…')).toBeInTheDocument()
    expect(screen.queryByText(/localhost/)).toBeNull()
  })

  it('says a paused connection is paused, and resumes it from its own page', async () => {
    // Someone repointing a paused connection is on this page, not the list (the branch's review).
    vi.spyOn(api, 'catalogConnectors').mockResolvedValue([])
    vi.spyOn(api, 'getConnection').mockResolvedValue({ ...conn, status: 'PAUSED' })
    const set = vi.spyOn(api, 'setConnectionStatus').mockResolvedValue({ ...conn, status: 'ACTIVE' })
    wrap(<ConnectionEdit />)

    const head = (await screen.findByRole('button', { name: `Resume ${conn.name}` })).closest('.page-head')!
    expect(head).toHaveTextContent('Paused')
    expect(screen.queryByRole('button', { name: `Pause ${conn.name}` })).toBeNull()

    fireEvent.click(screen.getByRole('button', { name: `Resume ${conn.name}` }))
    fireEvent.click(await screen.findByRole('button', { name: 'Resume connection' }))

    await waitFor(() => expect(set).toHaveBeenCalledWith(conn.id, 'resume'))
    await waitFor(() =>
      expect(screen.getByRole('button', { name: `Pause ${conn.name}` })).toBeInTheDocument(),
    )
    expect(head).not.toHaveTextContent('Paused')
  })

  it('offers no pause or disable there to someone who may not edit connections', async () => {
    signInAs(['connections:view', 'connections:use'])
    vi.spyOn(api, 'catalogConnectors').mockResolvedValue([])
    vi.spyOn(api, 'getConnection').mockResolvedValue(conn)
    wrap(<ConnectionEdit />)
    await screen.findByText(conn.name)
    expect(screen.queryByRole('button', { name: new RegExp(`^(Pause|Disable) ${conn.name}`) })).toBeNull()
  })

  // In the form's own card and columns, not a generic block of bars.
  it("loads in the form's own shape", () => {
    vi.spyOn(api, 'catalogConnectors').mockImplementation(() => new Promise(() => {}))
    vi.spyOn(api, 'getConnection').mockImplementation(() => new Promise(() => {}))
    const { container } = wrap(<ConnectionEdit />)
    const card = container.querySelector('.card.form.form-page')
    expect(card).toHaveTextContent('Loading the connection…')
    expect(card!.querySelectorAll('.field .sk-input')).toHaveLength(8)
  })
})

describe('the other edit pages load in their own shape', () => {
  it('a role: its two fields over its permission groups', () => {
    vi.spyOn(api, 'rolePermissions').mockImplementation(() => new Promise(() => {}))
    vi.spyOn(api, 'listRoles').mockImplementation(() => new Promise(() => {}))
    const { container } = wrap(<RoleEdit />)
    expect(screen.getByRole('heading', { level: 1 }).textContent).toBe('Roles')
    const card = container.querySelector('.card.form.roles-editor')
    expect(card).toHaveTextContent('Loading the role…')
    expect(card!.querySelectorAll('.role-fields .sk-input')).toHaveLength(2)
    expect(card!.querySelectorAll('.perm-groups .sk-group')).toHaveLength(6)
  })

  it('a cloud credential: its form in columns', () => {
    vi.spyOn(api, 'getCloudCredential').mockImplementation(() => new Promise(() => {}))
    const { container } = wrap(<CloudCredentialEdit />)
    expect(screen.getByRole('heading', { level: 1 }).textContent).toBe('Organization')
    const card = container.querySelector('.card.form.form-page')
    expect(card).toHaveTextContent('Loading the cloud credential…')
  })
})

describe('PipelineEdit', () => {
  it('shows a loading state, under its section heading, before the pipeline arrives', () => {
    vi.spyOn(api, 'getPipeline').mockImplementation(() => new Promise(() => {}))
    const { container } = wrap(<PipelineEdit />)
    expect(container.querySelector('.card.form.wizard.full')).toHaveTextContent('Loading the pipeline…')
    expect(screen.getByRole('heading', { level: 1 }).textContent).toBe('Pipelines')
  })

  it('renders the pipeline name and the edit form', async () => {
    vi.spyOn(api, 'getPipeline').mockResolvedValue(pipeline)
    vi.spyOn(api, 'catalogOptions').mockImplementation(() => new Promise(() => {}))
    vi.spyOn(api, 'catalogConnectors').mockImplementation(() => new Promise(() => {}))
    vi.spyOn(api, 'listConnections').mockImplementation(() => new Promise(() => {}))
    vi.spyOn(api, 'streamSchema').mockImplementation(() => new Promise(() => {}))
    wrap(<PipelineEdit />)
    await waitFor(() => expect(screen.getByText('Demo')).toBeInTheDocument())
    expect(screen.getByRole('heading', { level: 1 }).textContent).toBe('Pipelines/Demo/Edit')
    expect(screen.getByRole('link', { name: 'Pipelines' })).toHaveAttribute('href', '/pipelines')
    expect(screen.getByRole('link', { name: 'Demo' })).toHaveAttribute('href', '/pipelines/x1')
  })

  it('shows the error instead of the form when the pipeline cannot load', async () => {
    vi.spyOn(api, 'getPipeline').mockRejectedValue(new Error('gone'))
    wrap(<PipelineEdit />)
    await waitFor(() => expect(screen.getByText(/Could not load this pipeline: gone/)).toBeInTheDocument())
    expect(screen.queryByText('Loading…')).toBeNull()
  })
})
