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

function gotoConfigure(catalog: ConnectorCatalogEntry[], connectorLabel: string) {
  const r = render(<ConnectionForm catalog={catalog} onCreated={() => {}} onCancel={() => {}} />)
  fireEvent.click(screen.getByLabelText(connectorLabel))
  fireEvent.click(screen.getByText('Next'))
  return r
}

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

describe('ConnectionForm stepper', () => {
  it('starts on the Type step showing connector choices, not config fields', () => {
    render(<ConnectionForm catalog={catalog} onCreated={() => {}} onCancel={() => {}} />)
    expect(screen.getByLabelText('postgres')).toBeInTheDocument() // connector choice
    expect(screen.queryByText('Host *')).not.toBeInTheDocument() // config deferred to next step
  })

  it('disables Next until a connector is chosen', () => {
    render(<ConnectionForm catalog={catalog} onCreated={() => {}} onCancel={() => {}} />)
    expect(screen.getByText('Next')).toBeDisabled()
    fireEvent.click(screen.getByLabelText('postgres'))
    expect(screen.getByText('Next')).not.toBeDisabled()
  })

  it('reveals config inputs after advancing to Configure', () => {
    render(<ConnectionForm catalog={catalog} onCreated={() => {}} onCancel={() => {}} />)
    fireEvent.click(screen.getByLabelText('postgres'))
    fireEvent.click(screen.getByText('Next'))
    expect(screen.getByText('Host *')).toBeInTheDocument() // required marker shown
    expect(screen.getByText('Port')).toBeInTheDocument() // optional, no marker
    expect(screen.getByLabelText('Password')).toHaveAttribute('type', 'password')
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
    fireEvent.click(screen.getByLabelText('postgres'))
    fireEvent.click(screen.getByText('Next'))
    expect(screen.getByText('ⓘ')).toHaveAttribute('data-tip', 'Database server hostname.')
  })

  it('renders a yes/no enum field as a toggle switch reflecting the default', () => {
    gotoConfigure(azure, 'azuresql')
    expect(screen.getByRole('switch', { name: /encrypt/i })).toBeChecked() // default yes
    expect(screen.getByRole('switch', { name: /trust server certificate/i })).not.toBeChecked() // default no
  })

  it('renders a multi-value enum field as a radio group with the default selected', () => {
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
    gotoConfigure(sslCatalog, 'postgres')
    const group = screen.getByRole('group', { name: /sslmode/ })
    expect(within(group).getByRole('radio', { name: 'require' })).toBeChecked()
    expect(within(group).getByRole('radio', { name: 'disable' })).not.toBeChecked()
  })

  it('prepopulates scalar fields that declare a default', () => {
    gotoConfigure(azure, 'azuresql')
    expect(screen.getByDisplayValue('ODBC Driver 18 for SQL Server')).toBeInTheDocument()
  })

  it('edit mode prefills config, blanks the secret, and locks the connector', () => {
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
    // lands on Configure with non-secret fields prefilled
    expect(screen.getByDisplayValue('prod-pg')).toBeInTheDocument()
    expect(screen.getByDisplayValue('h')).toBeInTheDocument()
    // the kv: secret ref is never surfaced in the input
    const pw = screen.getByLabelText('Password')
    expect(pw).toHaveValue('')
    expect(pw).toHaveAttribute('placeholder')
    // role/connector are locked: Back shows the read-only note, not connector radios
    fireEvent.click(screen.getByText('Back'))
    expect(screen.getByText(/can.t be changed/i)).toBeInTheDocument()
    expect(screen.queryByLabelText('postgres')).not.toBeInTheDocument()
  })

  it('places yes/no enum fields as toggles within the 2-column grid', () => {
    const { container } = gotoConfigure(azure, 'azuresql')
    const grid = container.querySelector('.field-grid')
    expect(grid).not.toBeNull()
    expect(grid!.querySelectorAll('.toggle-field')).toHaveLength(2) // encrypt + trust
    expect(grid!.querySelectorAll('[role="switch"]')).toHaveLength(2)
  })
})
