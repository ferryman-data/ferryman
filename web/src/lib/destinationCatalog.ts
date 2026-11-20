import type { Connection, ConnectorCatalogEntry } from '../api/client'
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

// The tables a connection's pipelines write (/connections/{id}/targets), by namespace, both in
// name order: the Catalog's tree under a connection (#449), never read from the destination.
export interface Target {
  namespace: string | null
  table: string
  pipeline: { id: string; name: string }
}

export function targetsByNamespace(targets: Target[]): { namespace: string; tables: Target[] }[] {
  const groups = new Map<string, Target[]>()
  for (const t of targets) groups.set(t.namespace ?? '', [...(groups.get(t.namespace ?? '') ?? []), t])
  return [...groups.entries()]
    .sort(([a], [b]) => a.localeCompare(b))
    .map(([namespace, tables]) => ({
      namespace,
      tables: [...tables].sort((a, b) => a.table.localeCompare(b.table)),
    }))
}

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
