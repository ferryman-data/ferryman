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
    expect(detailText(event({ detail: { fields: ['name', 'config'] } }))).toBe('Changed name, settings')
    // In words, said once: schedule_config and schedule_type are both the schedule to a reader.
    expect(detailText(event({ detail: { fields: ['schedule_config', 'max_retries', 'new_thing'] } }))).toBe(
      'Changed schedule, retries, new thing',
    )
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

  // #580: who set a key the source can't prove unique is on record.
  it('says which key was accepted unverified, on a create and on an edit', () => {
    const unverified_key = { kind: 'REPLACES_SOURCE_KEY', columns: ['region', 'sku'] }
    expect(detailText(event({ detail: { unverified_key } }))).toBe(
      "Unverified key accepted (region, sku), in place of the table's declared key",
    )
    expect(
      detailText(event({ detail: { unverified_key: { kind: 'NO_SOURCE_KEY', columns: ['id'] } } })),
    ).toBe('Unverified key accepted (id)')
    expect(
      detailText(
        event({ detail: { fields: ['primary_key_columns', 'accept_unverified_key'], unverified_key } }),
      ),
    ).toBe(
      "Changed primary key, unverified key acceptance; Unverified key accepted (region, sku), in place of the table's declared key",
    )
    expect(
      detailText(
        event({
          detail: { data_loss: [{ column: 'n', kind: 'NUMERIC_ROUNDED', key: false }], unverified_key },
        }),
      ),
    ).toBe(
      "Data loss accepted: n (rounded); Unverified key accepted (region, sku), in place of the table's declared key",
    )
  })

  it("says what it knows in words, never the API's key", () => {
    expect(detailText(event({ detail: { role: 'ADMIN' } }))).toBe('role Admin')
    expect(detailText(event({ detail: { members: ['a@b.com', 'c@d.com'] } }))).toBe('2 members')
    // A team's edit says who gained and who lost what is restricted to it.
    expect(
      detailText(event({ detail: { fields: ['member_ids'], added: ['a@b.com'], removed: ['c@d.com'] } })),
    ).toBe('Changed its members; added a@b.com; removed c@d.com')
    expect(detailText(event({ detail: { fields: ['name'], added: [], removed: [] } }))).toBe('Changed name')
    expect(detailText(event({ detail: { drop_destination_table: true } }))).toBe('destination table dropped')
    expect(detailText(event({ detail: { method: 'password' } }))).toBe('with a password')
    expect(detailText(event({ detail: { provider: 'azure' } }))).toBe('Microsoft Azure')
    expect(detailText(event({ detail: { permissions: ['pipelines:view', 'runs:view'] } }))).toBe(
      '2 permissions',
    )
    expect(detailText(event({ detail: { from: 'start', because: 'connection.update' } }))).toBe(
      'from the beginning, its connection moved',
    )
  })

  it('still shows a key it has no words for, as its name and value', () => {
    expect(detailText(event({ detail: { new_setting: 'on' } }))).toBe('new setting: on')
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
      'job',
      'user.',
      'role.',
      'team.',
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

  it("says a job's parameters as saved, and only the names of those a run was given", () => {
    const parameters = [
      { name: 'day', type: 'DATE', default: '2026-01-31' },
      { name: 'limit', type: 'INTEGER', default: null },
    ]
    expect(detailText(event({ detail: { fields: ['parameters'], parameters } }))).toBe(
      'Changed parameters; Parameters: day (date, default 2026-01-31); limit (integer, default NULL)',
    )
    expect(detailText(event({ detail: { fields: ['parameters'], parameters: [] } }))).toBe(
      'Changed parameters; Parameters: none',
    )
    expect(detailText(event({ detail: { from_step: 2, parameters: ['day', 'limit'] } }))).toBe(
      'from step 2, values given for day, limit',
    )
  })

  it('shortens ids in the details', () => {
    expect(detailText(event({ detail: { pipeline_id: id } }))).toBe('pipeline b7cdff3c')
  })
})

describe('a connection’s state', () => {
  it.each([
    ['connection.pause', 'Paused connection'],
    ['connection.resume', 'Resumed connection'],
    ['connection.disable', 'Disabled connection'],
    ['connection.enable', 'Enabled connection'],
  ])('says %s in words', (action, words) => {
    expect(actionLabel(action)).toBe(words)
  })
})
