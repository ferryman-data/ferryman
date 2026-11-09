import type { Connection, ConnectorCatalogEntry, DestinationTable } from '../api/client'
import { connectorName } from './connectors'

export interface DestinationGroup {
  connector: string
  name: string
  connections: Connection[]
}

// The Catalog's tree (#214): destination connections grouped by connector, each group headed by its
// product name, groups and connections in name order. A connector shows only when it has one.
export function destinationGroups(
  connections: Connection[],
  catalog: ConnectorCatalogEntry[],
): DestinationGroup[] {
  const groups = new Map<string, Connection[]>()
  for (const c of connections) {
    if (!c.roles.includes('destination')) continue
    groups.set(c.connector, [...(groups.get(c.connector) ?? []), c])
  }
  return [...groups.entries()]
    .map(([connector, items]) => ({
      connector,
      name: connectorName(catalog, connector),
      connections: [...items].sort((a, b) => a.name.localeCompare(b.name)),
    }))
    .sort((a, b) => a.name.localeCompare(b.name))
}

// What a table is to Ferryman. "written": a pipeline writes it. "no-pipeline": it has Ferryman's
// columns and no pipeline writes it, what a pipeline's delete leaves when it keeps the table.
// "ferryman": it has Ferryman's columns, and whether a pipeline writes it wasn't looked up (the
// viewer may not view pipelines), so it is never called "no pipeline". null: someone else's table.
export type TableMark = 'written' | 'no-pipeline' | 'ferryman' | null

export function tableMark(
  table: Pick<DestinationTable, 'ferryman' | 'pipeline'>,
  pipelinesShown: boolean,
): TableMark {
  if (table.pipeline) return 'written'
  if (!table.ferryman) return null
  return pipelinesShown ? 'no-pipeline' : 'ferryman'
}

export const MARK_TEXT: Record<Exclude<TableMark, null>, string> = {
  written: 'Written by a pipeline',
  'no-pipeline': 'No pipeline',
  ferryman: 'Ferryman table',
}

// The filter "Only tables Ferryman writes or wrote".
export const isFerrymans = (table: Pick<DestinationTable, 'ferryman' | 'pipeline'>) =>
  table.ferryman || table.pipeline !== null

// A row count is the database's estimate, said as one.
export function approxRows(rows: number | null): string {
  return rows === null ? '—' : `≈ ${rows.toLocaleString('en-US')}`
}

const UNITS = ['bytes', 'KB', 'MB', 'GB', 'TB']

export function sizeText(bytes: number | null): string {
  if (bytes === null) return '—'
  let value = bytes
  let unit = 0
  while (value >= 1024 && unit < UNITS.length - 1) {
    value /= 1024
    unit += 1
  }
  return unit === 0 ? `${bytes} bytes` : `${value < 10 ? value.toFixed(1) : Math.round(value)} ${UNITS[unit]}`
}
