// What a list's table shows besides its rows: "loading" before the first response, "empty"
// once a response had no items, and nothing when the load failed (the page shows the error).
export function listStatus(items: unknown[] | null, error: string | null): 'loading' | 'empty' | null {
  if (items === null) return error ? null : 'loading'
  return items.length === 0 ? 'empty' : null
}
