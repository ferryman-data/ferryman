import { describe, expect, it } from 'vitest'
import type { ConnectorCatalogEntry } from '../api/client'
import { connectorName, namespaceLabel } from './connectors'

const catalog = [
  {
    name: 'postgres',
    display_name: 'PostgreSQL',
    role: 'source',
    namespace: { key: 'schema', label: 'Schema' },
  },
  {
    name: 'postgres',
    display_name: 'PostgreSQL',
    role: 'destination',
    namespace: { key: 'schema', label: 'Schema' },
  },
  {
    name: 'azureblob',
    display_name: 'Azure Blob Storage',
    role: 'source',
    namespace: { key: 'container', label: 'Container' },
  },
  { name: 'flat', display_name: 'Flat', role: 'source' },
] as ConnectorCatalogEntry[]

describe('connectorName', () => {
  it("names a connector as the catalog does, never by the key it's stored under", () => {
    expect(connectorName(catalog, 'postgres')).toBe('PostgreSQL')
    expect(connectorName(catalog, 'azureblob')).toBe('Azure Blob Storage')
  })

  it('falls back to the key for a connector the catalog lacks', () => {
    expect(connectorName([], 'postgres')).toBe('postgres')
  })
})

describe('namespaceLabel', () => {
  it("gives the connector's own word for the level above its tables", () => {
    expect(namespaceLabel(catalog, 'postgres')).toBe('Schema')
    expect(namespaceLabel(catalog, 'azureblob')).toBe('Container')
  })

  it('is null for a connector without one, or before the catalog loads', () => {
    expect(namespaceLabel(catalog, 'flat')).toBeNull()
    expect(namespaceLabel([], 'postgres')).toBeNull()
  })
})
