import type { AuditEvent } from '../api/client'

const LABELS: Record<string, string> = {
  'auth.login': 'Signed in',
  'connection.create': 'Created connection',
  'connection.update': 'Edited connection',
  'connection.delete': 'Deleted connection',
  'connection.create_namespace': 'Created schema',
  'pipeline.create': 'Created pipeline',
  'pipeline.update': 'Edited pipeline',
  'pipeline.pause': 'Paused pipeline',
  'pipeline.resume': 'Resumed pipeline',
  'pipeline.disable': 'Disabled pipeline',
  'pipeline.enable': 'Enabled pipeline',
  'pipeline.delete': 'Deleted pipeline',
  'run.trigger': 'Started run',
  'run.cancel': 'Cancelled run',
  'user.create': 'Created user',
  'user.update': 'Edited user',
  'user.delete': 'Deleted user',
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
  { value: 'user.', label: 'Users' },
]

export function detailText(event: AuditEvent): string {
  const detail = event.detail
  if (!detail) return ''
  if (Array.isArray(detail.fields)) return `Changed ${detail.fields.join(', ')}`
  return Object.entries(detail)
    .map(([k, v]) => `${k}: ${String(v)}`)
    .join(', ')
}
