import { StrictMode } from 'react'
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import ConnectionForm from './ConnectionForm'
import { api, type Connection, type ConnectorCatalogEntry } from '../api/client'

const azure: ConnectorCatalogEntry[] = [
  {
    name: 'azuresql',
    display_name: 'SQL Server / Azure SQL',
    role: 'source',
    config_schema: {
      type: 'object',
      properties: {
        server: { type: 'string', description: 'host' },
        encrypt: { type: 'string', enum: ['yes', 'no'], default: 'yes', description: 'encrypt' },
        trust_server_certificate: {
          type: 'string',
          enum: ['yes', 'no'],
          default: 'no',
          description: 'trust',
        },
        odbc_driver: { type: 'string', default: 'ODBC Driver 18 for SQL Server', description: 'd' },
      },
      required: ['server'],
    },
    supported_strategies: ['FULL_LOAD'],
  },
]

const catalog: ConnectorCatalogEntry[] = [
  {
    name: 'postgres',
    display_name: 'PostgreSQL',
    role: 'source',
    config_schema: {
      type: 'object',
      // Shaped like the server's: titles, examples and layout hints live in the schema.
      properties: {
        host: { type: 'string', title: 'Host', examples: ['db.internal'] },
        port: { type: 'integer', title: 'Port', examples: [5432], 'x-pair': true, 'x-width': 'short' },
        dbname: { type: 'string', title: 'Database', examples: ['app'] },
        schema: { type: 'string', title: 'Schema', examples: ['public'], 'x-pair': true },
        user: { type: 'string', title: 'User', 'x-group': 'credentials' },
        password: { type: 'string', title: 'Password', 'x-secret': true },
      },
      required: ['host', 'dbname', 'user'],
    },
    supported_strategies: ['FULL_LOAD'],
  },
]

// Saving goes through the check first (#288). Here it passes, so a save follows at once, unless a
// test says otherwise.
const checkPasses = () =>
  vi.spyOn(api, 'checkConnection').mockResolvedValue({
    ok: true,
    checks: [{ role: 'source', check: 'Connects', outcome: 'passed', detail: null, fix: null }],
  })
beforeEach(() => {
  checkPasses()
  // No secret store, unless a test says otherwise: a secret is then the plain field.
  vi.spyOn(api, 'connectionSecretStores').mockResolvedValue([])
})

function pick(cat: ConnectorCatalogEntry[], connectorName: string) {
  const r = render(<ConnectionForm catalog={cat} onCreated={() => {}} onCancel={() => {}} />)
  // A card is named by the connector's display name alone; the key is not on it.
  const shown = cat.find((c) => c.name === connectorName)?.display_name ?? connectorName
  fireEvent.click(screen.getByRole('button', { name: shown }))
  return r
}

describe('ConnectionForm single page', () => {
  it('shows connector cards and no fields until one is picked', () => {
    render(<ConnectionForm catalog={catalog} onCreated={() => {}} onCancel={() => {}} />)
    expect(screen.getByRole('button', { name: 'PostgreSQL' })).toBeInTheDocument()
    expect(screen.queryByText('Host', { selector: 'label' })).not.toBeInTheDocument()
    expect(screen.queryByText('Create connection')).not.toBeInTheDocument()
  })

  it('offers the role as radios that say which is chosen, and lists the connectors for it', () => {
    const both: ConnectorCatalogEntry[] = [
      ...catalog,
      { ...catalog[0], name: 'warehouse', display_name: 'Warehouse', role: 'destination' },
    ]
    render(<ConnectionForm catalog={both} onCreated={() => {}} onCancel={() => {}} />)
    const source = screen.getByRole('radio', { name: /^Source/ })
    const destination = screen.getByRole('radio', { name: /^Destination/ })
    // A segmented toggle told a screen reader nothing about which was on.
    expect(source).toBeChecked()
    expect(source.closest('.option-card')).toHaveClass('on')
    expect(screen.getByRole('group', { name: 'Role' })).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'PostgreSQL' })).toBeInTheDocument()

    fireEvent.click(destination)

    expect(destination).toBeChecked()
    expect(source.closest('.option-card')).not.toHaveClass('on')
    expect(screen.getByRole('button', { name: 'Warehouse' })).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'PostgreSQL' })).toBeNull()
  })

  it('titles each connector card by its product name alone, never the key a connection stores', () => {
    render(<ConnectionForm catalog={catalog} onCreated={() => {}} onCancel={() => {}} />)
    const card = screen.getByRole('button', { name: 'PostgreSQL' })
    expect(card.querySelector('.t')).toHaveTextContent('PostgreSQL')
    expect(card).not.toHaveTextContent('postgres')

    fireEvent.click(card)

    // The summary over the form names it the same way.
    expect(screen.getByText('PostgreSQL', { selector: 'strong' })).toBeInTheDocument()
  })

  it("leads each connector card with the connector's icon, hidden from assistive tech", () => {
    render(<ConnectionForm catalog={catalog} onCreated={() => {}} onCancel={() => {}} />)
    const card = screen.getByRole('button', { name: /PostgreSQL/ })
    const icon = card.firstElementChild
    expect(icon).toHaveClass('connector-icon')
    expect(icon).toHaveAttribute('data-connector', 'postgres')
    expect(icon).toHaveAttribute('aria-hidden', 'true')
    // The card's name is its text alone: the icon adds nothing to it.
    expect(card).toHaveAccessibleName('PostgreSQL')
  })

  it('stands the picker on the page and puts the settings in a card once a connector is picked', () => {
    const { container } = render(
      <ConnectionForm catalog={catalog} onCreated={() => {}} onCancel={() => {}} />,
    )
    // The role and connector cards sat inside the form's card: cards on a card.
    expect(container.querySelector('form')).not.toHaveClass('card')
    expect(container.querySelector('form')).toHaveClass('picker-page')

    fireEvent.click(screen.getByRole('button', { name: /PostgreSQL/ }))

    expect(container.querySelector('form')).toHaveClass('card')
  })

  it('picking a connector collapses the picker and reveals fields', () => {
    pick(catalog, 'postgres')
    expect(screen.getByText('Host', { selector: 'label' })).toHaveTextContent('Host *')
    expect(screen.getByText('Change')).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: /PostgreSQL database/ })).not.toBeInTheDocument()
  })

  it('Change reopens the picker grid', () => {
    pick(catalog, 'postgres')
    fireEvent.click(screen.getByText('Change'))
    expect(screen.getByRole('button', { name: 'PostgreSQL' })).toBeInTheDocument()
  })

  it('groups secret fields under a Credentials section', () => {
    pick(catalog, 'postgres')
    expect(screen.getByText('Credentials')).toBeInTheDocument()
    expect(screen.getByText('Connection')).toBeInTheDocument()
    expect(screen.getByLabelText('Password')).toHaveAttribute('type', 'password')
  })

  it('pairs the fields the schema marks x-pair with the one before', () => {
    const { container } = pick(catalog, 'postgres')
    const pairs = [...container.querySelectorAll('.field-pair')].map((p) => p.textContent)
    expect(pairs).toHaveLength(2)
    expect(pairs[0]).toMatch(/Host.*Port/)
    expect(pairs[1]).toMatch(/Database.*Schema/)
  })

  // UX-10: labels were raw keys title-cased ("Dbname"), there were no placeholders, User sat
  // under Connection, Name had no required marker and the roles read "source"/"destination".
  it('labels fields with the schema title and shows its example as a placeholder', () => {
    pick(catalog, 'postgres')
    expect(screen.getByLabelText(/^Database/)).toHaveAttribute('placeholder', 'app')
    expect(screen.getByLabelText(/^Port/)).toHaveAttribute('placeholder', '5432')
    expect(screen.queryByText(/Dbname/)).toBeNull()
  })

  it('falls back to the key when a field has no title', () => {
    pick(azure, 'azuresql')
    expect(screen.getByLabelText(/^Server/)).toBeInTheDocument()
  })

  it('files the user with the password under Credentials', () => {
    const { container } = pick(catalog, 'postgres')
    const labels = [...container.querySelectorAll('.form-section, label')].map((e) =>
      e.classList.contains('form-section') ? `[${e.textContent}]` : e.textContent?.split(' ')[0],
    )
    expect(labels.indexOf('[Credentials]')).toBeLessThan(labels.indexOf('User'))
    expect(labels.indexOf('User')).toBeLessThan(labels.indexOf('Password'))
  })

  it('marks Name required and names the roles in sentence case', () => {
    const roles: ConnectorCatalogEntry[] = [...catalog, { ...catalog[0], role: 'destination' }]
    render(<ConnectionForm catalog={roles} onCreated={() => {}} onCancel={() => {}} />)
    expect(screen.getByRole('radio', { name: /^Source/ })).toBeInTheDocument()
    expect(screen.getByRole('radio', { name: /^Destination/ })).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: 'PostgreSQL' }))
    expect(screen.getByText('Name', { selector: 'label' })).toHaveTextContent('Name *')
  })

  it('submits as a form: the primary button is a submit button and Enter creates', async () => {
    // UX-02: the primary rule styles `.form .actions button[type='submit']`, and this was a
    // type="button" outside any <form>, so it rendered as an unstyled browser button.
    const create = vi.spyOn(api, 'createConnection').mockResolvedValue({} as Connection)
    pick(catalog, 'postgres')
    const button = screen.getByRole('button', { name: 'Create connection' })
    expect(button).toHaveAttribute('type', 'submit')
    expect(button.closest('form')).not.toBeNull()
    fireEvent.change(screen.getByLabelText(/^Name/), { target: { value: 'pg' } })
    fireEvent.change(screen.getByLabelText(/^Host/), { target: { value: 'h' } })
    fireEvent.change(screen.getByLabelText(/^Database/), { target: { value: 'd' } })
    fireEvent.change(screen.getByLabelText(/^User/), { target: { value: 'u' } })
    fireEvent.submit(button.closest('form')!)
    await waitFor(() => expect(create).toHaveBeenCalledTimes(1))
  })

  it('sends a password exactly as typed, spaces included', async () => {
    // The form trimmed secrets (only secrets) before sending, so a password with a leading or
    // trailing space was stored as a different one and every later connect failed to log in.
    const create = vi.spyOn(api, 'createConnection').mockResolvedValue({} as Connection)
    create.mockClear()
    pick(catalog, 'postgres')
    fireEvent.change(screen.getByLabelText(/^Name/), { target: { value: 'pg' } })
    fireEvent.change(screen.getByLabelText(/^Host/), { target: { value: 'h' } })
    fireEvent.change(screen.getByLabelText(/^Database/), { target: { value: 'd' } })
    fireEvent.change(screen.getByLabelText(/^User/), { target: { value: 'u' } })
    fireEvent.change(screen.getByLabelText(/^Password/), { target: { value: ' pw ' } })
    fireEvent.submit(screen.getByRole('button', { name: 'Create connection' }).closest('form')!)
    await waitFor(() => expect(create).toHaveBeenCalledTimes(1))
    expect(create.mock.calls[0][0].config).toMatchObject({ password: ' pw ' })
  })

  it('does not count a whitespace-only secret as entered', () => {
    pick(
      [
        {
          ...catalog[0],
          config_schema: { ...catalog[0].config_schema, required: ['host', 'dbname', 'user', 'password'] },
        },
      ],
      'postgres',
    )
    fireEvent.change(screen.getByLabelText(/^Name/), { target: { value: 'pg' } })
    fireEvent.change(screen.getByLabelText(/^Host/), { target: { value: 'h' } })
    fireEvent.change(screen.getByLabelText(/^Database/), { target: { value: 'd' } })
    fireEvent.change(screen.getByLabelText(/^User/), { target: { value: 'u' } })
    fireEvent.change(screen.getByLabelText(/^Password/), { target: { value: '   ' } })
    expect(screen.getByText('Create connection')).toBeDisabled()
  })

  it('disables Create until required fields are filled', () => {
    pick(catalog, 'postgres')
    expect(screen.getByText('Create connection')).toBeDisabled()
    fireEvent.change(screen.getByLabelText(/Name/), { target: { value: 'db' } })
    fireEvent.change(screen.getByLabelText(/Host/), { target: { value: 'h' } })
    fireEvent.change(screen.getByLabelText(/Database/), { target: { value: 'd' } })
    fireEvent.change(screen.getByLabelText(/User/), { target: { value: 'u' } })
    expect(screen.getByText('Create connection')).not.toBeDisabled()
  })

  it('shows the help of a field that declares a description under it', () => {
    const withDesc: ConnectorCatalogEntry[] = [
      {
        name: 'postgres',
        display_name: 'PostgreSQL',
        role: 'source',
        config_schema: {
          type: 'object',
          properties: { host: { type: 'string', description: 'Database server hostname.' } },
          required: ['host'],
        },
        supported_strategies: ['FULL_LOAD'],
      },
    ]
    render(<ConnectionForm catalog={withDesc} onCreated={() => {}} onCancel={() => {}} />)
    fireEvent.click(screen.getByRole('button', { name: 'PostgreSQL' }))
    expect(screen.getByText('Database server hostname.')).toHaveClass('field-help')
  })

  // UX-15: the help's text sat inside the label, so the input's name was "Host * ⓘ Database server
  // hostname or IP address." It is under the field now, its description, never its name.
  it('keeps the help out of the field name and makes it the field description', () => {
    const withDesc: ConnectorCatalogEntry[] = [
      {
        name: 'postgres',
        display_name: 'PostgreSQL',
        role: 'source',
        config_schema: {
          type: 'object',
          properties: { host: { type: 'string', title: 'Host', description: 'Database server hostname.' } },
          required: ['host'],
        },
        supported_strategies: ['FULL_LOAD'],
      },
    ]
    render(<ConnectionForm catalog={withDesc} onCreated={() => {}} onCancel={() => {}} />)
    fireEvent.click(screen.getByRole('button', { name: 'PostgreSQL' }))
    expect(document.querySelector('[title]')).toBeNull()
    const input = screen.getByRole('textbox', { name: 'Host' })
    expect(input).toBeRequired()
    expect(input).toHaveAccessibleDescription('Database server hostname.')
  })

  it('renders yes/no enums as toggles and prepopulates defaults', () => {
    pick(azure, 'azuresql')
    expect(screen.getByRole('switch', { name: /encrypt/i })).toBeChecked()
    expect(screen.getByRole('switch', { name: /trust server certificate/i })).not.toBeChecked()
    expect(screen.getByDisplayValue('ODBC Driver 18 for SQL Server')).toBeInTheDocument()
  })

  it('lets an optional enum without a default go back to unset', async () => {
    // UX-32: once an sslmode was picked it could not be cleared to the server default.
    const create = vi.spyOn(api, 'createConnection').mockResolvedValue({} as Connection)
    const ssl: ConnectorCatalogEntry[] = [
      {
        name: 'postgres',
        display_name: 'PostgreSQL',
        role: 'source',
        config_schema: {
          type: 'object',
          properties: {
            sslmode: { type: 'string', title: 'SSL mode', enum: ['disable', 'require'] },
            odbc: { type: 'string', title: 'Driver', enum: ['17', '18'], default: '18' },
          },
          required: [],
        },
        supported_strategies: ['FULL_LOAD'],
      },
    ]
    pick(ssl, 'postgres')
    const group = screen.getByRole('group', { name: /SSL mode/ })
    expect(within(group).getByRole('radio', { name: 'Default' })).toBeChecked()
    fireEvent.click(within(group).getByRole('radio', { name: 'require' }))
    fireEvent.click(within(group).getByRole('radio', { name: 'Default' }))
    expect(within(group).getByRole('radio', { name: 'Default' })).toBeChecked()
    // A field with its own default has nothing to fall back to.
    expect(
      within(screen.getByRole('group', { name: /Driver/ })).queryByRole('radio', { name: 'Default' }),
    ).toBeNull()

    fireEvent.change(screen.getByLabelText(/^Name/), { target: { value: 'pg' } })
    fireEvent.submit(document.querySelector('form') as HTMLFormElement)
    await waitFor(() => expect(create).toHaveBeenCalled())
    expect(create.mock.calls[0][0].config).not.toHaveProperty('sslmode')
  })

  it('renders a multi-value enum as a radio group with the default selected', () => {
    const sslCatalog: ConnectorCatalogEntry[] = [
      {
        name: 'postgres',
        display_name: 'PostgreSQL',
        role: 'source',
        config_schema: {
          type: 'object',
          properties: {
            sslmode: {
              type: 'string',
              title: 'SSL mode',
              enum: ['disable', 'require', 'verify-full'],
              default: 'require',
              description: 'ssl',
            },
          },
          required: [],
        },
        supported_strategies: ['FULL_LOAD'],
      },
    ]
    pick(sslCatalog, 'postgres')
    const group = screen.getByRole('group', { name: /SSL mode/ })
    expect(within(group).getByRole('radio', { name: 'require' })).toBeChecked()
  })

  it('shows the default a connection saved without a setting runs on, and changes nothing by it', () => {
    const mssql = {
      id: 'c1',
      name: 'erp',
      roles: ['source'],
      connector: 'azuresql',
      database_key: 'c1',
      access_teams: null,
      cloud_credential: null,
      usable: true,
      config: { server: 'sql.example.net' },
    } as Connection
    render(<ConnectionForm catalog={azure} existing={mssql} onCreated={() => {}} onCancel={() => {}} />)
    expect(screen.getByRole('switch', { name: /encrypt/i })).toBeChecked()
    expect(screen.getByRole('switch', { name: /trust server certificate/i })).not.toBeChecked()
    // Not taken for a change of the settings, which asks for the secrets again.
    expect(screen.queryByText(/Re-enter the/)).toBeNull()
  })

  it("never offers its fields to the browser's saved sign-in to Ferryman", () => {
    pick(catalog, 'postgres')
    expect(screen.getByLabelText(/^Password/)).toHaveAttribute('autocomplete', 'new-password')
    expect(screen.getByLabelText(/^User/)).toHaveAttribute('autocomplete', 'off')
  })

  it('edit mode prefills, blanks the secret, and shows no picker or Change', () => {
    const existing: Connection = {
      id: 'c1',
      name: 'prod-pg',
      roles: ['source'],
      connector: 'postgres',
      database_key: 'c1',
      access_teams: null,
      cloud_credential: null,
      usable: true,
      config: { host: 'h', dbname: 'd', user: 'u', password: 'kv:abc123' },
    }
    render(<ConnectionForm catalog={catalog} existing={existing} onCreated={() => {}} onCancel={() => {}} />)
    expect(screen.getByDisplayValue('prod-pg')).toBeInTheDocument()
    expect(screen.getByDisplayValue('h')).toBeInTheDocument()
    const pw = screen.getByLabelText('Password')
    expect(pw).toHaveValue('')
    expect(pw).toHaveAttribute('placeholder')
    expect(screen.queryByText('Change')).not.toBeInTheDocument()
    expect(screen.queryByRole('button', { name: /PostgreSQL database/ })).not.toBeInTheDocument()
    expect(screen.getByText('Save changes')).toBeInTheDocument()
  })
})

describe('ConnectionForm edit keeps a stored secret only while settings are unchanged', () => {
  afterEach(() => vi.restoreAllMocks())

  const existing: Connection = {
    id: 'c1',
    name: 'prod-pg',
    roles: ['source'],
    connector: 'postgres',
    database_key: 'c1',
    access_teams: null,
    cloud_credential: null,
    usable: true,
    config: { host: 'h', port: 5432, dbname: 'd', user: 'u', password: 'kv:abc123' },
  }

  function edit() {
    const update = vi
      .spyOn(api, 'updateConnection')
      .mockResolvedValue({ ...existing, restarted: [], warnings: [] })
    render(<ConnectionForm catalog={catalog} existing={existing} onCreated={() => {}} onCancel={() => {}} />)
    return update
  }

  // A change that moves pipelines restarts them from the beginning (#130): the server's dry run
  // names them, and nothing is saved until the dialog is confirmed.
  const restarted = [
    { id: 'p1', name: 'orders', ends: ['source' as const], drops_slot: true, deletes_missing: true },
  ]
  const moving = (saved = { ...existing, restarted, warnings: [] }) =>
    vi
      .spyOn(api, 'updateConnection')
      .mockImplementation(async (_id, _body, opts) =>
        opts?.dryRun ? { ...existing, restarted, warnings: [] } : saved,
      )

  it('asks before a change that restarts pipelines, naming each, and saves only once confirmed', async () => {
    const saved = { ...existing, restarted, warnings: [] }
    const update = moving(saved)
    const onCreated = vi.fn()
    render(<ConnectionForm catalog={catalog} existing={existing} onCreated={onCreated} onCancel={() => {}} />)
    expect(screen.getByText(/restarts the pipelines it moves/)).toBeInTheDocument()
    fireEvent.click(screen.getByText('Save changes'))
    const dialog = await screen.findByRole('dialog', { name: 'Restart pipelines' })
    expect(dialog).toHaveTextContent(
      "orders: its source moves; its replication slot on the old server is dropped; rows the new source doesn't have are deleted from its destination",
    )
    expect(update).toHaveBeenCalledTimes(1)
    expect(update.mock.calls[0][2]).toEqual({ dryRun: true })
    expect(onCreated).not.toHaveBeenCalled()
    // The check comes first (#288); a change that restarts pipelines then waits for the button.
    await waitFor(() => expect(screen.getByRole('button', { name: 'Save and restart' })).toBeEnabled())
    expect(onCreated).not.toHaveBeenCalled()
    fireEvent.click(screen.getByRole('button', { name: 'Save and restart' }))
    await screen.findByRole('dialog', { name: 'Connection saved' })
    expect(onCreated).not.toHaveBeenCalled()
    // Saved, the dialog stays with its checks until it is closed, which is the way on.
    fireEvent.click(await screen.findByRole('button', { name: 'Close' }))
    await waitFor(() => expect(onCreated).toHaveBeenCalledWith(saved))
    expect(update).toHaveBeenCalledTimes(2)
    expect(update.mock.calls[1][2]).toBeUndefined()
    expect(update.mock.calls[1][1].confirmed_restarts).toEqual(['p1'])
  })

  it('saves what the dialog was asked about, not what the fields say since', async () => {
    // Copilot on #159: the fields stay editable while the dry run is out.
    const update = moving()
    render(<ConnectionForm catalog={catalog} existing={existing} onCreated={() => {}} onCancel={() => {}} />)
    fireEvent.click(screen.getByText('Save changes'))
    await screen.findByRole('dialog', { name: 'Restart pipelines' })
    fireEvent.change(screen.getByDisplayValue('prod-pg'), { target: { value: 'typed-after' } })
    await waitFor(() => expect(screen.getByRole('button', { name: 'Save and restart' })).toBeEnabled())
    fireEvent.click(screen.getByRole('button', { name: 'Save and restart' }))
    await waitFor(() => expect(update).toHaveBeenCalledTimes(2))
    expect(update.mock.calls[1][1].name).toBe(update.mock.calls[0][1].name)
  })

  it('saves under StrictMode, which runs its effects twice', async () => {
    // Copilot on #159: the guard was cleared by StrictMode's extra cleanup and never set again.
    const update = edit()
    const onCreated = vi.fn()
    render(
      <StrictMode>
        <ConnectionForm catalog={catalog} existing={existing} onCreated={onCreated} onCancel={() => {}} />
      </StrictMode>,
    )
    fireEvent.click(screen.getAllByText('Save changes').at(-1)!)
    // Saved, the dialog stays with its checks until it is closed, which is the way on.
    fireEvent.click(await screen.findByRole('button', { name: 'Close' }))
    await waitFor(() => expect(onCreated).toHaveBeenCalled())
    expect(update).toHaveBeenCalledTimes(2)
  })

  it('saves nothing when the form is left before its dry run answers', async () => {
    // Copilot on #159: Cancel stays enabled while the dry run is out.
    let answer: (v: Awaited<ReturnType<typeof api.updateConnection>>) => void = () => {}
    const update = vi
      .spyOn(api, 'updateConnection')
      .mockImplementationOnce(() => new Promise((resolve) => (answer = resolve)))
    const onCreated = vi.fn()
    const { unmount } = render(
      <ConnectionForm catalog={catalog} existing={existing} onCreated={onCreated} onCancel={() => {}} />,
    )
    fireEvent.click(screen.getByText('Save changes'))
    await waitFor(() => expect(update).toHaveBeenCalledTimes(1))
    unmount()
    answer({ ...existing, restarted: [], warnings: [] })
    await new Promise((r) => setTimeout(r, 0))
    expect(update).toHaveBeenCalledTimes(1)
    expect(onCreated).not.toHaveBeenCalled()
  })

  it('saves nothing when the confirmation is canceled', async () => {
    const update = moving()
    const onCreated = vi.fn()
    render(<ConnectionForm catalog={catalog} existing={existing} onCreated={onCreated} onCancel={() => {}} />)
    fireEvent.click(screen.getByText('Save changes'))
    await screen.findByRole('dialog', { name: 'Restart pipelines' })
    const dialog = screen.getByRole('dialog', { name: 'Restart pipelines' })
    fireEvent.click(within(dialog).getByRole('button', { name: 'Cancel' }))
    await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument())
    expect(update).toHaveBeenCalledTimes(1)
    expect(onCreated).not.toHaveBeenCalled()
  })

  it('keeps a refusal of the confirmed save in the dialog', async () => {
    vi.spyOn(api, 'updateConnection').mockImplementation(async (_id, _body, opts) => {
      if (opts?.dryRun) return { ...existing, restarted, warnings: [] }
      throw new Error('This change moves pipelines with a run in progress: orders.')
    })
    render(<ConnectionForm catalog={catalog} existing={existing} onCreated={() => {}} onCancel={() => {}} />)
    fireEvent.click(screen.getByText('Save changes'))
    await screen.findByRole('dialog', { name: 'Restart pipelines' })
    await waitFor(() => expect(screen.getByRole('button', { name: 'Save and restart' })).toBeEnabled())
    fireEvent.click(screen.getByRole('button', { name: 'Save and restart' }))
    expect(await screen.findByRole('alert')).toHaveTextContent('run in progress: orders')
    expect(screen.getByRole('dialog', { name: 'Restart pipelines' })).toBeInTheDocument()
  })

  it('saves at once a change that moves nothing, after its dry run', async () => {
    const update = edit()
    const onCreated = vi.fn()
    render(<ConnectionForm catalog={catalog} existing={existing} onCreated={onCreated} onCancel={() => {}} />)
    fireEvent.click(screen.getAllByText('Save changes').at(-1)!)
    // Saved, the dialog stays with its checks until it is closed, which is the way on.
    fireEvent.click(await screen.findByRole('button', { name: 'Close' }))
    await waitFor(() => expect(onCreated).toHaveBeenCalled())
    expect(update.mock.calls.map((c) => c[2])).toEqual([{ dryRun: true }, undefined])
    // Confirming none: the server refuses a save that would restart one after all.
    expect(update.mock.calls[1][1].confirmed_restarts).toEqual([])
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument()
  })

  it('re-sends the stored ref when only the name changes', async () => {
    const update = edit()
    fireEvent.change(screen.getByDisplayValue('prod-pg'), { target: { value: 'renamed' } })
    fireEvent.click(screen.getByText('Save changes'))
    await waitFor(() => expect(update).toHaveBeenCalled())
    expect(update.mock.calls[0][1].config).toEqual({
      host: 'h',
      port: 5432,
      dbname: 'd',
      user: 'u',
      password: 'kv:abc123',
    })
  })

  it('asks for the secret again once a setting changes', () => {
    edit()
    fireEvent.change(screen.getByDisplayValue('h'), { target: { value: 'elsewhere' } })
    const pw = screen.getByLabelText(/Password/)
    expect(pw).not.toHaveAttribute('placeholder')
    expect(pw).toBeRequired()
    expect(screen.getByText(/Re-enter the password/i)).toBeInTheDocument()
    expect(screen.getByText('Save changes')).toBeDisabled()
  })

  it('sends the re-entered secret, never the stored ref, with changed settings', async () => {
    const update = edit()
    fireEvent.change(screen.getByDisplayValue('h'), { target: { value: 'elsewhere' } })
    fireEvent.change(screen.getByLabelText(/Password/), { target: { value: 'new-pw' } })
    fireEvent.click(screen.getByText('Save changes'))
    await waitFor(() => expect(update).toHaveBeenCalled())
    expect(update.mock.calls[0][1].config).toMatchObject({ host: 'elsewhere', password: 'new-pw' })
  })

  it('keeps the stored secret again when the setting is changed back', () => {
    edit()
    const host = screen.getByDisplayValue('h')
    fireEvent.change(host, { target: { value: 'elsewhere' } })
    fireEvent.change(host, { target: { value: 'h' } })
    expect(screen.getByLabelText(/Password/)).toHaveAttribute('placeholder')
    expect(screen.getByText('Save changes')).toBeEnabled()
  })
})

describe('ConnectionForm access', () => {
  afterEach(() => vi.restoreAllMocks())

  const fill = () => {
    fireEvent.change(screen.getByLabelText(/^Name/), { target: { value: 'pg' } })
    fireEvent.change(screen.getByLabelText(/^Host/), { target: { value: 'h' } })
    fireEvent.change(screen.getByLabelText(/^Database/), { target: { value: 'd' } })
    fireEvent.change(screen.getByLabelText(/^User/), { target: { value: 'u' } })
  }

  it('opens a new connection to everyone who can use connections', async () => {
    vi.spyOn(api, 'accessTeams').mockResolvedValue([{ key: 'team-1', name: 'Analysts' }])
    const create = vi.spyOn(api, 'createConnection').mockResolvedValue({} as Connection)
    pick(catalog, 'postgres')
    fill()
    expect(screen.getByRole('radio', { name: /^Everyone who can use connections/ })).toBeChecked()
    fireEvent.submit(screen.getByRole('button', { name: 'Create connection' }).closest('form')!)
    await waitFor(() => expect(create).toHaveBeenCalledTimes(1))
    expect(create.mock.calls[0][0].access_teams).toBeNull()
  })

  it('restricts a connection to admins and the teams ticked', async () => {
    vi.spyOn(api, 'accessTeams').mockResolvedValue([
      { key: 'team-1', name: 'Analysts' },
      { key: 'r1', name: 'analysts' },
    ])
    const create = vi.spyOn(api, 'createConnection').mockResolvedValue({} as Connection)
    pick(catalog, 'postgres')
    fill()
    fireEvent.click(screen.getByRole('radio', { name: /^Admins and the teams ticked/ }))
    const roles = await screen.findByRole('group', { name: 'Teams that can use it' })
    expect(within(roles).getByText('With none ticked, only admins can use it.')).toBeInTheDocument()
    fireEvent.click(within(roles).getByRole('checkbox', { name: 'analysts' }))
    fireEvent.submit(screen.getByRole('button', { name: 'Create connection' }).closest('form')!)
    await waitFor(() => expect(create).toHaveBeenCalledTimes(1))
    expect(create.mock.calls[0][0].access_teams).toEqual(['r1'])
  })

  it('shows and keeps a stored restriction when editing', async () => {
    vi.spyOn(api, 'accessTeams').mockResolvedValue([{ key: 'team-1', name: 'Analysts' }])
    const existing: Connection = {
      id: 'c1',
      name: 'finance',
      roles: ['source'],
      connector: 'postgres',
      database_key: 'c1',
      access_teams: ['team-1'],
      cloud_credential: null,
      usable: true,
      config: { host: 'h', dbname: 'd', user: 'u', password: 'kv:abc123' },
    }
    const update = vi
      .spyOn(api, 'updateConnection')
      .mockResolvedValue({ ...existing, restarted: [], warnings: [] })
    render(<ConnectionForm catalog={catalog} existing={existing} onCreated={() => {}} onCancel={() => {}} />)
    expect(screen.getByRole('radio', { name: /^Admins and the teams ticked/ })).toBeChecked()
    expect(await screen.findByRole('checkbox', { name: 'Analysts' })).toBeChecked()
    fireEvent.click(screen.getByText('Save changes'))
    await waitFor(() => expect(update).toHaveBeenCalled())
    expect(update.mock.calls[0][1].access_teams).toEqual(['team-1'])
  })
})

describe('ConnectionForm sign-in', () => {
  afterEach(() => vi.restoreAllMocks())

  const cloudCatalog: ConnectorCatalogEntry[] = [
    {
      ...catalog[0],
      cloud_sign_in: ['azure', 'aws'],
      cloud_replaces: ['password'],
      cloud_needs: { azure: 'A host ending in .postgres.database.azure.com.', aws: 'The rds_iam role.' },
    },
  ]
  const usable = [
    { id: 'c1', name: 'prod-azure', provider: 'azure' as const },
    { id: 'c2', name: 'prod-aws', provider: 'aws' as const },
  ]
  const fillAzure = () => {
    fireEvent.change(screen.getByLabelText(/^Name/), { target: { value: 'orders' } })
    fireEvent.change(screen.getByLabelText(/^Host/), {
      target: { value: 'prod.postgres.database.azure.com' },
    })
    fireEvent.change(screen.getByLabelText(/^Database/), { target: { value: 'app' } })
    fireEvent.change(screen.getByLabelText(/^User/), { target: { value: 'ferryman-app' } })
  }
  const chooseCredential = async (name: string) => {
    fireEvent.click(await screen.findByRole('combobox', { name: 'Cloud credential' }))
    fireEvent.click(screen.getByRole('option', { name: new RegExp(name) }))
  }

  it('signs in with a cloud credential in place of the password', async () => {
    vi.spyOn(api, 'connectionCloudCredentials').mockResolvedValue(usable)
    const create = vi.spyOn(api, 'createConnection').mockResolvedValue({} as Connection)
    pick(cloudCatalog, 'postgres')
    fillAzure()
    expect(screen.getByRole('radio', { name: /^Password/ })).toBeChecked()
    fireEvent.click(screen.getByRole('radio', { name: /^Cloud credential/ }))
    expect(screen.queryByLabelText('Password')).toBeNull()
    const save = screen.getByRole('button', { name: 'Create connection' })
    expect(save).toBeDisabled()
    await chooseCredential('prod-azure')
    // What this connector needs for that cloud, as the server says it.
    expect(screen.getByText('A host ending in .postgres.database.azure.com.')).toBeInTheDocument()
    fireEvent.submit(save.closest('form')!)
    await waitFor(() => expect(create).toHaveBeenCalledTimes(1))
    expect(create.mock.calls[0][0].cloud_credential_id).toBe('c1')
    expect(create.mock.calls[0][0].config).not.toHaveProperty('password')
  })

  it('keeps a connection s credential, even one the user may not give, and can go back to a password', async () => {
    vi.spyOn(api, 'connectionCloudCredentials').mockResolvedValue([])
    const existing: Connection = {
      id: 'x',
      name: 'orders',
      roles: ['source'],
      connector: 'postgres',
      database_key: 'x',
      access_teams: null,
      cloud_credential: { id: 'c9', name: 'finance-azure', provider: 'azure' },
      usable: true,
      config: {
        host: 'prod.postgres.database.azure.com',
        dbname: 'app',
        user: 'ferryman-app',
        sslmode: 'require',
      },
    }
    const update = vi
      .spyOn(api, 'updateConnection')
      .mockResolvedValue({ ...existing, restarted: [], warnings: [] })
    render(
      <ConnectionForm catalog={cloudCatalog} existing={existing} onCreated={() => {}} onCancel={() => {}} />,
    )
    expect(await screen.findByRole('combobox', { name: 'Cloud credential' })).toHaveTextContent(
      'finance-azure',
    )
    expect(screen.getByRole('radio', { name: /^Cloud credential/ })).toBeChecked()
    fireEvent.click(screen.getByText('Save changes'))
    // Each save asks for a dry run first: count the saves.
    const saves = () => update.mock.calls.filter((c) => !c[2]?.dryRun)
    await waitFor(() => expect(saves()).toHaveLength(1))
    // Saved, the dialog stays with its checks until it is closed, which is the way on.
    fireEvent.click(await screen.findByRole('button', { name: 'Close' }))
    expect(saves()[0][1].cloud_credential_id).toBe('c9')

    fireEvent.click(screen.getByRole('radio', { name: /^Password/ }))
    fireEvent.change(screen.getByLabelText('Password'), { target: { value: 'pw' } })
    fireEvent.click(screen.getByText('Save changes'))
    await waitFor(() => expect(saves()).toHaveLength(2))
    expect(saves()[1][1].cloud_credential_id).toBeNull()
    expect(saves()[1][1].config.password).toBe('pw')
  })

  it('says so when there is no credential to use', async () => {
    vi.spyOn(api, 'connectionCloudCredentials').mockResolvedValue([])
    pick(cloudCatalog, 'postgres')
    expect(
      await screen.findByText(
        'There is no cloud credential you can use. An admin adds them under Organization.',
      ),
    ).toBeInTheDocument()
    expect(screen.getByRole('radio', { name: /^Cloud credential/ })).toBeDisabled()
  })

  it('offers no choice for a connector that signs in only with a password', async () => {
    const credentials = vi.spyOn(api, 'connectionCloudCredentials')
    const create = vi.spyOn(api, 'createConnection').mockResolvedValue({} as Connection)
    pick(catalog, 'postgres')
    fillAzure()
    expect(screen.queryByRole('group', { name: 'Sign in with' })).toBeNull()
    expect(screen.queryByRole('radio', { name: /^Cloud credential/ })).toBeNull()
    fireEvent.submit(screen.getByRole('button', { name: 'Create connection' }).closest('form')!)
    await waitFor(() => expect(create).toHaveBeenCalledTimes(1))
    expect(create.mock.calls[0][0]).not.toHaveProperty('cloud_credential_id')
    expect(credentials).not.toHaveBeenCalled()
  })

  const sqlCatalog: ConnectorCatalogEntry[] = [
    {
      name: 'azuresql',
      display_name: 'SQL Server / Azure SQL',
      role: 'source',
      config_schema: {
        type: 'object',
        properties: {
          server: { type: 'string', title: 'Server' },
          database: { type: 'string', title: 'Database' },
          user: { type: 'string', title: 'User', 'x-group': 'credentials' },
          password: { type: 'string', title: 'Password', 'x-secret': true },
        },
        required: ['server', 'database'],
      },
      supported_strategies: ['FULL_LOAD'],
      cloud_sign_in: ['azure'],
      cloud_replaces: ['user', 'password'],
      cloud_needs: { azure: 'CREATE USER [app name] FROM EXTERNAL PROVIDER.' },
    },
  ]

  it('needs a user for an Azure SQL password, and none with a credential', async () => {
    vi.spyOn(api, 'connectionCloudCredentials').mockResolvedValue(usable)
    const create = vi.spyOn(api, 'createConnection').mockResolvedValue({} as Connection)
    pick(sqlCatalog, 'azuresql')
    fireEvent.change(screen.getByLabelText(/^Name/), { target: { value: 'orders' } })
    fireEvent.change(screen.getByLabelText(/^Server/), { target: { value: 'prod.database.windows.net' } })
    fireEvent.change(screen.getByLabelText(/^Database/), { target: { value: 'app' } })
    const save = screen.getByRole('button', { name: 'Create connection' })
    // With a password, User is required though the schema can't say so.
    expect(screen.getByText('User').closest('label')).toHaveTextContent('User *')
    expect(save).toBeDisabled()

    fireEvent.click(screen.getByRole('radio', { name: /^Cloud credential/ }))
    expect(screen.queryByLabelText(/^User/)).toBeNull()
    expect(screen.queryByLabelText('Password')).toBeNull()
    // Only the Azure credential: Azure SQL takes no AWS one.
    fireEvent.click(await screen.findByRole('combobox', { name: 'Cloud credential' }))
    expect(screen.getAllByRole('option').map((o) => o.textContent)).toEqual(['prod-azureMicrosoft Azure'])
    fireEvent.click(screen.getByRole('option', { name: /prod-azure/ }))
    expect(screen.getByText('CREATE USER [app name] FROM EXTERNAL PROVIDER.')).toBeInTheDocument()
    fireEvent.submit(save.closest('form')!)
    await waitFor(() => expect(create).toHaveBeenCalledTimes(1))
    expect(create.mock.calls[0][0].config).toEqual({ server: 'prod.database.windows.net', database: 'app' })
    expect(create.mock.calls[0][0].cloud_credential_id).toBe('c1')
  })
  const blobCatalog: ConnectorCatalogEntry[] = [
    {
      name: 'azureblob',
      display_name: 'Azure Blob Storage',
      role: 'source',
      config_schema: {
        type: 'object',
        properties: {
          account: { type: 'string', title: 'Storage account' },
          sas_token: { type: 'string', title: 'SAS token', 'x-secret': true },
        },
        required: ['account'],
      },
      supported_strategies: ['FULL_LOAD', 'INCREMENTAL'],
      cloud_sign_in: ['azure'],
      cloud_replaces: ['sas_token'],
      cloud_needs: { azure: 'The Storage Blob Data Reader role.' },
    },
  ]

  // Blob Storage signs in with a SAS token, not a password; the choice is named by its secret.
  it('names the other sign-in by the secret a credential replaces', async () => {
    vi.spyOn(api, 'connectionCloudCredentials').mockResolvedValue(usable)
    pick(blobCatalog, 'azureblob')
    expect(screen.getByRole('radio', { name: /^SAS token/ })).toBeChecked()
    expect(screen.queryByRole('radio', { name: /^Password/ })).toBeNull()
    expect(screen.getByLabelText('SAS token')).toHaveAttribute('type', 'password')
    fireEvent.click(screen.getByRole('radio', { name: /^Cloud credential/ }))
    expect(screen.queryByLabelText('SAS token')).toBeNull()
  })
})

describe('ConnectionForm roles', () => {
  afterEach(() => vi.restoreAllMocks())

  // A connector that is both a source and a destination has a third entry, its settings as a
  // connection that is both (the server merges the two schemas).
  const pgBoth: ConnectorCatalogEntry[] = [
    ...catalog,
    { ...catalog[0], role: 'destination', supported_strategies: undefined },
    { ...catalog[0], role: 'both', supported_strategies: undefined },
  ]

  it('offers Both only when some connector is both', () => {
    const { unmount } = render(<ConnectionForm catalog={catalog} onCreated={() => {}} onCancel={() => {}} />)
    expect(screen.queryByRole('radio', { name: /^Both/ })).toBeNull()
    unmount()
    render(<ConnectionForm catalog={pgBoth} onCreated={() => {}} onCancel={() => {}} />)
    fireEvent.click(screen.getByRole('radio', { name: /^Both/ }))
    expect(screen.getByRole('radio', { name: /^Both/ })).toBeChecked()
    expect(screen.getByText('Pipelines read from it and write to it.')).toBeInTheDocument()
    expect(screen.getByRole('button', { name: /PostgreSQL/ })).toBeInTheDocument()
  })

  it('creates a connection that is both with both roles', async () => {
    const create = vi.spyOn(api, 'createConnection').mockResolvedValue({} as Connection)
    render(<ConnectionForm catalog={pgBoth} onCreated={() => {}} onCancel={() => {}} />)
    fireEvent.click(screen.getByRole('radio', { name: /^Both/ }))
    fireEvent.click(screen.getByRole('button', { name: /PostgreSQL/ }))
    expect(screen.getByText('Both ·')).toBeInTheDocument()
    fireEvent.change(screen.getByLabelText(/^Name/), { target: { value: 'pg' } })
    fireEvent.change(screen.getByLabelText(/^Host/), { target: { value: 'h' } })
    fireEvent.change(screen.getByLabelText(/^Database/), { target: { value: 'd' } })
    fireEvent.change(screen.getByLabelText(/^User/), { target: { value: 'u' } })
    fireEvent.click(screen.getByRole('button', { name: 'Create connection' }))
    await waitFor(() => expect(create).toHaveBeenCalledTimes(1))
    expect(create.mock.calls[0][0]).toMatchObject({ roles: ['source', 'destination'], connector: 'postgres' })
  })

  const existing: Connection = {
    id: 'c1',
    name: 'prod-pg',
    roles: ['source'],
    connector: 'postgres',
    database_key: 'c1',
    access_teams: null,
    cloud_credential: null,
    usable: true,
    config: { host: 'h', dbname: 'd', user: 'u', password: 'kv:abc123' },
  }

  it('changes the role of a connection, among the ones its connector has, keeping its password', async () => {
    const update = vi
      .spyOn(api, 'updateConnection')
      .mockResolvedValue({ ...existing, restarted: [], warnings: [] })
    render(<ConnectionForm catalog={pgBoth} existing={existing} onCreated={() => {}} onCancel={() => {}} />)
    const role = screen.getByRole('group', { name: 'Role' })
    expect(within(role).getByRole('radio', { name: 'Source' })).toBeChecked()
    fireEvent.click(within(role).getByRole('radio', { name: 'Both' }))
    // A role is not a setting: the stored password is kept.
    expect(screen.getByLabelText('Password')).toHaveAttribute('placeholder')
    fireEvent.click(screen.getByText('Save changes'))
    await waitFor(() => expect(update).toHaveBeenCalled())
    expect(update.mock.calls[0][1]).toMatchObject({
      roles: ['source', 'destination'],
      config: { password: 'kv:abc123' },
    })
  })

  it('offers only the roles the connector has', () => {
    render(<ConnectionForm catalog={catalog} existing={existing} onCreated={() => {}} onCancel={() => {}} />)
    const role = screen.getByRole('group', { name: 'Role' })
    expect(
      within(role)
        .getAllByRole('radio')
        .map((r) => r.closest('label')?.textContent),
    ).toEqual(['Source'])
  })

  it("shows the server's reason when a role pipelines use is taken away", async () => {
    vi.spyOn(api, 'updateConnection').mockRejectedValue(
      new Error('Used as a source by pipelines: orders. Delete them first, or keep it a source.'),
    )
    render(
      <ConnectionForm
        catalog={pgBoth}
        existing={{ ...existing, roles: ['source', 'destination'] }}
        onCreated={() => {}}
        onCancel={() => {}}
      />,
    )
    const role = screen.getByRole('group', { name: 'Role' })
    expect(within(role).getByRole('radio', { name: 'Both' })).toBeChecked()
    fireEvent.click(within(role).getByRole('radio', { name: 'Destination' }))
    fireEvent.click(screen.getByText('Save changes'))
    expect(await screen.findByText(/Used as a source by pipelines: orders/)).toBeInTheDocument()
  })
})

describe('ConnectionForm runs at once', () => {
  afterEach(() => vi.restoreAllMocks())

  const fill = () => {
    fireEvent.change(screen.getByLabelText(/^Name/), { target: { value: 'pg' } })
    fireEvent.change(screen.getByLabelText(/^Host/), { target: { value: 'h' } })
    fireEvent.change(screen.getByLabelText(/^Database/), { target: { value: 'd' } })
    fireEvent.change(screen.getByLabelText(/^User/), { target: { value: 'u' } })
  }
  const limit = () => screen.getByLabelText(/^Runs at once/)
  const submit = () =>
    fireEvent.submit(screen.getByRole('button', { name: /Create connection|Save changes/ }).closest('form')!)
  const stored: Connection = {
    id: 'c1',
    name: 'prod-pg',
    roles: ['source'],
    connector: 'postgres',
    database_key: 'c1',
    access_teams: null,
    max_concurrent_runs: 3,
    cloud_credential: null,
    usable: true,
    config: { host: 'h', dbname: 'd', user: 'u', password: 'kv:abc123' },
  }

  it('sends no limit for a field left empty, and says what the field does', async () => {
    vi.spyOn(api, 'accessTeams').mockResolvedValue([])
    const create = vi.spyOn(api, 'createConnection').mockResolvedValue({} as Connection)
    pick(catalog, 'postgres')
    fill()
    expect(limit()).toHaveValue(null)
    expect(limit()).toHaveAccessibleDescription(
      'The most runs that use this connection at one time. Empty: no limit.',
    )
    submit()
    await waitFor(() => expect(create).toHaveBeenCalledTimes(1))
    expect(create.mock.calls[0][0].max_concurrent_runs).toBeNull()
  })

  it('sends the limit typed', async () => {
    vi.spyOn(api, 'accessTeams').mockResolvedValue([])
    const create = vi.spyOn(api, 'createConnection').mockResolvedValue({} as Connection)
    pick(catalog, 'postgres')
    fill()
    fireEvent.change(limit(), { target: { value: '4' } })
    submit()
    await waitFor(() => expect(create).toHaveBeenCalledTimes(1))
    expect(create.mock.calls[0][0].max_concurrent_runs).toBe(4)
  })

  it.each(['0', '1001', '2.5', '-1'])('refuses %s before anything is sent', async (value) => {
    vi.spyOn(api, 'accessTeams').mockResolvedValue([])
    const create = vi.spyOn(api, 'createConnection').mockResolvedValue({} as Connection)
    pick(catalog, 'postgres')
    fill()
    fireEvent.change(limit(), { target: { value } })
    fireEvent.blur(limit())
    expect(limit()).toBeInvalid()
    expect(
      screen.getByText('Enter a whole number from 1 to 1,000, or leave it empty for no limit.'),
    ).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Create connection' })).toBeDisabled()
    submit()
    await Promise.resolve()
    expect(create).not.toHaveBeenCalled()
  })

  it('refuses text the browser could not read as a number, which it hands over as empty', async () => {
    // A number field holding "e" or "--" has the value "": without this it would save as no limit
    // while the field still shows what was typed.
    vi.spyOn(api, 'accessTeams').mockResolvedValue([])
    const create = vi.spyOn(api, 'createConnection').mockResolvedValue({} as Connection)
    pick(catalog, 'postgres')
    fill()
    Object.defineProperty(limit(), 'validity', { value: { badInput: true }, configurable: true })
    fireEvent.change(limit(), { target: { value: '' } })
    fireEvent.input(limit())
    expect(limit()).toBeInvalid()
    expect(screen.getByRole('button', { name: 'Create connection' })).toBeDisabled()
    submit()
    await Promise.resolve()
    expect(create).not.toHaveBeenCalled()
  })

  it('forgets unreadable text once the connector is chosen again, when the field comes back empty', async () => {
    // The field is unmounted while the picker is open: what the browser couldn't read went with it.
    vi.spyOn(api, 'accessTeams').mockResolvedValue([])
    const create = vi.spyOn(api, 'createConnection').mockResolvedValue({} as Connection)
    pick(catalog, 'postgres')
    Object.defineProperty(limit(), 'validity', { value: { badInput: true }, configurable: true })
    fireEvent.input(limit())
    expect(limit()).toBeInvalid()

    fireEvent.click(screen.getByText('Change'))
    fireEvent.click(screen.getByRole('button', { name: 'PostgreSQL' }))
    fill()

    expect(limit()).toHaveValue(null)
    expect(limit()).toBeValid()
    expect(screen.getByRole('button', { name: 'Create connection' })).toBeEnabled()
    submit()
    await waitFor(() => expect(create).toHaveBeenCalledTimes(1))
    expect(create.mock.calls[0][0].max_concurrent_runs).toBeNull()
  })

  it('shows the stored limit, and sends it back unchanged with another edit', async () => {
    vi.spyOn(api, 'accessTeams').mockResolvedValue([])
    const update = vi
      .spyOn(api, 'updateConnection')
      .mockResolvedValue({ ...stored, restarted: [], warnings: [] })
    render(<ConnectionForm catalog={catalog} existing={stored} onCreated={() => {}} onCancel={() => {}} />)
    expect(limit()).toHaveValue(3)
    fireEvent.change(screen.getByLabelText(/^Name/), { target: { value: 'renamed' } })
    submit()
    await waitFor(() => expect(update).toHaveBeenCalledTimes(2))
    expect(update.mock.calls[1][1].max_concurrent_runs).toBe(3)
  })

  it('lifts the stored limit when the field is emptied', async () => {
    vi.spyOn(api, 'accessTeams').mockResolvedValue([])
    const update = vi
      .spyOn(api, 'updateConnection')
      .mockResolvedValue({ ...stored, restarted: [], warnings: [] })
    render(<ConnectionForm catalog={catalog} existing={stored} onCreated={() => {}} onCancel={() => {}} />)
    fireEvent.change(limit(), { target: { value: '' } })
    submit()
    await waitFor(() => expect(update).toHaveBeenCalledTimes(2))
    expect(update.mock.calls[0][1].max_concurrent_runs).toBeNull()
    expect(update.mock.calls[1][1].max_concurrent_runs).toBeNull()
  })
})

describe('ConnectionForm, the check before a save', () => {
  afterEach(() => vi.restoreAllMocks())

  const fill = () => {
    fireEvent.change(screen.getByLabelText(/^Name/), { target: { value: 'pg' } })
    fireEvent.change(screen.getByLabelText(/^Host/), { target: { value: 'db.internal' } })
    fireEvent.change(screen.getByLabelText(/^Database/), { target: { value: 'app' } })
    fireEvent.change(screen.getByLabelText(/^User/), { target: { value: 'u' } })
    fireEvent.change(screen.getByLabelText('Password'), { target: { value: 's3cret' } })
  }
  const failing = () =>
    vi.spyOn(api, 'checkConnection').mockResolvedValue({
      ok: false,
      checks: [
        {
          role: 'source',
          check: 'Connects',
          outcome: 'failed',
          detail: 'password authentication failed for user "u"',
          fix: null,
        },
      ],
    })
  const stored: Connection = {
    id: 'c1',
    name: 'prod-pg',
    roles: ['source'],
    connector: 'postgres',
    database_key: 'c1',
    access_teams: null,
    cloud_credential: null,
    usable: true,
    config: { host: 'h', dbname: 'd', user: 'u', password: 'kv:abc123' },
  }

  it('checks a new connection with what it would be created with, then creates it', async () => {
    vi.spyOn(api, 'accessTeams').mockResolvedValue([])
    const check = checkPasses()
    const create = vi.spyOn(api, 'createConnection').mockResolvedValue({} as Connection)
    pick(catalog, 'postgres')
    fill()

    fireEvent.submit(screen.getByRole('button', { name: 'Create connection' }).closest('form')!)

    await waitFor(() => expect(create).toHaveBeenCalledTimes(1))
    expect(check).toHaveBeenCalledTimes(1)
    expect(check.mock.calls[0][0]).toEqual({
      connector: 'postgres',
      roles: ['source'],
      config: { host: 'db.internal', dbname: 'app', user: 'u', password: 's3cret' },
    })
    expect(create.mock.calls[0][0].config).toEqual(check.mock.calls[0][0].config)
  })

  it('creates nothing when the check fails, and keeps what was typed', async () => {
    vi.spyOn(api, 'accessTeams').mockResolvedValue([])
    failing()
    const create = vi.spyOn(api, 'createConnection').mockResolvedValue({} as Connection)
    const onCreated = vi.fn()
    render(<ConnectionForm catalog={catalog} onCreated={onCreated} onCancel={() => {}} />)
    fireEvent.click(screen.getByRole('button', { name: 'PostgreSQL' }))
    fill()

    fireEvent.submit(screen.getByRole('button', { name: 'Create connection' }).closest('form')!)

    const dialog = await screen.findByRole('dialog', { name: 'Check connection' })
    expect(await within(dialog).findByText('password authentication failed for user "u"')).toBeInTheDocument()
    expect(within(dialog).getByRole('button', { name: 'Create connection' })).toBeDisabled()
    expect(create).not.toHaveBeenCalled()

    fireEvent.click(within(dialog).getByRole('button', { name: 'Cancel' }))
    await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull())
    expect(screen.getByLabelText(/^Host/)).toHaveValue('db.internal')
    expect(screen.getByLabelText('Password')).toHaveValue('s3cret')
    expect(create).not.toHaveBeenCalled()
    expect(onCreated).not.toHaveBeenCalled()
  })

  it('checks an edit against the connection it edits, after its dry run and before it saves', async () => {
    vi.spyOn(api, 'accessTeams').mockResolvedValue([])
    const order: string[] = []
    const check = vi.spyOn(api, 'checkConnection').mockImplementation(async () => {
      order.push('check')
      return { ok: true, checks: [] }
    })
    vi.spyOn(api, 'updateConnection').mockImplementation(async (_id, _body, opts) => {
      order.push(opts?.dryRun ? 'dry run' : 'save')
      return { ...stored, restarted: [], warnings: [] }
    })
    render(<ConnectionForm catalog={catalog} existing={stored} onCreated={() => {}} onCancel={() => {}} />)
    fireEvent.change(screen.getByLabelText(/^Name/), { target: { value: 'renamed' } })

    fireEvent.click(screen.getByText('Save changes'))

    await waitFor(() => expect(order).toEqual(['dry run', 'check', 'save']))
    expect(check.mock.calls[0][0]).toEqual({
      connection_id: 'c1',
      roles: ['source'],
      config: { host: 'h', dbname: 'd', user: 'u', password: 'kv:abc123' },
    })
  })

  it('saves no edit whose check failed', async () => {
    vi.spyOn(api, 'accessTeams').mockResolvedValue([])
    failing()
    const update = vi
      .spyOn(api, 'updateConnection')
      .mockResolvedValue({ ...stored, restarted: [], warnings: [] })
    render(<ConnectionForm catalog={catalog} existing={stored} onCreated={() => {}} onCancel={() => {}} />)

    fireEvent.click(screen.getByText('Save changes'))

    await screen.findByText('password authentication failed for user "u"')
    // The dry run only: nothing was saved.
    expect(update).toHaveBeenCalledTimes(1)
    expect(update.mock.calls[0][2]).toEqual({ dryRun: true })
  })
})

// The layout a connector asks for (design, 2026-11-23): rows of two at a readable width, each
// field sized for what it holds.
describe('ConnectionForm layout hints', () => {
  const withProps = (
    properties: Record<string, object>,
    required: string[] = [],
  ): ConnectorCatalogEntry[] => [
    {
      name: 'thing',
      display_name: 'Thing',
      role: 'source',
      config_schema: { type: 'object', properties, required },
      supported_strategies: ['FULL_LOAD'],
    } as ConnectorCatalogEntry,
  ]

  it('gives a short field only its width of a pair, and splits any other pair evenly', () => {
    const { container } = pick(catalog, 'postgres')
    const [hostPort, databaseSchema] = [...container.querySelectorAll('.field-pair')]
    expect(hostPort).toHaveClass('short-end')
    expect(databaseSchema).not.toHaveClass('short-end')
  })

  it('gives a field the schema marks full the whole row', () => {
    pick(
      withProps({ token: { type: 'string', title: 'Token', 'x-secret': true, 'x-width': 'full' } }),
      'thing',
    )
    expect(screen.getByLabelText('Token').closest('.field')).toHaveClass('wide')
    expect(screen.getByLabelText(/^Name/).closest('.field')).not.toHaveClass('wide')
  })

  it('takes a key of many lines in a text box of many lines, and sends it as typed', async () => {
    const create = vi.spyOn(api, 'createConnection').mockResolvedValue({} as Connection)
    const pem = '-----BEGIN PRIVATE KEY-----\nabc\ndef\n-----END PRIVATE KEY-----'
    pick(
      withProps({ key: { type: 'string', title: 'Private key', 'x-secret': true, 'x-multiline': true } }, [
        'key',
      ]),
      'thing',
    )
    const box = screen.getByLabelText(/^Private key/)
    expect(box.tagName).toBe('TEXTAREA')
    expect(box).toBeRequired()
    fireEvent.change(screen.getByLabelText(/^Name/), { target: { value: 'wh' } })
    fireEvent.change(box, { target: { value: pem } })
    fireEvent.submit(document.querySelector('form') as HTMLFormElement)
    await waitFor(() => expect(create).toHaveBeenCalled())
    expect(create.mock.calls[0][0].config.key).toBe(pem)
  })

  it('lists more choices than a row of radios holds in a select, named and described as the field', () => {
    const sslmode = {
      type: 'string',
      title: 'SSL mode',
      description: 'How strictly.',
      enum: ['disable', 'allow', 'prefer', 'require', 'verify-ca', 'verify-full'],
    }
    pick(withProps({ sslmode }), 'thing')
    const select = screen.getByRole('combobox', { name: 'SSL mode' })
    expect(select).toHaveTextContent('Default')
    expect(select).toHaveAccessibleDescription('How strictly.')
    expect(screen.queryByRole('radio', { name: 'require' })).not.toBeInTheDocument()
    fireEvent.click(select)
    fireEvent.click(screen.getByRole('option', { name: 'require' }))
    expect(select).toHaveTextContent('require')
  })

  it('keeps up to five choices as radios', () => {
    pick(withProps({ mode: { type: 'string', title: 'Mode', enum: ['a', 'b', 'c', 'd'] } }), 'thing')
    expect(within(screen.getByRole('group', { name: 'Mode' })).getAllByRole('radio')).toHaveLength(5)
  })
})

describe('ConnectionForm, a secret read from a secret store', () => {
  const STORE = { id: '11111111-2222-3333-4444-555555555555', name: 'Prod vault', type: 'azure_key_vault' }
  const offer = () =>
    vi.spyOn(api, 'connectionSecretStores').mockResolvedValue([{ ...STORE, allowed_names: ['db-*'] }])
  const saved: Connection = {
    id: 'c1',
    name: 'prod-pg',
    roles: ['source'],
    connector: 'postgres',
    database_key: 'c1',
    access_teams: null,
    cloud_credential: null,
    usable: true,
    config: { host: 'h', dbname: 'd', user: 'u', password: 'store:11111111222233334444555555555555/db-pass' },
    store_secrets: [{ setting: 'password', store_id: STORE.id, store_name: 'Prod vault', secret: 'db-pass' }],
  }

  it('offers no choice while there is no store to read from', async () => {
    pick(catalog, 'postgres')
    await waitFor(() => expect(api.connectionSecretStores).toHaveBeenCalled())
    expect(screen.queryByRole('radio', { name: 'From a secret store' })).not.toBeInTheDocument()
    expect(screen.getByLabelText('Password')).toHaveAttribute('type', 'password')
  })

  it('sends the store and the secret named, never a typed value', async () => {
    offer()
    const create = vi.spyOn(api, 'createConnection').mockResolvedValue({} as Connection)
    pick(catalog, 'postgres')
    fireEvent.change(screen.getByLabelText(/^Name/), { target: { value: 'prod-pg' } })
    fireEvent.change(screen.getByLabelText(/^Host/), { target: { value: 'h' } })
    fireEvent.change(screen.getByLabelText(/^Database/), { target: { value: 'd' } })
    fireEvent.change(screen.getByLabelText(/^User/), { target: { value: 'u' } })
    fireEvent.change(screen.getByLabelText('Password'), { target: { value: 'typed' } })
    fireEvent.click(await screen.findByRole('radio', { name: 'From a secret store' }))
    expect(screen.getByRole('button', { name: 'Create connection' })).toBeDisabled()
    expect(screen.getByText('Choose the secret store and name the secret for Password.')).toBeInTheDocument()
    expect(screen.getByText(/Prod vault gives out: db-\*\./)).toBeInTheDocument()
    // A name no vault has would be refused by the server: asked for again here.
    fireEvent.change(screen.getByLabelText(/^Secret name/), { target: { value: 'db_pass' } })
    expect(screen.getByRole('button', { name: 'Create connection' })).toBeDisabled()
    expect(
      screen.getByText(
        'A secret is named with letters, digits and hyphens only: correct the name for Password.',
      ),
    ).toBeInTheDocument()
    fireEvent.change(screen.getByLabelText(/^Secret name/), { target: { value: ' db-pass ' } })
    fireEvent.click(screen.getByRole('button', { name: 'Create connection' }))
    await waitFor(() => expect(create).toHaveBeenCalled())
    expect(create.mock.calls[0][0].config).toEqual({
      host: 'h',
      dbname: 'd',
      user: 'u',
      password: 'store:11111111222233334444555555555555/db-pass',
    })
  })

  it('forgets the secret named in a store when another connector is picked', async () => {
    offer()
    const two = [...catalog, { ...catalog[0], name: 'other', display_name: 'Other' }]
    pick(two, 'postgres')
    fireEvent.click(await screen.findByRole('radio', { name: 'From a secret store' }))
    fireEvent.change(screen.getByLabelText(/^Secret name/), { target: { value: 'db-pass' } })
    fireEvent.click(screen.getByRole('button', { name: 'Change' }))
    fireEvent.click(screen.getByRole('button', { name: 'Other' }))
    expect(await screen.findByRole('radio', { name: 'Entered here' })).toBeChecked()
    expect(screen.queryByLabelText(/^Secret name/)).not.toBeInTheDocument()
  })

  it('shows where a saved secret is read from, and keeps it through another change', async () => {
    // The user may not name a secret in this store: it is still shown, and kept.
    const update = vi
      .spyOn(api, 'updateConnection')
      .mockResolvedValue({ ...saved, restarted: [], warnings: [] } as never)
    render(<ConnectionForm catalog={catalog} existing={saved} onCreated={() => {}} onCancel={() => {}} />)
    expect(await screen.findByRole('radio', { name: 'From a secret store' })).toBeChecked()
    expect(screen.getByLabelText(/^Secret name/)).toHaveValue('db-pass')
    expect(screen.getByRole('combobox', { name: /Secret store/ })).toHaveTextContent('Prod vault')
    fireEvent.change(screen.getByDisplayValue('h'), { target: { value: 'other' } })
    fireEvent.click(screen.getByText('Save changes'))
    await waitFor(() => expect(update).toHaveBeenCalled())
    expect(update.mock.calls[0][1].config.password).toBe('store:11111111222233334444555555555555/db-pass')
  })

  it('asks for a typed value again when the store is given up', async () => {
    render(<ConnectionForm catalog={catalog} existing={saved} onCreated={() => {}} onCancel={() => {}} />)
    fireEvent.click(await screen.findByRole('radio', { name: 'Entered here' }))
    expect(screen.getByLabelText('Password')).toHaveValue('')
    expect(screen.getByLabelText('Password')).not.toHaveAttribute('placeholder')
  })

  it('sends an optional secret empty when the store is given up and nothing is typed', async () => {
    // Left out, the API keeps the secret it has, and the connection would go on reading the vault.
    const update = vi
      .spyOn(api, 'updateConnection')
      .mockResolvedValue({ ...saved, restarted: [], warnings: [] } as never)
    render(<ConnectionForm catalog={catalog} existing={saved} onCreated={() => {}} onCancel={() => {}} />)
    fireEvent.click(await screen.findByRole('radio', { name: 'Entered here' }))
    fireEvent.click(screen.getByText('Save changes'))
    await waitFor(() => expect(update).toHaveBeenCalled())
    expect(update.mock.calls[0][1].config).toEqual({ host: 'h', dbname: 'd', user: 'u', password: '' })
  })
})
