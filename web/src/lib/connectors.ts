import type { ConnectorCatalogEntry } from '../api/client'

// A connector's product name ("PostgreSQL"), as the catalog gives it, never its stored key; the
// key only until the catalog has loaded, or for a connector no longer installed.
export function connectorName(catalog: ConnectorCatalogEntry[], key: string): string {
  return catalog.find((c) => c.name === key)?.display_name ?? key
}

// The connector's own word for the level above its tables ("Schema", "Container"), or null for
// one without such a level or before the catalog has loaded.
export function namespaceLabel(catalog: ConnectorCatalogEntry[], key: string): string | null {
  return catalog.find((c) => c.name === key && c.namespace)?.namespace?.label ?? null
}
