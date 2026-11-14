export type SortDir = 'asc' | 'desc'

// The next order when a heading is pressed: its first order, then the other, then none, which
// is the order the server gave.
export function nextSort(
  current: { key: string; dir: SortDir } | null,
  key: string,
  first: SortDir,
): { key: string; dir: SortDir } | null {
  if (current?.key !== key) return { key, dir: first }
  return current.dir === first ? { key, dir: first === 'asc' ? 'desc' : 'asc' } : null
}
