export function writesToText(
  target: { namespace: string | null; table: string } | null | undefined,
): string {
  if (!target) return '—'
  return target.namespace ? `${target.namespace}.${target.table}` : target.table
}

// One end of a route: the connection, where inside it (namespace.table), and optionally a link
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
