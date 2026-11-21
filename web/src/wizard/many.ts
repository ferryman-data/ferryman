import type { StreamSchema } from '../api/client'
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

    // A fallback name must not land on another table this pass reads, fitting or left out: with
    // both ends in one schema that pipeline's target would be this pass's own source.
    const targetTable = defaultTargetTable(
      ctx,
      table,
      (t) => Boolean(holder(t)) || (oneSchema && tables.some((other) => same(other, t))),
    )
    const writesTo = ctx.schema ? placeText(ctx.namespace, targetTable, ctx.separator) : null
    if (ctx.schema) {
      // No name was free of them: the name it is left with is still a table this pass reads.
      if (oneSchema && tables.some((read) => read !== table && same(read, targetTable)))
        return out(`${writesTo} is a table this pass reads: create this one on its own to name its table`)
      const other = holder(targetTable)
      if (other) return out(`${other.by} in this list would write ${writesTo} too`)
      const problem = targetTableProblem(ctx, table, targetTable)
      if (problem) return out(problem)
    }

    const name = suggestName(setup.sourcePlaceOf(table), setup.destName)
    if (name.length > MAX_NAME)
      return out(
        `Its pipeline name would be ${name.length.toLocaleString('en-US')} characters, and the most is ${MAX_NAME}: create this one on its own to name it`,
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
