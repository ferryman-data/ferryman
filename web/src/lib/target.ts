export function writesToText(
  target: { namespace: string | null; table: string } | null | undefined,
): string {
  if (!target) return '—'
  return target.namespace ? `${target.namespace}.${target.table}` : target.table
}
