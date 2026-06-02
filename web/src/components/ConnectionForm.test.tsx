import { render, screen } from '@testing-library/react'
import { describe, expect, it } from 'vitest'
import ConnectionForm from './ConnectionForm'
import type { ConnectorCatalogEntry } from '../api/client'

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

describe('ConnectionForm', () => {
  it('renders inputs from the connector config_schema', () => {
    render(<ConnectionForm catalog={catalog} onCreated={() => {}} onCancel={() => {}} />)
    expect(screen.getByText('host *')).toBeInTheDocument() // required marker shown
    expect(screen.getByText('port')).toBeInTheDocument() // optional, no marker
  })

  it('renders x-secret fields as password inputs', () => {
    render(<ConnectionForm catalog={catalog} onCreated={() => {}} onCancel={() => {}} />)
    expect(screen.getByLabelText('password')).toHaveAttribute('type', 'password')
  })
})
