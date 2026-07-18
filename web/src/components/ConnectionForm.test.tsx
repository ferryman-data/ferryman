import { fireEvent, render, screen, within } from '@testing-library/react'
import { describe, expect, it } from 'vitest'
import ConnectionForm from './ConnectionForm'
import type { Connection, ConnectorCatalogEntry } from '../api/client'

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
