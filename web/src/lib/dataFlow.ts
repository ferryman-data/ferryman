import type { FlowPipeline, FlowWindow, JobRef, Place } from '../api/client'
import { isActive, statusLabel } from './runs'
import { placeText } from './target'

export const WINDOWS: { value: FlowWindow; label: string }[] = [
  { value: '24h', label: 'Last 24 hours' },
  { value: '7d', label: 'Last 7 days' },
  { value: '30d', label: 'Last 30 days' },
]

export type Tone = 'ok' | 'fail' | 'paused' | 'running' | 'idle'

export const TONE_CLASS: Record<Tone, string> = {
  ok: 'pill ok',
  fail: 'pill fail',
  paused: 'pill paused',
  running: 'pill running',
  idle: 'pill canceled',
}

// How a pipeline stands, in words: a paused or disabled pipeline says so first, then its last run.
export function standing(p: Pick<FlowPipeline, 'status' | 'last_run' | 'held_by'>): {
  text: string
  tone: Tone
} {
  // Its own state first, then its connection's (#484): held, nothing runs for it either way.
  // Asked of the connection only when the pipeline is itself active, as on the Pipelines page.
  const state = p.status === 'ACTIVE' ? (p.held_by?.state ?? 'ACTIVE') : p.status
  if (state === 'DISABLED') return { text: 'Disabled', tone: 'idle' }
  if (state === 'PAUSED') return { text: 'Paused', tone: 'paused' }
  const run = p.last_run
  if (!run) return { text: 'No runs yet', tone: 'idle' }
  if (run.status === 'FAILED' || run.status === 'CONFIG_ERROR')
    return { text: statusLabel(run.status), tone: 'fail' }
  // Queued is waiting (for a worker, or a retry for its backoff): nothing is moving yet.
  if (run.status === 'QUEUED') return { text: 'Queued', tone: 'running' }
  if (isActive(run.status)) return { text: 'Running', tone: 'running' }
  if (run.status === 'SUCCEEDED') return { text: 'Succeeded', tone: 'ok' }
  return { text: statusLabel(run.status), tone: 'idle' }
}

const isFailing = (p: FlowPipeline) => standing(p).tone === 'fail'
const isMoving = (p: FlowPipeline) => standing(p).text === 'Running'

export const count = (n: number, one: string, many: string) =>
  `${n.toLocaleString('en-US')} ${n === 1 ? one : many}`

export const readsText = (p: FlowPipeline) =>
  placeText(p.reads_from.namespace, p.reads_from.table, p.reads_from.separator)
export const writesText = (p: FlowPipeline) =>
  placeText(p.writes_to.namespace, p.writes_to.table, p.writes_to.separator)

const connectionName = (name: string | null) => name ?? 'Unknown connection'

// A table's identity on one side of the diagram: its connection, namespace and name kept apart.
// Joined for display they can coincide: `sales` + `orders.archive` and `sales.orders` + `archive`
// are both `sales.orders.archive`.
const tableKey = (side: 'source' | 'destination', connectionId: string, place: Place) =>
  JSON.stringify([side, connectionId, place.namespace, place.table])

// One card of the diagram. A connection opens to its tables, a pipeline links to its page, a
// table is only shown.
export type LineageNode =
  | {
      kind: 'connection'
      key: string
      name: string
      connector: string | null
      connectionId: string
      // What it is to the pipelines beside it: read from, or written to.
      side: 'source' | 'destination'
      pipelines: number
      failing: number
      rows: number
    }
  | {
      kind: 'table'
      key: string
      name: string
      connector: string | null
      connection: string
      side: 'source' | 'destination'
      pipelines: number
      rows: number
    }
  | {
      kind: 'pipeline'
      key: string
      name: string
      pipelineId: string
      standing: { text: string; tone: Tone }
      // Paused or disabled: not running on purpose, which its card shows in a dashed outline.
      held: boolean
      // The job that runs it, when it is a job's step.
      job: JobRef | null
      runs: number
      rows: number
    }

export interface LineageLink {
  from: string
  to: string
  failing: boolean
  // A run is moving rows along it now.
  moving: boolean
}

export interface Lineage {
  // Left to right: what is read, (the pipelines,) what is written.
  columns: LineageNode[][]
  links: LineageLink[]
}

type Column = Map<string, LineageNode>

function add<T extends LineageNode>(column: Column, node: T, merge: (found: T) => T): void {
  const found = column.get(node.key) as T | undefined
  column.set(node.key, found ? merge(found) : node)
}

// The first column in name order; each next one by where the cards it is joined to sit, so the
// lines between them cross as little as one pass can make them.
function ordered(columns: Column[], links: LineageLink[]): LineageNode[][] {
  const placed = new Map<string, number>()
  return columns.map((column) => {
    // Each card's mean place among the cards it is joined from, worked out in one pass over the
    // links, so the sort compares numbers it looks up rather than scanning the links each time.
    const sums = new Map<string, { total: number; count: number }>()
    for (const l of links) {
      const from = placed.get(l.from)
      if (from === undefined || !column.has(l.to)) continue
      const sum = sums.get(l.to) ?? { total: 0, count: 0 }
      sums.set(l.to, { total: sum.total + from, count: sum.count + 1 })
    }
    const at = new Map(
      [...column.keys()].map((key) => {
        const sum = sums.get(key)
        return [key, sum ? sum.total / sum.count : 0]
      }),
    )
    const nodes = [...column.values()].sort(
      (a, b) => at.get(a.key)! - at.get(b.key)! || a.name.localeCompare(b.name),
    )
    nodes.forEach((n, index) => placed.set(n.key, index))
    return nodes
  })
}

// Every connection pipelines read from, on the left, joined to every one they write to, on the
// right. A connection that is both is a card on each side, so no line turns back on itself.
export function connectionLineage(pipelines: FlowPipeline[]): Lineage {
  const sources: Column = new Map()
  const destinations: Column = new Map()
  const links = new Map<string, LineageLink>()
  for (const p of pipelines) {
    const failing = isFailing(p)
    const ends = [
      [sources, 'source', p.source_connection_id, p.source_connection_name, p.source_connector],
      [
        destinations,
        'destination',
        p.destination_connection_id,
        p.destination_connection_name,
        p.destination_connector,
      ],
    ] as const
    for (const [column, side, id, name, connector] of ends)
      add(
        column,
        {
          kind: 'connection',
          key: `${side}|${id}`,
          name: connectionName(name),
          connector,
          connectionId: id,
          side,
          pipelines: 1,
          failing: failing ? 1 : 0,
          rows: p.rows,
        },
        (c) => ({
          ...c,
          pipelines: c.pipelines + 1,
          failing: c.failing + (failing ? 1 : 0),
          rows: c.rows + p.rows,
        }),
      )
    const from = `source|${p.source_connection_id}`
    const to = `destination|${p.destination_connection_id}`
    const link = links.get(`${from}>${to}`)
    links.set(`${from}>${to}`, {
      from,
      to,
      failing: failing || (link?.failing ?? false),
      moving: isMoving(p) || (link?.moving ?? false),
    })
  }
  const all = [...links.values()]
  return { columns: ordered([sources, destinations], all), links: all }
}

// The pipelines that read from or write to one connection: the tables they read, the pipelines,
// and the tables they write. A table read by one and written by another is a card on each side.
export function tableLineage(pipelines: FlowPipeline[], connectionId: string): Lineage {
  const sources: Column = new Map()
  const middle: Column = new Map()
  const destinations: Column = new Map()
  const links: LineageLink[] = []
  for (const p of pipelinesOf(pipelines, connectionId)) {
    const ends = [
      [sources, 'source', p.source_connection_id, p.source_connection_name, p.source_connector, p.reads_from],
      [
        destinations,
        'destination',
        p.destination_connection_id,
        p.destination_connection_name,
        p.destination_connector,
        p.writes_to,
      ],
    ] as const
    for (const [column, side, id, connection, connector, place] of ends)
      add(
        column,
        {
          kind: 'table',
          key: tableKey(side, id, place),
          name: placeText(place.namespace, place.table, place.separator),
          connector,
          connection: connectionName(connection),
          side,
          pipelines: 1,
          rows: p.rows,
        },
        (t) => ({ ...t, pipelines: t.pipelines + 1, rows: t.rows + p.rows }),
      )
    const s = standing(p)
    const key = `pipeline|${p.id}`
    middle.set(key, {
      kind: 'pipeline',
      key,
      name: p.name,
      pipelineId: p.id,
      standing: s,
      held: p.status === 'PAUSED' || p.status === 'DISABLED',
      job: p.job ?? null,
      runs: p.succeeded_runs,
      rows: p.rows,
    })
    const failing = s.tone === 'fail'
    const moving = isMoving(p)
    links.push({ from: tableKey('source', p.source_connection_id, p.reads_from), to: key, failing, moving })
    links.push({
      from: key,
      to: tableKey('destination', p.destination_connection_id, p.writes_to),
      failing,
      moving,
    })
  }
  return { columns: ordered([sources, middle, destinations], links), links }
}

// Every card joined to this one, upstream and down: what lights up with it on hover or focus.
export function pathOf(lineage: Lineage, key: string): Set<string> {
  // Each card's neighbors either way, found in one pass over the links, so the walk visits each
  // card and link once rather than scanning every link from every card.
  const next = new Map<string, string[]>()
  const previous = new Map<string, string[]>()
  const add = (map: Map<string, string[]>, card: string, neighbor: string) => {
    const list = map.get(card)
    if (list) list.push(neighbor)
    else map.set(card, [neighbor])
  }
  for (const l of lineage.links) {
    add(next, l.from, l.to)
    add(previous, l.to, l.from)
  }
  const seen = new Set([key])
  for (const neighbors of [next, previous]) {
    const queue = [key]
    for (let i = 0; i < queue.length; i++)
      for (const card of neighbors.get(queue[i]) ?? [])
        if (!seen.has(card)) {
          seen.add(card)
          queue.push(card)
        }
  }
  return seen
}

// A connection's pipelines, for the table under the diagram: every pipeline when none is chosen.
export function pipelinesOf(pipelines: FlowPipeline[], connectionId: string | null): FlowPipeline[] {
  const mine = connectionId
    ? pipelines.filter(
        (p) => p.source_connection_id === connectionId || p.destination_connection_id === connectionId,
      )
    : pipelines
  return [...mine].sort((a, b) => b.rows - a.rows || a.name.localeCompare(b.name))
}
