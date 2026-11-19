import { describe, expect, it } from 'vitest'
import { AUDIT_AREAS, actionLabel, actorText, detailText, shortId, targetText } from './audit'
import type { AuditEvent } from '../api/client'

const event = (over: Partial<AuditEvent>): AuditEvent => ({
  id: 'e1',
  actor_kind: 'user',
  actor_name: 'a@b.com',
  action: 'pipeline.delete',
  target_type: 'pipeline',
  target_id: 'p1',
  target_name: 'orders',
  detail: null,
  created_at: '2026-10-18T10:00:00Z',
  ...over,
})

describe('actionLabel', () => {
  it('says what happened in words', () => {
    expect(actionLabel('pipeline.delete')).toBe('Deleted pipeline')
    expect(actionLabel('auth.login')).toBe('Signed in')
    expect(actionLabel('run.trigger')).toBe('Started run')
    expect(actionLabel('connection.create_namespace')).toBe('Created schema')
  })

  it('shows an action it has no wording for as it is, so nothing is hidden', () => {
    expect(actionLabel('widget.explode')).toBe('widget.explode')
  })
})

describe('detailText', () => {
  it('names the fields an update changed', () => {
    expect(detailText(event({ detail: { fields: ['name', 'config'] } }))).toBe('Changed name, config')
    expect(
      detailText(
        event({
          detail: {
            data_loss: [
              { column: 'at', kind: 'FRACTION_CUT', key: true },
              { column: 'n', kind: 'NUMERIC_ROUNDED', key: false },
            ],
          },
        }),
      ),
    ).toBe('Data loss accepted: at (seconds cut, in the key), n (rounded)')
    expect(actionLabel('pipeline.acknowledge_data_loss')).toBe('Accepted data loss')
  })

  it('shows other detail as key and value', () => {
    expect(detailText(event({ detail: { role: 'ADMIN' } }))).toBe('role: ADMIN')
    expect(detailText(event({ detail: { drop_destination_table: true } }))).toBe(
      'drop_destination_table: true',
    )
  })

  it('is empty when there is none', () => {
    expect(detailText(event({ detail: null }))).toBe('')
    expect(detailText(event({ detail: {} }))).toBe('')
  })
})

describe('AUDIT_AREAS', () => {
  it('start with everything and filter by the action prefix the API matches', () => {
    expect(AUDIT_AREAS[0]).toEqual({ value: '', label: 'All activity' })
    expect(AUDIT_AREAS.map((a) => a.value)).toEqual([
      '',
      'auth.',
      'connection.',
      'pipeline.',
      'run.',
      'user.',
      'role.',
      'alert_channel.',
      'api_key.',
      'cloud_credential.',
    ])
  })
})

describe('labels for every recorded action', () => {
  it('words role changes and API keys too', () => {
    expect(actionLabel('user.set_role')).toBe('Changed role')
    expect(actionLabel('role.create')).toBe('Created role')
    expect(actionLabel('role.update')).toBe('Edited role')
    expect(actionLabel('role.delete')).toBe('Deleted role')
    expect(actionLabel('api_key.create')).toBe('Created API key')
    expect(actionLabel('api_key.revoke')).toBe('Revoked API key')
    expect(actionLabel('pipeline.restart')).toBe('Set pipeline restart')
    expect(actionLabel('pipeline.restart_cancel')).toBe('Canceled pipeline restart')
  })
})

describe('actorText', () => {
  it('names a user by email and a key as a key', () => {
    expect(actorText(event({}))).toBe('a@b.com')
    expect(actorText(event({ actor_kind: 'api_key', actor_name: 'ci' }))).toBe('API key ci')
  })
})

describe('ids', () => {
  const id = 'b7cdff3c-adde-4d8a-92ab-0123456789ab'

  it('shortens a uuid to its first block and leaves anything else alone', () => {
    expect(shortId(id)).toBe('b7cdff3c')
    expect(shortId('ADMIN')).toBe('ADMIN')
  })

  it('names a target by its name, else by its kind and short id', () => {
    expect(targetText(event({ target_name: 'orders' }))).toBe('orders')
    expect(targetText(event({ target_type: 'run', target_id: id, target_name: null }))).toBe('run b7cdff3c')
    expect(targetText(event({ target_id: null, target_name: null }))).toBe('—')
  })

  it('shortens ids in the details', () => {
    expect(detailText(event({ detail: { pipeline_id: id } }))).toBe('pipeline_id: b7cdff3c')
  })
})
