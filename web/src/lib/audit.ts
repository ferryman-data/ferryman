import { STORE_TYPE_NAMES } from './secretStores'
import type { AuditEvent } from '../api/client'

const LABELS: Record<string, string> = {
  'auth.login': 'Signed in',
  'connection.create': 'Created connection',
  'connection.update': 'Edited connection',
  'connection.delete': 'Deleted connection',
  'connection.pause': 'Paused connection',
  'connection.resume': 'Resumed connection',
  'connection.disable': 'Disabled connection',
  'connection.enable': 'Enabled connection',
  'connection.create_namespace': 'Created schema',
  'pipeline.create': 'Created pipeline',
  'pipeline.update': 'Edited pipeline',
  'pipeline.pause': 'Paused pipeline',
  'pipeline.resume': 'Resumed pipeline',
  'pipeline.disable': 'Disabled pipeline',
  'pipeline.enable': 'Enabled pipeline',
  'pipeline.delete': 'Deleted pipeline',
  'pipeline.restart': 'Set pipeline restart',
  'pipeline.restart_cancel': 'Canceled pipeline restart',
  'pipeline.acknowledge_data_loss': 'Accepted data loss',
  'job.create': 'Created job',
  'job.update': 'Edited job',
  'job.pause': 'Paused job',
  'job.resume': 'Resumed job',
  'job.delete': 'Deleted job',
  'job_run.trigger': 'Started job run',
  'job_run.retry': 'Retried job run',
  'job_run.cancel': 'Canceled job run',
  'run.trigger': 'Started run',
  'run.cancel': 'Canceled run',
  'user.create': 'Created user',
  'user.update': 'Edited user',
  'user.set_role': 'Changed role',
  'user.delete': 'Deleted user',
  'role.create': 'Created role',
  'role.update': 'Edited role',
  'role.delete': 'Deleted role',
  'team.create': 'Created team',
  'team.update': 'Edited team',
  'team.delete': 'Deleted team',
  'alert_channel.create': 'Added alert channel',
  'alert_channel.update': 'Edited alert channel',
  'alert_channel.delete': 'Deleted alert channel',
  'api_key.create': 'Created API key',
  'api_key.rotate': 'Rotated API key',
  'api_key.update': 'Changed API key addresses',
  'api_key.revoke': 'Revoked API key',
  'organization.update': 'Renamed organization',
  'organization.create': 'Created organization',
  'cloud_credential.create': 'Added cloud credential',
  'cloud_credential.update': 'Edited cloud credential',
  'cloud_credential.delete': 'Deleted cloud credential',
  'secret_store.create': 'Added secret store',
  'secret_store.update': 'Edited secret store',
  'secret_store.delete': 'Deleted secret store',
}

// An action nobody wrote wording for shows as it is: an unreadable event beats a hidden one.
export const actionLabel = (action: string) => LABELS[action] ?? action

// The value is the prefix the API matches on.
export const AUDIT_AREAS = [
  { value: '', label: 'All activity' },
  { value: 'auth.', label: 'Sign-ins' },
  { value: 'connection.', label: 'Connections' },
  { value: 'pipeline.', label: 'Pipelines' },
  { value: 'run.', label: 'Runs' },
  // Both `job.` and `job_run.`.
  { value: 'job', label: 'Jobs' },
  { value: 'user.', label: 'Users' },
  { value: 'role.', label: 'Roles' },
  { value: 'team.', label: 'Teams' },
  { value: 'alert_channel.', label: 'Alerts' },
  { value: 'api_key.', label: 'API keys' },
  { value: 'cloud_credential.', label: 'Cloud credentials' },
  { value: 'secret_store.', label: 'Secret stores' },
]

// A key acts in its own name, which is not an email; say what it is.
export const actorText = (event: AuditEvent) =>
  event.actor_kind === 'api_key' ? `API key ${event.actor_name}` : event.actor_name

const UUID = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i

// An id reads as its first block; whole, a column of them was mostly truncated hex.
export const shortId = (value: string) => (UUID.test(value) ? value.slice(0, 8) : value)

// What an event was about, by the name it kept: a run's is its pipeline's and a job run's its
// job's. One recorded with no name, whose pipeline is gone, is the kind of thing and its short id.
export function targetText(event: AuditEvent): string {
  if (event.target_name) return event.target_name
  if (event.target_id) return `${event.target_type.replaceAll('_', ' ')} ${shortId(event.target_id)}`
  return '—'
}

const idIn = (event: AuditEvent, key: string) => {
  const value = event.detail?.[key]
  return typeof value === 'string' ? value : null
}

// The page of what an event was about, when it has one and is still there (the server's
// `target_exists`), and the permission that page needs. A deleted pipeline keeps its name as text.
// A run has no page: its event opens its pipeline's. A job run's opens that run.
export function targetPage(event: AuditEvent): { to: string; needs: string } | null {
  if (!event.target_id || event.target_exists !== true) return null
  if (event.target_type === 'pipeline')
    return { to: `/pipelines/${event.target_id}`, needs: 'pipelines:view' }
  if (event.target_type === 'run') {
    const pipeline = idIn(event, 'pipeline_id')
    return pipeline ? { to: `/pipelines/${pipeline}`, needs: 'pipelines:view' } : null
  }
  if (event.target_type === 'job_run') {
    const job = idIn(event, 'job_id')
    return job ? { to: `/jobs/${job}/runs/${event.target_id}`, needs: 'jobs:view' } : null
  }
  // A connection restricted to other teams has no edit page for this viewer, whatever their
  // permissions: the server says so per connection (`target_usable`).
  if (event.target_type === 'connection')
    return event.target_usable === false
      ? null
      : { to: `/connections/${event.target_id}/edit`, needs: 'connections:update' }
  if (event.target_type === 'job') return { to: `/jobs/${event.target_id}`, needs: 'jobs:view' }
  if (event.target_type === 'role') return { to: `/admin/roles/${event.target_id}`, needs: 'roles:view' }
  if (event.target_type === 'team') return { to: `/admin/teams/${event.target_id}`, needs: 'teams:view' }
  return null
}

// The instant just after an event's time, as the API wrote it (to the microsecond, which a
// Date can't hold): the exclusive end that still includes that event. The download fixes its
// range there, so an event recorded while it runs can't shift the pages still to be read.
export function justAfter(iso: string): string {
  const parts = /^(.*T\d\d:\d\d:\d\d)(?:\.(\d{1,6}))?(Z|[+-]\d\d:\d\d)?$/.exec(iso)
  if (!parts) return iso
  const micros = Number((parts[2] ?? '').padEnd(6, '0')) + 1
  // The last microsecond of a second: the next second, which a Date can hold.
  if (micros > 999_999) return new Date(new Date(iso).getTime() + 1).toISOString()
  return `${parts[1]}.${String(micros).padStart(6, '0')}${parts[3] ?? ''}`
}

function lossText(loss: { column?: unknown; kind?: unknown; key?: unknown }): string {
  const what = loss.kind === 'FRACTION_CUT' ? 'seconds cut' : 'rounded'
  return `${String(loss.column)} (${what}${loss.key ? ', in the key' : ''})`
}

// A changed field in words; one the list doesn't know is its name with spaces.
const FIELD_WORDS: Record<string, string> = {
  config: 'settings',
  schedule_config: 'schedule',
  schedule_type: 'schedule type',
  read_config: 'read settings',
  target_config: 'destination table',
  primary_key_columns: 'primary key',
  accept_unverified_key: 'unverified key acceptance',
  acknowledged_data_loss: 'data loss acceptance',
  max_retries: 'retries',
  retry_delay_seconds: 'retry delay',
  run_timeout_seconds: 'time limit',
  max_rows_per_run: 'rows per run',
  access_teams: 'who can use it',
  allowed_names: 'the secrets it gives out',
  sign_in: 'sign-in',
  cloud_credential_id: 'cloud credential',
  member_ids: 'its members',
  steps: 'steps',
  parameters: 'parameters',
}
// A job's steps as saved, in order. A SQL step's text is given whole: what ran with a connection's
// sign-in is what this log is for.
function stepsText(steps: unknown[]): string {
  const said = steps.map((step, i) => {
    const s = step as {
      kind?: unknown
      pipeline?: unknown
      name?: unknown
      connection?: unknown
      statement?: unknown
    }
    return s.kind === 'SQL'
      ? `${i + 1}. SQL ${String(s.name)} on ${String(s.connection)}: ${String(s.statement)}`
      : `${i + 1}. pipeline ${String(s.pipeline)}`
  })
  return `Steps: ${said.join('; ')}`
}

// A job's parameters as saved (name, type and default: configuration), or the names of those a
// run was given a value for, never the values.
function parametersText(parameters: unknown[]): string {
  if (parameters.length === 0) return 'Parameters: none'
  const said = parameters.map((parameter) => {
    if (typeof parameter === 'string') return parameter
    const p = parameter as { name?: unknown; type?: unknown; default?: unknown }
    return `${String(p.name)} (${String(p.type).toLowerCase()}, default ${p.default == null ? 'NULL' : String(p.default)})`
  })
  return typeof parameters[0] === 'string'
    ? `values given for ${said.join(', ')}`
    : `Parameters: ${said.join('; ')}`
}

const ROLE_WORDS: Record<string, string> = { ADMIN: 'Admin', MEMBER: 'Member' }
const STORE_TYPE_WORDS: Record<string, string> = STORE_TYPE_NAMES
const PROVIDER_WORDS: Record<string, string> = { azure: 'Microsoft Azure', aws: 'Amazon Web Services' }
const METHOD_WORDS: Record<string, string> = {
  password: 'a password',
  sso: 'single sign-on',
  // Recorded by a version that held several organizations.
  switch: 'a switch from another organization',
}

// What the audit records beside an action, in words: the API's own keys (`pipeline_id`,
// `method`) are not the page's. A key this doesn't know still shows, as its name and value.
const DETAIL_WORDS: Record<string, (value: unknown) => string> = {
  pipeline_id: (v) => `pipeline ${shortId(String(v))}`,
  job_id: (v) => `job ${shortId(String(v))}`,
  from_step: (v) => `from step ${String(v)}`,
  retry_of: (v) => `retry of job run ${shortId(String(v))}`,
  steps: (v) => (Array.isArray(v) ? stepsText(v) : String(v)),
  parameters: (v) => (Array.isArray(v) ? parametersText(v) : String(v)),
  connection_id: (v) => `connection ${shortId(String(v))}`,
  connection_name: (v) => `connection ${String(v)}`,
  method: (v) => `with ${METHOD_WORDS[String(v)] ?? String(v)}`,
  provider: (v) => PROVIDER_WORDS[String(v)] ?? String(v),
  type: (v) => STORE_TYPE_WORDS[String(v)] ?? String(v),
  role: (v) => `role ${ROLE_WORDS[String(v)] ?? String(v)}`,
  permissions: (v) => {
    const n = Array.isArray(v) ? v.length : String(v).split(',').filter(Boolean).length
    return n === 1 ? '1 permission' : `${n.toLocaleString('en-US')} permissions`
  },
  members: (v) => {
    const n = Array.isArray(v) ? v.length : 0
    return n === 1 ? '1 member' : `${n.toLocaleString('en-US')} members`
  },
  drop_destination_table: (v) => (v ? 'destination table dropped' : 'destination table kept'),
  from: (v) =>
    v === 'start' ? 'from the beginning' : v === 'run' ? 'from a past watermark' : `from ${String(v)}`,
  // The audit's own word for it (`routes/connections.py`), not the pipeline's `restart_from.because`.
  because: (v) => (v === 'connection.update' ? 'its connection moved' : `because: ${String(v)}`),
  unverified_key: keyText,
}

// A key accepted though the source can't prove it unique (#580): which columns, and whether they
// stand in for a key the table declares.
function keyText(value: unknown): string {
  const key = value as { kind?: unknown; columns?: unknown }
  const columns = Array.isArray(key?.columns) ? key.columns.join(', ') : ''
  return `Unverified key accepted (${columns})${
    key?.kind === 'REPLACES_SOURCE_KEY' ? ", in place of the table's declared key" : ''
  }`
}

// An id the event already names: a run's pipeline and a job run's job are its target's name, and
// a connection's name is kept beside its id. The id itself stays in the opened row.
const named = (event: AuditEvent, key: string) =>
  ((key === 'pipeline_id' || key === 'job_id') && Boolean(event.target_name)) ||
  (key === 'connection_id' && Boolean(event.detail?.connection_name))

export function detailText(event: AuditEvent): string {
  const detail = event.detail
  if (!detail) return ''
  const key = detail.unverified_key ? [keyText(detail.unverified_key)] : []
  if (Array.isArray(detail.fields)) {
    const words = detail.fields.map((f) => FIELD_WORDS[String(f)] ?? String(f).replaceAll('_', ' '))
    // A team's edit also says who joined and who left: that is who gained and lost its connections.
    const moved = (['added', 'removed'] as const).flatMap((k) => {
      const who = detail[k]
      return Array.isArray(who) && who.length > 0 ? [`${k} ${who.join(', ')}`] : []
    })
    // A job's edit that changed its steps says what they are now.
    const steps = Array.isArray(detail.steps) ? [stepsText(detail.steps)] : []
    const parameters = Array.isArray(detail.parameters) ? [parametersText(detail.parameters)] : []
    // A pipeline's edit that accepted data loss names the columns, as a create does.
    const losses = Array.isArray(detail.data_loss)
      ? [`data loss accepted: ${detail.data_loss.map(lossText).join(', ')}`]
      : []
    return [
      `Changed ${[...new Set(words)].join(', ')}`,
      ...moved,
      ...steps,
      ...parameters,
      ...key,
      ...losses,
    ].join('; ')
  }
  // The columns whose data loss was accepted (#264): a create's, or an acknowledgement's.
  if (Array.isArray(detail.data_loss))
    return [`Data loss accepted: ${detail.data_loss.map(lossText).join(', ')}`, ...key].join('; ')
  return Object.entries(detail)
    .filter(([k]) => !named(event, k))
    .map(([k, v]) => DETAIL_WORDS[k]?.(v) ?? `${k.replaceAll('_', ' ')}: ${shortId(String(v))}`)
    .join(', ')
}
