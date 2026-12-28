export type WizardDraft = {
  sourceConnId: string
  namespace: string
  stream: string
  destConnId: string
  // What the user typed for where to write; empty means the wizard's default. The table is null
  // until it is typed in, so an emptied field is kept empty.
  destNamespace: string
  destTable: string | null
  // The destination's other choices the user changed (Snowflake's names); the rest are its defaults.
  targetOptions: Record<string, string>
  // The read settings the user changed (a folder's file format); the rest come from the server.
  readOptions: Record<string, string | boolean | number>
  // Those, as the server last read the columns with them: what the edits are laid over.
  readOptionsRead: Record<string, string | boolean | number>
  readStrategy: string
  cursorColumn: string
  writeMode: string
  deleteStrategy: string
  typeChange: string
  // The lineage columns chosen (#451).
  lineage: string[]
  primaryKey: string[]
  // The key is columns the user ticked in place of a key the table declares (#580).
  keyOwn: boolean
  // The columns the user unticked: the pipeline copies the rest.
  leftOut: string[]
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
  name: string
  nameTouched: boolean
}

export const DRAFT_KEY = 'dr-pipeline-draft'

// What a stored field must be to be given back: a draft is read from storage anyone can write.
export type DraftKind = 'string' | 'string?' | 'number' | 'number?' | 'boolean' | 'strings' | 'options'

const KINDS: Record<keyof WizardDraft, DraftKind> = {
  sourceConnId: 'string',
  namespace: 'string',
  stream: 'string',
  destConnId: 'string',
  destNamespace: 'string',
  destTable: 'string?',
  targetOptions: 'options',
  readOptions: 'options',
  readOptionsRead: 'options',
  readStrategy: 'string',
  cursorColumn: 'string',
  writeMode: 'string',
  deleteStrategy: 'string',
  typeChange: 'string',
  lineage: 'strings',
  primaryKey: 'strings',
  keyOwn: 'boolean',
  leftOut: 'strings',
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
  name: 'string',
  nameTouched: 'boolean',
}

export function fits(kind: DraftKind, v: unknown): boolean {
  if (kind === 'strings') return Array.isArray(v) && v.every((x) => typeof x === 'string')
  if (kind === 'options')
    return (
      typeof v === 'object' &&
      v !== null &&
      !Array.isArray(v) &&
      Object.values(v).every(
        (x) =>
          typeof x === 'string' || typeof x === 'boolean' || (typeof x === 'number' && Number.isFinite(x)),
      )
    )
  if (kind === 'number?') return v === null || typeof v === 'number'
  if (kind === 'string?') return v === null || typeof v === 'string'
  return typeof v === kind
}

// Who a draft belongs to: one person in one organization, since what it names (connections,
// tables) is that organization's. Someone who switches gets no draft from the other one.
export const draftOwner = (user: { id: string; tenant_id: string } | null): string =>
  user ? `${user.id}:${user.tenant_id}` : ''

// A draft is its maker's: kept with its owner (`draftOwner`) and given back only to them. The tab's
// storage outlives a session, so the next person to sign in there was handed the last one's
// pipeline name, schedule and table. A session that expires and is signed into again by the
// same person keeps its draft.
export function loadDraft(owner: string): Partial<WizardDraft> {
  let raw: unknown
  try {
    raw = JSON.parse(sessionStorage.getItem(DRAFT_KEY) ?? '{}')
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
  return out as Partial<WizardDraft>
}

export function saveDraft(draft: WizardDraft, owner: string): void {
  // A number box holding text the browser can't read is NaN, which JSON writes as null, and a
  // null there would cost the draft every other read setting when it is loaded. It is left out:
  // the text itself is gone with the page, so the box comes back empty.
  const readOptions = Object.fromEntries(
    Object.entries(draft.readOptions).filter(([, v]) => typeof v !== 'number' || Number.isFinite(v)),
  )
  try {
    sessionStorage.setItem(DRAFT_KEY, JSON.stringify({ ...draft, readOptions, owner }))
  } catch {
    // Private windows and blocked storage: the wizard still works, it just won't survive a reload.
  }
}

// Whether the draft stored under `key` is `owner`'s. One that can't be read is nobody's to keep.
export function ownsStored(key: string, owner: string): boolean {
  try {
    const raw: unknown = JSON.parse(sessionStorage.getItem(key) ?? 'null')
    return !raw || typeof raw !== 'object' || (raw as Record<string, unknown>).owner === owner
  } catch {
    return true
  }
}

// Clears only its owner's draft: a create answered after the tab moved to another organization
// must not take the draft begun there.
export function clearDraft(owner: string): void {
  try {
    if (ownsStored(DRAFT_KEY, owner)) sessionStorage.removeItem(DRAFT_KEY)
  } catch {
    // See saveDraft.
  }
}
