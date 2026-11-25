// The lineage columns a pipeline may write to its table (#451), opt-in, each on its own: the
// server's `lineage_columns` values, the column each writes, and what it is in words.
export const LINEAGE = [
  {
    value: 'run_id',
    column: '_run_id',
    title: 'Run that wrote each row',
    help: 'Adds _run_id: the run that last inserted or changed the row, to find it on the Runs page. A row read again unchanged keeps the run that wrote it.',
  },
  {
    value: 'first_seen_at',
    column: '_first_seen_at',
    title: 'When each row first arrived',
    help: 'Adds _first_seen_at: when the row was first inserted. Later changes and soft deletes never move it; under REPLACE every run inserts the rows anew.',
  },
] as const

export type LineageColumn = (typeof LINEAGE)[number]['value']

// Turned on for a pipeline that already wrote rows: those rows have no value, and a first time
// for them can't be recovered.
export const LINEAGE_LATER =
  'Rows already in the table have no value in a column turned on now. A column turned off is kept, and no longer written.'

// In one order, as the server stores them.
export function lineageList(chosen: Iterable<string>): LineageColumn[] {
  const set = new Set(chosen)
  return LINEAGE.map((l) => l.value).filter((v) => set.has(v))
}

export function lineageNames(values: readonly string[]): string[] {
  return LINEAGE.filter((l) => values.includes(l.value)).map((l) => l.column)
}

export function lineageColumns(values: readonly string[]): string {
  return lineageNames(values).join(', ')
}
