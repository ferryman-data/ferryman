import { describe, expect, it } from 'vitest'
import type { FlowPipeline } from '../api/client'
import { connectionLineage, pathOf, pipelinesOf, standing, tableLineage } from './dataFlow'

const pipe = (over: Partial<FlowPipeline> & { id: string }): FlowPipeline => ({
  name: over.id,
  status: 'ACTIVE',
  last_run: { id: 'r', status: 'SUCCEEDED', queued_at: null, completed_at: null },
  source_connection_id: 'src',
  source_connection_name: 'Sales DB',
  source_connector: 'postgres',
  destination_connection_id: 'wh',
  destination_connection_name: 'Warehouse',
  destination_connector: 'postgres',
  reads_from: { namespace: 'sales', table: over.id, separator: '.' },
  writes_to: { namespace: 'dst', table: over.id, separator: '.' },
  succeeded_runs: 1,
  rows: 100,
  ...over,
})

const run = (status: string) => ({ id: 'r', status, queued_at: null, completed_at: null })
const names = (column: { name: string }[]) => column.map((n) => n.name)

describe('standing', () => {
  it('says a paused or disabled pipeline first, then how its last run went', () => {
    expect(standing({ status: 'PAUSED', last_run: run('FAILED') })).toEqual({
      text: 'Paused',
      tone: 'paused',
    })
    expect(standing({ status: 'DISABLED', last_run: null }).text).toBe('Disabled')
    expect(standing({ status: 'ACTIVE', last_run: null })).toEqual({ text: 'No runs yet', tone: 'idle' })
    expect(standing({ status: 'ACTIVE', last_run: run('CONFIG_ERROR') })).toEqual({
      text: 'Config error',
      tone: 'fail',
    })
    expect(standing({ status: 'ACTIVE', last_run: run('MERGING') }).text).toBe('Running')
    expect(standing({ status: 'ACTIVE', last_run: run('CANCELED') }).text).toBe('Canceled')
  })
})

describe('connectionLineage', () => {
  it('joins each source connection to each destination once, summing its pipelines', () => {
    const lineage = connectionLineage([
      pipe({ id: 'a', rows: 300 }),
      pipe({ id: 'b', rows: 700, last_run: run('FAILED') }),
      pipe({ id: 'c', rows: 0, destination_connection_id: 'lake', destination_connection_name: 'Lake' }),
    ])
    const [sources, destinations] = lineage.columns
    expect(sources).toEqual([
      expect.objectContaining({ kind: 'connection', name: 'Sales DB', pipelines: 3, failing: 1, rows: 1000 }),
    ])
    expect(destinations.map((n) => [n.name, n.rows])).toEqual([
      ['Lake', 0],
      ['Warehouse', 1000],
    ])
    expect(lineage.links).toEqual([
      { from: 'source|src', to: 'destination|wh', failing: true },
      { from: 'source|src', to: 'destination|lake', failing: false },
    ])
  })

  it('puts a connection that is both on each side, so no line turns back on itself', () => {
    const lineage = connectionLineage([
      pipe({ id: 'a', destination_connection_id: 'src', destination_connection_name: 'Sales DB' }),
    ])
    expect(lineage.columns.map(names)).toEqual([['Sales DB'], ['Sales DB']])
    expect(lineage.links).toEqual([{ from: 'source|src', to: 'destination|src', failing: false }])
  })

  it('places each card beside the ones it is joined to, so lines cross as little as they can', () => {
    const lineage = connectionLineage([
      pipe({
        id: 'a',
        source_connection_name: 'Alpha',
        destination_connection_id: 'z',
        destination_connection_name: 'Zulu',
      }),
      pipe({
        id: 'b',
        source_connection_id: 'y',
        source_connection_name: 'Yankee',
        destination_connection_id: 'b',
        destination_connection_name: 'Bravo',
      }),
    ])
    // In name order Bravo would sit across from Alpha, and the two lines would cross.
    expect(lineage.columns.map(names)).toEqual([
      ['Alpha', 'Yankee'],
      ['Zulu', 'Bravo'],
    ])
  })
})

describe('tableLineage', () => {
  it("shows a connection's pipelines between the tables they read and write", () => {
    const lineage = tableLineage(
      [
        pipe({ id: 'orders', rows: 1234, succeeded_runs: 3 }),
        pipe({ id: 'other', source_connection_id: 'x', destination_connection_id: 'y' }),
      ],
      'wh',
    )
    const [read, pipelines, written] = lineage.columns
    expect(read).toEqual([
      expect.objectContaining({ kind: 'table', name: 'sales.orders', connection: 'Sales DB' }),
    ])
    expect(pipelines).toEqual([
      expect.objectContaining({
        kind: 'pipeline',
        name: 'orders',
        pipelineId: 'orders',
        standing: { text: 'Succeeded', tone: 'ok' },
        runs: 3,
        rows: 1234,
      }),
    ])
    expect(names(written)).toEqual(['dst.orders'])
    expect(lineage.links).toEqual([
      { from: 'source|src|sales.orders', to: 'pipeline|orders', failing: false },
      { from: 'pipeline|orders', to: 'destination|wh|dst.orders', failing: false },
    ])
  })

  it('makes a table one pipeline writes and another reads a card on each side', () => {
    const lineage = tableLineage(
      [
        pipe({ id: 'in', writes_to: { namespace: 'dst', table: 't', separator: '.' } }),
        pipe({
          id: 'out',
          source_connection_id: 'wh',
          source_connection_name: 'Warehouse',
          reads_from: { namespace: 'dst', table: 't', separator: '.' },
          destination_connection_id: 'lake',
        }),
      ],
      'wh',
    )
    expect(names(lineage.columns[0])).toContain('dst.t')
    expect(names(lineage.columns[2])).toContain('dst.t')
  })

  it('joins a table two pipelines read to both, and counts them', () => {
    const lineage = tableLineage(
      [
        pipe({ id: 'a', rows: 5 }),
        pipe({ id: 'b', rows: 7, reads_from: { namespace: 'sales', table: 'a' } }),
      ],
      'src',
    )
    const read = lineage.columns[0].find((n) => n.name === 'sales.a')!
    expect(read).toMatchObject({ pipelines: 2, rows: 12 })
    expect(
      lineage.links
        .filter((l) => l.from === read.key)
        .map((l) => l.to)
        .sort(),
    ).toEqual(['pipeline|a', 'pipeline|b'])
  })
})

describe('pathOf', () => {
  it('follows a card upstream and down, never across to its siblings', () => {
    const lineage = tableLineage(
      [pipe({ id: 'a' }), pipe({ id: 'b', reads_from: { namespace: 'sales', table: 'a' } })],
      'src',
    )
    expect([...pathOf(lineage, 'pipeline|a')].sort()).toEqual([
      'destination|wh|dst.a',
      'pipeline|a',
      'source|src|sales.a',
    ])
    expect(pathOf(lineage, 'source|src|sales.a').size).toBe(5)
  })
})

describe('pipelinesOf', () => {
  it("lists a connection's pipelines, busiest first", () => {
    const all = [
      pipe({ id: 'a', rows: 1 }),
      pipe({ id: 'b', rows: 9 }),
      pipe({ id: 'c', source_connection_id: 'x', destination_connection_id: 'y' }),
    ]
    expect(pipelinesOf(all, 'src').map((p) => p.id)).toEqual(['b', 'a'])
    expect(pipelinesOf(all, null).map((p) => p.id)).toEqual(['c', 'b', 'a'])
  })
})
