import type { Place } from '../api/client'

// A table inside its namespace, joined as its connector says ('.', or '/' for a container).
export function placeText(namespace: string | null | undefined, table: string, separator = '.'): string {
  return namespace ? `${namespace}${separator}${table}` : table
}

export function writesToText(target: Place | null | undefined): string {
  if (!target) return '—'
  return placeText(target.namespace, target.table, target.separator)
}

// One end of a route: the connection, where inside it (placeText), and optionally a link
// to the connection.
export interface RouteEnd {
  connection: string
  place?: string | null
  href?: string
}

// The same end as text, for places that show the route as a plain string.
export function routeEndText(end: RouteEnd): string {
  return end.place ? `${end.connection} · ${end.place}` : end.connection
}
