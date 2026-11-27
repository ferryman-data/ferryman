import { fits, ownsStored, type DraftKind } from './draft'

// The draft of the wizard of several tables, under the rules of the wizard of one (draft.ts):
// its own entry, since the two flows share no state. It keeps choices, never what was read from
// the source or checked against it.
export type ManyDraft = {
  sourceConnId: string
  namespace: string
  tables: string[]
  destConnId: string
  // What the user chose for where to write; empty means the wizard's default.
  destNamespace: string
  targetOptions: Record<string, string>
  readStrategy: string
  cursorColumn: string
  writeMode: string
  deleteStrategy: string
  typeChange: string
  lineage: string[]
  scheduleType: string
  intervalSeconds: number
  slaSeconds: number
  minIntervalSeconds: number
  // TIME_OF_DAY's times, zone and days, as lib/schedule.ts:TimedSchedule holds them.
  times: string[]
  timeZone: string
  days: string[]
  // null: the deployment's default.
  runTimeoutSeconds: number | null
  // null: no cap.
  maxRowsPerRun: number | null
  maxRetries: number
  retryDelaySeconds: number
}

export const MANY_DRAFT_KEY = 'dr-pipelines-draft'

const KINDS: Record<keyof ManyDraft, DraftKind> = {
  sourceConnId: 'string',
  namespace: 'string',
  tables: 'strings',
  destConnId: 'string',
  destNamespace: 'string',
  targetOptions: 'options',
  readStrategy: 'string',
  cursorColumn: 'string',
  writeMode: 'string',
  deleteStrategy: 'string',
  typeChange: 'string',
  lineage: 'strings',
  scheduleType: 'string',
  intervalSeconds: 'number',
  slaSeconds: 'number',
  minIntervalSeconds: 'number',
  times: 'strings',
  timeZone: 'string',
  days: 'strings',
  runTimeoutSeconds: 'number?',
  maxRowsPerRun: 'number?',
  maxRetries: 'number',
  retryDelaySeconds: 'number',
}

export function loadManyDraft(owner: string): Partial<ManyDraft> {
  let raw: unknown
  try {
    raw = JSON.parse(sessionStorage.getItem(MANY_DRAFT_KEY) ?? '{}')
  } catch {
    return {}
  }
  if (!raw || typeof raw !== 'object') return {}
  if ((raw as Record<string, unknown>).owner !== owner) return {}
  const out: Record<string, unknown> = {}
  for (const [key, kind] of Object.entries(KINDS)) {
    const v = (raw as Record<string, unknown>)[key]
    if (fits(kind, v)) out[key] = v
  }
  return out as Partial<ManyDraft>
}

export function saveManyDraft(draft: ManyDraft, owner: string): void {
  try {
    sessionStorage.setItem(MANY_DRAFT_KEY, JSON.stringify({ ...draft, owner }))
  } catch {
    // Private windows and blocked storage: the wizard still works, it just won't survive a reload.
  }
}

export function clearManyDraft(owner: string): void {
  try {
    if (ownsStored(MANY_DRAFT_KEY, owner)) sessionStorage.removeItem(MANY_DRAFT_KEY)
  } catch {
    // See saveManyDraft.
  }
}
