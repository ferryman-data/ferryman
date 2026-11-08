import { describe, expect, it } from 'vitest'
import type { Connection, ConnectorCatalogEntry } from '../api/client'
import { approxRows, destinationGroups, isDataRoutes, sizeText, tableMark } from './destinationCatalog'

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

describe('tableMark', () => {
  const pipeline = { id: 'p1', name: 'orders' }

  it('says a pipeline writes it, or that none does, only when pipelines were looked up', () => {
    expect(tableMark({ dataroute: true, pipeline }, true)).toBe('written')
    expect(tableMark({ dataroute: true, pipeline: null }, true)).toBe('no-pipeline')
    expect(tableMark({ dataroute: true, pipeline: null }, false)).toBe('dataroute')
    expect(tableMark({ dataroute: false, pipeline: null }, true)).toBeNull()
  })

  it('keeps tables DataRoute writes or wrote for the filter', () => {
    expect(isDataRoutes({ dataroute: false, pipeline })).toBe(true)
    expect(isDataRoutes({ dataroute: true, pipeline: null })).toBe(true)
    expect(isDataRoutes({ dataroute: false, pipeline: null })).toBe(false)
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
