import { fireEvent, render, screen } from '@testing-library/react'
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
})
