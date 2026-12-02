import type { Connection, DataLoss, PipelineCreate, ReadOptions, TargetSchema } from '../api/client'
import type { NameLimit } from '../lib/bytes'
import type { UnverifiedKey } from '../lib/key'
import { placeText } from '../lib/target'
import { nameMisfit } from '../lib/targetName'
import { namedAsWritten, type TargetOptions } from '../lib/targetOptions'

// Where a pipeline writes and what it sends, worked out once for the wizard of one table and
// the wizard of several: neither decides a target's name or a request's body itself.

export type WrittenTarget = {
  namespace: string | null
  table: string
  pipeline: { id: string; name: string }
}

// What deciding a target table needs, the same for every table of a route.
export interface TargetContext {
  // The destination's target_schema; undefined for a destination that declares none.
  schema: TargetSchema | undefined
  options: TargetOptions
  // The destination namespace written to; empty for a destination without one.
  namespace: string
  sourceNamespace: string
  // Names compared as the destination's database compares them (the catalog's names_ignore_case).
  ignoreCase: boolean
  // Both ends reach one database (equal database_keys): the table read is then a place.
  sameDatabase: boolean
  // The pipelines already writing the destination (listTargets).
  written: WrittenTarget[]
  limit: NameLimit | null
  separator?: string
  // The destination's word for its namespace, lower case; empty when it has none.
  noun: string
}

export function sameNameIn(ignoreCase: boolean): (a: string, b: string) => boolean {
  return (a, b) => (ignoreCase ? a.toLowerCase() === b.toLowerCase() : a === b)
}

function writer(ctx: TargetContext, table: string): WrittenTarget | undefined {
  const same = sameNameIn(ctx.ignoreCase)
  return ctx.written.find((t) => same(t.namespace ?? '', ctx.namespace) && same(t.table, table))
}

function isSourceTable(ctx: TargetContext, stream: string, table: string): boolean {
  const same = sameNameIn(ctx.ignoreCase)
  return ctx.sameDatabase && same(ctx.namespace, ctx.sourceNamespace) && same(table, stream)
}

// The pipeline already writing this table of the context's namespace, if any.
export function writerOf(ctx: TargetContext, table: string): string | null {
  return writer(ctx, table)?.pipeline.name ?? null
}

// The table a pipeline reading `stream` writes when nobody names one: the stream's name as the
// destination writes names. One that another pipeline already writes, or that is the table read,
// gets the source's namespace in front of it, if that is free. `alsoHeld` adds names held by
// something the context can't see (the other tables of one pass).
export function defaultTargetTable(
  ctx: TargetContext,
  stream: string,
  alsoHeld?: (table: string) => boolean,
): string {
  const held = (table: string) =>
    Boolean(writer(ctx, table)) || isSourceTable(ctx, stream, table) || Boolean(alsoHeld?.(table))
  // As the name is sent (targetConfigOf trims it): judged with a space at its end, a name passed
  // as free that, sent, was a table something else holds.
  const plain = namedAsWritten(ctx.schema, ctx.options, stream).trim()
  const fallback = ctx.sourceNamespace
    ? namedAsWritten(ctx.schema, ctx.options, `${ctx.sourceNamespace}_${stream}`).trim()
    : ''
  return held(plain) && fallback && !held(fallback) ? fallback : plain
}

// The first thing wrong with writing `table` for a pipeline reading `stream`; null when nothing is.
export function targetTableProblem(ctx: TargetContext, stream: string, table: string): string | null {
  // As the name is sent (targetConfigOf trims it): a space typed after it is no part of the table.
  const sent = table.trim()
  if (!sent) return 'Give the destination table a name.'
  const rule = ctx.schema?.properties?.table
  const misfit = nameMisfit(rule, sent)
  if (misfit) return `The ${(rule?.title ?? 'table').toLowerCase()} name ${misfit}`
  if (ctx.limit && ctx.limit.size(sent) > ctx.limit.max)
    return `The table name is ${ctx.limit.size(sent)} ${ctx.limit.unit}; the destination allows ${ctx.limit.max}. Name the destination table.`
  const place = placeText(ctx.namespace, sent, ctx.separator)
  const takenBy = writerOf(ctx, sent)
  if (takenBy) return `${takenBy} already writes ${place}.`
  if (isSourceTable(ctx, stream, sent))
    return `${place} is the table this pipeline reads. Name another destination table${ctx.noun ? ` or ${ctx.noun}` : ''}.`
  return null
}

export interface ReadChoice {
  readStrategy: string
  cursor: string
  // The source namespace the pipeline carries; empty when the connection fixes it.
  namespace: string
  options: ReadOptions | null
  // The columns copied; undefined: every column, a later one too.
  columns: string[] | undefined
}

export function readConfigOf(choice: ReadChoice): Record<string, unknown> | null {
  const config: Record<string, unknown> = {}
  if (choice.readStrategy === 'INCREMENTAL') config.cursor_column = choice.cursor
  if (choice.namespace) config.namespace = choice.namespace
  if (choice.options && Object.keys(choice.options).length > 0) config.options = choice.options
  if (choice.columns) config.columns = choice.columns
  return Object.keys(config).length > 0 ? config : null
}

export function targetConfigOf(
  ctx: TargetContext,
  table: string,
  namespaceFixed: boolean,
): Record<string, string> | undefined {
  if (!ctx.schema) return undefined
  return {
    ...ctx.options,
    ...(ctx.namespace && !namespaceFixed ? { namespace: ctx.namespace } : {}),
    table: table.trim(),
  }
}

// What a pipeline is, before its name and schedule: the body pre-flight is asked about, and the
// part of a create that pre-flight checked.
export interface SpecParts {
  sourceConnId: string
  destConnId: string
  stream: string
  readStrategy: string
  writeMode: string
  deleteStrategy: string
  primaryKey: string[]
  // How the user accepted a key the source can't prove unique (lib/key.ts); none: nothing to accept.
  unverifiedKey?: UnverifiedKey | null
  readConfig: Record<string, unknown> | null
  targetConfig: Record<string, string> | undefined
  lineage: string[]
  // Sent for a capped INCREMENTAL read only; null: no cap.
  rowCap: number | null
}

export function pipelineSpec(p: SpecParts): Record<string, unknown> {
  return {
    source_connection_id: p.sourceConnId,
    destination_connection_id: p.destConnId,
    read_strategy: p.readStrategy,
    write_mode: p.writeMode,
    delete_strategy: p.deleteStrategy,
    primary_key_columns: p.primaryKey,
    ...(p.unverifiedKey && { accept_unverified_key: p.unverifiedKey }),
    stream: p.stream,
    read_config: p.readConfig,
    target_config: p.targetConfig,
    lineage_columns: p.lineage,
    ...(p.rowCap !== null && { max_rows_per_run: p.rowCap }),
  }
}

// What only a create carries, on top of what pre-flight was asked about.
export interface CreateParts {
  name: string
  typeChange: string
  scheduleType: string
  scheduleConfig: Record<string, unknown> | null
  // null: the deployment's default.
  runTimeoutSeconds: number | null
  maxRetries: number
  retryDelaySeconds: number
  // The data loss pre-flight named that the user accepted; none: nothing to accept.
  dataLoss: DataLoss[]
}

export function createBody(spec: Record<string, unknown>, c: CreateParts): PipelineCreate {
  return {
    ...(spec as Omit<PipelineCreate, 'name' | 'schedule_type'>),
    name: c.name.trim(),
    type_change: c.typeChange,
    schedule_type: c.scheduleType,
    schedule_config: c.scheduleConfig,
    ...(c.runTimeoutSeconds !== null && { run_timeout_seconds: c.runTimeoutSeconds }),
    max_retries: c.maxRetries,
    retry_delay_seconds: c.retryDelaySeconds,
    ...(c.dataLoss.length > 0 && { acknowledged_data_loss: c.dataLoss }),
  }
}

// Whether a connection can be chosen for a new pipeline, for both wizards' pickers. One that can't
// stays listed, disabled with the reason: hiding it would leave people wondering where it went.
// A disabled connection takes no new pipeline; a paused one does, and its pipelines wait (#484).
export function connectionChoice(c: Pick<Connection, 'usable' | 'status'>): {
  disabled?: true
  note?: string
} {
  if (!c.usable) return { disabled: true, note: 'No access: restricted to other roles' }
  if (c.status === 'DISABLED') return { disabled: true, note: 'Disabled: no pipeline can be created on it' }
  if (c.status === 'PAUSED') return { note: 'Paused: its pipelines wait until it is resumed' }
  return {}
}
