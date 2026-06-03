import { fireEvent, render, screen, within } from '@testing-library/react'
import { describe, expect, it } from 'vitest'
import ConnectionForm from './ConnectionForm'
import type { ConnectorCatalogEntry } from '../api/client'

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
    expect(screen.queryByText('host *')).not.toBeInTheDocument() // config deferred to next step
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
    expect(screen.getByText('host *')).toBeInTheDocument() // required marker shown
    expect(screen.getByText('port')).toBeInTheDocument() // optional, no marker
    expect(screen.getByLabelText('password')).toHaveAttribute('type', 'password')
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

  it('renders an enum field as a radio group with the default selected', () => {
    gotoConfigure(azure, 'azuresql')
    const encrypt = screen.getByRole('group', { name: /encrypt/ })
    expect(within(encrypt).getByRole('radio', { name: 'yes' })).toBeChecked()
    expect(within(encrypt).getByRole('radio', { name: 'no' })).not.toBeChecked()
    const trust = screen.getByRole('group', { name: /trust_server_certificate/ })
    expect(within(trust).getByRole('radio', { name: 'no' })).toBeChecked()
  })

  it('prepopulates scalar fields that declare a default', () => {
    gotoConfigure(azure, 'azuresql')
    expect(screen.getByDisplayValue('ODBC Driver 18 for SQL Server')).toBeInTheDocument()
  })

  it('places consecutive enum fields in a shared 2-column row', () => {
    const { container } = gotoConfigure(azure, 'azuresql')
    const grid = container.querySelector('.field-grid')
    expect(grid).not.toBeNull()
    expect(grid!.querySelectorAll('fieldset')).toHaveLength(2) // encrypt + trust paired
  })
})
