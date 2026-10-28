import type { ConnectorCatalogEntry } from '../api/client'

// Length in UTF-8 bytes, which is how a database counts an identifier: "é" is two.
export function byteLength(text: string): number {
  return new TextEncoder().encode(text).length
}

// How long a destination's names may be, and in what: Postgres counts UTF-8 bytes, SQL Server
// characters (UTF-16 units, as nvarchar and JavaScript count them). null: no limit worth checking.
export interface NameLimit {
  max: number
  unit: 'bytes' | 'characters'
  size: (text: string) => number
}

export function nameLimit(connector: ConnectorCatalogEntry | null | undefined): NameLimit | null {
  if (connector?.max_name_bytes != null)
    return { max: connector.max_name_bytes, unit: 'bytes', size: byteLength }
  if (connector?.max_name_chars != null)
    return { max: connector.max_name_chars, unit: 'characters', size: (text) => text.length }
  return null
}
