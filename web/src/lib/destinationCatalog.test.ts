import { describe, expect, it } from 'vitest'
import type { Connection, ConnectorCatalogEntry } from '../api/client'
import { approxRows, destinationGroups, sizeText, targetsByNamespace } from './destinationCatalog'

const conn = (name: string, connector: string, roles: Connection['roles'] = ['destination']) =>
  ({ id: name, name, connector, roles }) as Connection

const catalog = [
  { name: 'postgres', display_name: 'PostgreSQL' },
  { name: 'azure_sql', display_name: 'Azure SQL' },
] as ConnectorCatalogEntry[]

describe('destinationGroups', () => {
  it('groups destinations by connector under its product name, in name order, leaving sources out', () => {
    const groups = destinationGroups(
      [
        conn('wh', 'postgres'),
        conn('lake', 'azure_sql'),
        conn('src', 'postgres', ['source']),
        conn('a', 'postgres'),
      ],
      catalog,
    )
    expect(groups.map((g) => [g.name, g.connections.map((c) => c.name)])).toEqual([
      ['Azure SQL', ['lake']],
      ['PostgreSQL', ['a', 'wh']],
    ])
  })

  it('counts a connection that is both a source and a destination', () => {
    expect(destinationGroups([conn('both', 'postgres', ['source', 'destination'])], catalog)).toHaveLength(1)
  })
})

describe('targetsByNamespace', () => {
  const p = (id: string) => ({ id, name: id })

  it('groups the tables pipelines write by namespace, both in name order', () => {
    const groups = targetsByNamespace([
      { namespace: 'sales', table: 'refunds', pipeline: p('p1') },
      { namespace: 'analytics', table: 'orders', pipeline: p('p2') },
      { namespace: 'sales', table: 'orders', pipeline: p('p3') },
    ])
    expect(groups.map((g) => [g.namespace, g.tables.map((t) => t.table)])).toEqual([
      ['analytics', ['orders']],
      ['sales', ['orders', 'refunds']],
    ])
  })

  it('puts a target with no namespace under an empty one', () => {
    expect(targetsByNamespace([{ namespace: null, table: 'orders', pipeline: p('p1') }])).toEqual([
      { namespace: '', tables: [{ namespace: null, table: 'orders', pipeline: p('p1') }] },
    ])
  })
})

describe('counts and sizes', () => {
  it('says a row count is an estimate, and a missing one as a dash', () => {
    expect(approxRows(1234567)).toBe('≈ 1,234,567')
    expect(approxRows(null)).toBe('—')
  })

  it('gives a size in the largest unit under 1024', () => {
    expect(sizeText(512)).toBe('512 bytes')
    expect(sizeText(1536)).toBe('1.5 KB')
    expect(sizeText(50 * 1024 * 1024)).toBe('50 MB')
    expect(sizeText(null)).toBe('—')
  })
})
