import { fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { afterEach, describe, expect, it, vi } from 'vitest'
import ConnectionForm from './ConnectionForm'
import { api, type Connection, type ConnectorCatalogEntry } from '../api/client'

const azure: ConnectorCatalogEntry[] = [
  {
    name: 'azuresql',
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
    role: 'source',
    config_schema: {
      type: 'object',
      properties: {
        host: { type: 'string' },
        port: { type: 'integer' },
        dbname: { type: 'string' },
        user: { type: 'string' },
        password: { type: 'string', 'x-secret': true },
      },
      required: ['host', 'dbname', 'user'],
    },
    supported_strategies: ['FULL_LOAD'],
  },
]

function pick(cat: ConnectorCatalogEntry[], connectorName: string) {
  const r = render(<ConnectionForm catalog={cat} onCreated={() => {}} onCancel={() => {}} />)
  fireEvent.click(screen.getByRole('button', { name: new RegExp(connectorName) }))
  return r
}

describe('ConnectionForm single page', () => {
  it('shows connector cards and no fields until one is picked', () => {
    render(<ConnectionForm catalog={catalog} onCreated={() => {}} onCancel={() => {}} />)
    expect(screen.getByRole('button', { name: /postgres/ })).toBeInTheDocument()
    expect(screen.queryByText('Host *')).not.toBeInTheDocument()
    expect(screen.queryByText('Create connection')).not.toBeInTheDocument()
  })

  it('picking a connector collapses the picker and reveals fields', () => {
    pick(catalog, 'postgres')
    expect(screen.getByText('Host *')).toBeInTheDocument()
    expect(screen.getByText('Change')).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: /PostgreSQL database/ })).not.toBeInTheDocument()
  })

  it('Change reopens the picker grid', () => {
    pick(catalog, 'postgres')
    fireEvent.click(screen.getByText('Change'))
    expect(screen.getByRole('button', { name: /postgres/ })).toBeInTheDocument()
  })

  it('groups secret fields under a Credentials section', () => {
    pick(catalog, 'postgres')
    expect(screen.getByText('Credentials')).toBeInTheDocument()
    expect(screen.getByText('Connection')).toBeInTheDocument()
    expect(screen.getByLabelText('Password')).toHaveAttribute('type', 'password')
  })

  it('pairs host and port on one row', () => {
    const { container } = pick(catalog, 'postgres')
    const pair = container.querySelector('.field-pair')
    expect(pair).not.toBeNull()
    expect(pair!.textContent).toContain('Host')
    expect(pair!.textContent).toContain('Port')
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
    fireEvent.change(screen.getByLabelText(/^Dbname/), { target: { value: 'd' } })
    fireEvent.change(screen.getByLabelText(/^User/), { target: { value: 'u' } })
    fireEvent.submit(button.closest('form')!)
    await waitFor(() => expect(create).toHaveBeenCalledTimes(1))
  })

  it('disables Create until required fields are filled', () => {
    pick(catalog, 'postgres')
    expect(screen.getByText('Create connection')).toBeDisabled()
    fireEvent.change(screen.getByLabelText(/Name/), { target: { value: 'db' } })
    fireEvent.change(screen.getByLabelText(/Host/), { target: { value: 'h' } })
    fireEvent.change(screen.getByLabelText(/Dbname/), { target: { value: 'd' } })
    fireEvent.change(screen.getByLabelText(/User/), { target: { value: 'u' } })
    expect(screen.getByText('Create connection')).not.toBeDisabled()
  })

  it('renders a tooltip for fields that declare a description', () => {
    const withDesc: ConnectorCatalogEntry[] = [
      {
        name: 'postgres',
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
    fireEvent.click(screen.getByRole('button', { name: /postgres/ }))
    expect(screen.getByText('ⓘ')).toHaveAttribute('data-tip', 'Database server hostname.')
  })

  it('renders yes/no enums as toggles and prepopulates defaults', () => {
    pick(azure, 'azuresql')
    expect(screen.getByRole('switch', { name: /encrypt/i })).toBeChecked()
    expect(screen.getByRole('switch', { name: /trust server certificate/i })).not.toBeChecked()
    expect(screen.getByDisplayValue('ODBC Driver 18 for SQL Server')).toBeInTheDocument()
  })

  it('renders a multi-value enum as a radio group with the default selected', () => {
    const sslCatalog: ConnectorCatalogEntry[] = [
      {
        name: 'postgres',
        role: 'source',
        config_schema: {
          type: 'object',
          properties: {
            sslmode: {
              type: 'string',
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
    const group = screen.getByRole('group', { name: /sslmode/ })
    expect(within(group).getByRole('radio', { name: 'require' })).toBeChecked()
  })

  it('edit mode prefills, blanks the secret, and shows no picker or Change', () => {
    const existing: Connection = {
      id: 'c1',
      name: 'prod-pg',
      role: 'source',
      connector: 'postgres',
      config: { host: 'h', dbname: 'd', user: 'u', password: 'kv:abc123' },
    }
    render(
      <ConnectionForm catalog={catalog} existing={existing} onCreated={() => {}} onCancel={() => {}} />,
    )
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
    role: 'source',
    connector: 'postgres',
    config: { host: 'h', port: 5432, dbname: 'd', user: 'u', password: 'kv:abc123' },
  }

  function edit() {
    const update = vi.spyOn(api, 'updateConnection').mockResolvedValue(existing)
    render(
      <ConnectionForm catalog={catalog} existing={existing} onCreated={() => {}} onCancel={() => {}} />,
    )
    return update
  }

  it('re-sends the stored ref when only the name changes', async () => {
    const update = edit()
    fireEvent.change(screen.getByDisplayValue('prod-pg'), { target: { value: 'renamed' } })
    fireEvent.click(screen.getByText('Save changes'))
    await waitFor(() => expect(update).toHaveBeenCalled())
    expect(update.mock.calls[0][1].config).toEqual({
      host: 'h', port: 5432, dbname: 'd', user: 'u', password: 'kv:abc123',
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
