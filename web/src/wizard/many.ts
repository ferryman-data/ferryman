import type { DataLoss, Pipeline, PipelineCreate, StreamSchema } from '../api/client'
import { suggestName } from '../lib/schedule'
import { placeText } from '../lib/target'
import {
  defaultTargetTable,
  pipelineSpec,
  readConfigOf,
  sameNameIn,
  targetConfigOf,
  targetTableProblem,
  type TargetContext,
} from './route'

// The wizard of several tables: what each ticked table gets under one shared setup, or why it is
// left out. A table that can't take the setup is left out with a reason, never given another.

// The most tables one pass takes: each costs two connections to the source in the checks.
export const MAX_TABLES = 200
// How many schema reads or pre-flights are out at once.
export const POOL = 4
// The longest a pipeline's name may be (the API's Name).
export const MAX_NAME = 255

export type SchemaAnswer = { ok: true; schema: StreamSchema } | { ok: false; error: string }
// By table; absent: not answered yet.
export type Schemas = Record<string, SchemaAnswer>

// The columns a table's incremental read can follow: the source's own list, else any column.
function followable(schema: StreamSchema): string[] {
  return schema.cursor_columns ?? Object.keys(schema.columns)
}

// The columns the ticked tables can follow, with how many of them can: most common first, then
// by name.
export function cursorChoices(tables: string[], schemas: Schemas): { column: string; count: number }[] {
  const counts = new Map<string, number>()
  for (const table of tables) {
    const answer = Object.hasOwn(schemas, table) ? schemas[table] : undefined
    if (!answer?.ok) continue
    for (const column of followable(answer.schema)) counts.set(column, (counts.get(column) ?? 0) + 1)
  }
  return [...counts]
    .map(([column, count]) => ({ column, count }))
    .sort((a, b) => b.count - a.count || a.column.localeCompare(b.column, 'en-US'))
}

export function cursorLabel(column: string, count: number, of: number): string {
  return `${column}: ${count.toLocaleString('en-US')} of ${of.toLocaleString('en-US')} ${of === 1 ? 'table' : 'tables'}`
}

// Everything the tables of one pass share.
export interface Setup {
  sourceConnId: string
  destConnId: string
  // A table as the source names it, with its namespace: what a pipeline's name starts with.
  sourcePlaceOf: (table: string) => string
  destName: string
  // The source namespace each pipeline carries; empty when the connection fixes it.
  sourceNamespaceSent: string
  destNamespaceFixed: boolean
  target: TargetContext
  readStrategy: string
  cursor: string
  writeMode: string
  deleteStrategy: string
  lineage: string[]
  // Sent for INCREMENTAL only; null: no cap.
  rowCap: number | null
  // The organization's pipeline names; null when they can't be listed.
  existingNames: string[] | null
  // Every table the source lists in the namespace read, ticked or not: with both ends in one
  // database's namespace, each is a place a default target must not land on.
  listed: string[]
  // Pre-flight's refusal of this very request, in its words; null when it passed, couldn't run
  // or hasn't answered. A table refused holds no name another table could take.
  refused: (spec: Record<string, unknown>) => string | null
}

export type Fit =
  // Its columns haven't been read yet.
  | { table: string; state: 'waiting' }
  | { table: string; state: 'out'; reason: string; retry?: 'schema' }
  | {
      table: string
      state: 'fits'
      name: string
      targetTable: string
      // Where it writes, in the destination's words; null for a destination that names no table.
      writesTo: string | null
      // What pre-flight is asked about; create sends it with the name and the schedule.
      spec: Record<string, unknown>
    }

// Every ticked table, in the order given. Target tables and pipeline names are given out in
// that order, so of two tables that would take one name the later moves or is left out.
export function fitTables(tables: string[], schemas: Schemas, setup: Setup): Fit[] {
  const ctx = setup.target
  const same = sameNameIn(ctx.ignoreCase)
  const targets: { table: string; by: string }[] = []
  const names = new Set<string>()
  const holder = (target: string) => targets.find((t) => same(t.table, target))
  // Both ends are one database's one namespace: every ticked table is then a place a target
  // could land on.
  const oneSchema = ctx.sameDatabase && same(ctx.namespace, ctx.sourceNamespace)
  // The ticked tables with them: a table ticked from a draft may no longer be listed.
  const sourceTables = oneSchema ? [...new Set([...tables, ...setup.listed])] : []

  return tables.map((table): Fit => {
    const out = (reason: string): Fit => ({ table, state: 'out', reason })
    const answer = Object.hasOwn(schemas, table) ? schemas[table] : undefined
    if (!answer) return { table, state: 'waiting' }
    if (!answer.ok)
      return { table, state: 'out', reason: `Couldn't read its columns: ${answer.error}`, retry: 'schema' }
    const schema = answer.schema
    if (Object.keys(schema.columns).length === 0) return out('It has no columns to copy')
    if (schema.primary_key.length === 0) return out('It has no primary key')
    if (setup.readStrategy === 'INCREMENTAL' && !followable(schema).includes(setup.cursor))
      return out(`It has no column ${setup.cursor} to read incrementally by`)
    if (setup.readStrategy === 'CDC' && schema.cdc === false) return out('It has no change feed to read')

    // A fallback name must not land on another table of the source, ticked or not, fitting or
    // left out: with both ends in one schema that pipeline would write over a table it doesn't
    // read, and REPLACE would empty it.
    const targetTable = defaultTargetTable(
      ctx,
      table,
      (t) => Boolean(holder(t)) || sourceTables.some((other) => same(other, t)),
    )
    const writesTo = ctx.schema ? placeText(ctx.namespace, targetTable, ctx.separator) : null
    if (ctx.schema) {
      // No name was free of them: the name it is left with is still another of the source's tables.
      if (sourceTables.some((other) => other !== table && same(other, targetTable)))
        return out(`${writesTo} is another table of the source: create this one on its own to name its table`)
      const other = holder(targetTable)
      if (other) return out(`${other.by} in this list would write ${writesTo} too`)
      const problem = targetTableProblem(ctx, table, targetTable)
      if (problem) return out(problem)
    }

    // As the name is sent (createBody trims it) and as the API measures it: in characters, where
    // one outside the basic plane is one, not the two units JavaScript's length counts.
    const name = suggestName(setup.sourcePlaceOf(table), setup.destName).trim()
    const nameLength = [...name].length
    if (nameLength > MAX_NAME)
      return out(
        `Its pipeline name would be ${nameLength.toLocaleString('en-US')} characters, and the most is ${MAX_NAME}: create this one on its own to name it`,
      )
    if (setup.existingNames?.includes(name) || names.has(name))
      return out(`A pipeline named ${name} already exists: create this one on its own to name it`)

    const spec = pipelineSpec({
      sourceConnId: setup.sourceConnId,
      destConnId: setup.destConnId,
      stream: table,
      readStrategy: setup.readStrategy,
      writeMode: setup.writeMode,
      deleteStrategy: setup.deleteStrategy,
      primaryKey: schema.primary_key,
      readConfig: readConfigOf({
        readStrategy: setup.readStrategy,
        cursor: setup.cursor,
        namespace: setup.sourceNamespaceSent,
        options: null,
        columns: undefined,
      }),
      targetConfig: targetConfigOf(ctx, targetTable, setup.destNamespaceFixed),
      lineage: setup.lineage,
      rowCap: setup.rowCap,
    })
    const refusal = setup.refused(spec)
    if (refusal) return out(refusal)

    targets.push({ table: targetTable, by: table })
    names.add(name)
    return { table, state: 'fits', name, targetTable, writesTo, spec }
  })
}

// A setting as it is compared: nothing sent, null and an object with nothing in it are one, and
// an object's keys in any order.
function settled(value: unknown): unknown {
  if (value === undefined || value === null) return null
  if (Array.isArray(value)) return value.map(settled)
  if (typeof value !== 'object') return value
  const entries = Object.entries(value as Record<string, unknown>)
    .map(([key, v]) => [key, settled(v)] as const)
    .filter(([, v]) => v !== null)
    .sort(([a], [b]) => (a < b ? -1 : a > b ? 1 : 0))
  return entries.length > 0 ? entries : null
}
const alike = (a: unknown, b: unknown) => JSON.stringify(settled(a)) === JSON.stringify(settled(b))

// Where a pipeline writes (its namespace and table) is compared both ways. Its destination's other
// options are held to what was sent: one stored that was not sent is a default the API filled in
// (create stores them with the pipeline, so a default that changes later doesn't move it).
function sameTarget(stored: Pipeline['target_config'], sent: PipelineCreate['target_config']): boolean {
  const a = stored ?? {}
  const b = sent ?? {}
  return ['namespace', 'table', ...Object.keys(b)].every((key) => alike(a[key], b[key]))
}

// The data loss a pipeline was created accepting, as an acceptance covers it (the column, the
// kind, both types and whether it is in the key), whoever accepted it and when, in any order.
function accepted(losses: DataLoss[] | null | undefined): string[] {
  return (losses ?? []).map((l) => [l.column, l.kind, l.from, l.to, l.key].join('\u0000')).sort()
}

// Whether a pipeline the API lists is the one this body would have made: every setting a create
// stores, as it stores them (the read settings as sent, the lineage columns sorted, the target
// settings with the destination's defaults filled in). For a create whose
// answer was lost: only the very pipeline that was sent may be taken for it.
export function sameAsSent(pipeline: Pipeline, sent: PipelineCreate): boolean {
  return (
    pipeline.name === sent.name &&
    pipeline.source_connection_id === sent.source_connection_id &&
    pipeline.destination_connection_id === sent.destination_connection_id &&
    pipeline.stream === sent.stream &&
    pipeline.read_strategy === sent.read_strategy &&
    pipeline.write_mode === sent.write_mode &&
    pipeline.delete_strategy === sent.delete_strategy &&
    pipeline.schedule_type === sent.schedule_type &&
    pipeline.type_change === (sent.type_change ?? 'STOP') &&
    pipeline.max_retries === sent.max_retries &&
    pipeline.retry_delay_seconds === sent.retry_delay_seconds &&
    alike(pipeline.primary_key_columns, sent.primary_key_columns) &&
    // Stored once each, sorted (the API's `_lineage`), whatever order they were sent in.
    alike([...new Set(pipeline.lineage_columns)].sort(), [...new Set(sent.lineage_columns ?? [])].sort()) &&
    alike(pipeline.read_config, sent.read_config) &&
    sameTarget(pipeline.target_config, sent.target_config) &&
    alike(pipeline.schedule_config, sent.schedule_config) &&
    alike(pipeline.max_rows_per_run, sent.max_rows_per_run) &&
    alike(pipeline.run_timeout_seconds, sent.run_timeout_seconds) &&
    alike(accepted(pipeline.data_loss_acknowledged), accepted(sent.acknowledged_data_loss))
  )
}
