import { afterEach, describe, expect, it, vi } from 'vitest'
import { clearDraft, DRAFT_KEY, draftOwner, loadDraft, saveDraft, type WizardDraft } from './draft'

const draft: WizardDraft = {
  sourceConnId: 's1',
  namespace: 'sales',
  stream: 'orders',
  destConnId: 'd1',
  destNamespace: 'warehouse',
  destTable: 'orders_copy',
  targetOptions: { names: 'as_source' },
  readOptions: { file_format: 'csv', csv_header: false },
  readOptionsRead: { file_format: 'csv', csv_delimiter: ';' },
  readStrategy: 'INCREMENTAL',
  cursorColumn: 'updated_at',
  writeMode: 'MERGE',
  deleteStrategy: 'IGNORE',
  typeChange: 'REBUILD',
  lineage: ['run_id'],
  primaryKey: ['id'],
  keyOwn: false,
  leftOut: ['secret'],
  scheduleType: 'FIXED_INTERVAL',
  intervalSeconds: 900,
  slaSeconds: 3600,
  minIntervalSeconds: 60,
  times: ['02:00', '14:30'],
  timeZone: 'America/Chicago',
  days: ['mon', 'fri'],
  runTimeoutSeconds: 7200,
  maxRowsPerRun: 1000000,
  maxRetries: 5,
  retryDelaySeconds: 300,
  name: 'orders',
  nameTouched: true,
}

afterEach(() => {
  sessionStorage.clear()
  vi.restoreAllMocks()
})

describe('wizard draft', () => {
  it('round-trips through sessionStorage', () => {
    saveDraft(draft, 'u1')
    expect(loadDraft('u1')).toEqual(draft)
  })

  it('keeps the chosen namespace, and drops one of the wrong type', () => {
    sessionStorage.setItem(DRAFT_KEY, JSON.stringify({ owner: 'u1', namespace: 'sales' }))
    expect(loadDraft('u1')).toEqual({ namespace: 'sales' })
    sessionStorage.setItem(DRAFT_KEY, JSON.stringify({ owner: 'u1', namespace: ['sales'] }))
    expect(loadDraft('u1')).toEqual({})
  })

  it('keeps an unset time limit as null, and drops one of the wrong type', () => {
    sessionStorage.setItem(DRAFT_KEY, JSON.stringify({ owner: 'u1', runTimeoutSeconds: null }))
    expect(loadDraft('u1')).toEqual({ runTimeoutSeconds: null })
    sessionStorage.setItem(DRAFT_KEY, JSON.stringify({ owner: 'u1', runTimeoutSeconds: '3600' }))
    expect(loadDraft('u1')).toEqual({})
  })

  it('keeps an unset row cap as null, and drops one of the wrong type', () => {
    sessionStorage.setItem(DRAFT_KEY, JSON.stringify({ owner: 'u1', maxRowsPerRun: null }))
    expect(loadDraft('u1')).toEqual({ maxRowsPerRun: null })
    sessionStorage.setItem(DRAFT_KEY, JSON.stringify({ owner: 'u1', maxRowsPerRun: '1000' }))
    expect(loadDraft('u1')).toEqual({})
  })

  it('keeps a table name that was emptied apart from one never typed', () => {
    sessionStorage.setItem(DRAFT_KEY, JSON.stringify({ owner: 'u1', destTable: '' }))
    expect(loadDraft('u1')).toEqual({ destTable: '' })
    sessionStorage.setItem(DRAFT_KEY, JSON.stringify({ owner: 'u1', destTable: null }))
    expect(loadDraft('u1')).toEqual({ destTable: null })
  })

  it('is only given back to the user who made it', () => {
    // The tab's storage outlives a session: the next person to sign in there got the last
    // one's pipeline name, schedule and table (#280).
    saveDraft(draft, 'u1')
    expect(loadDraft('u2')).toEqual({})
    expect(loadDraft('u1')).toEqual(draft)
    sessionStorage.setItem(DRAFT_KEY, JSON.stringify({ namespace: 'sales' }))
    expect(loadDraft('u1')).toEqual({})
  })

  it('is empty when nothing was saved', () => {
    expect(loadDraft('u1')).toEqual({})
  })

  it('drops fields of the wrong type instead of trusting them', () => {
    sessionStorage.setItem(
      DRAFT_KEY,
      JSON.stringify({ owner: 'u1', stream: 7, primaryKey: 'id', name: 'ok' }),
    )
    expect(loadDraft('u1')).toEqual({ name: 'ok' })
  })

  it('ignores a corrupt entry', () => {
    sessionStorage.setItem(DRAFT_KEY, '{not json')
    expect(loadDraft('u1')).toEqual({})
  })

  it('survives storage that throws', () => {
    vi.spyOn(Storage.prototype, 'getItem').mockImplementation(() => {
      throw new Error('blocked')
    })
    vi.spyOn(Storage.prototype, 'setItem').mockImplementation(() => {
      throw new Error('blocked')
    })
    expect(() => saveDraft(draft, 'u1')).not.toThrow()
    expect(loadDraft('u1')).toEqual({})
  })

  it('clears', () => {
    saveDraft(draft, 'u1')
    clearDraft('u1')
    expect(loadDraft('u1')).toEqual({})
  })

  it("leaves another owner's draft: a create answered after a switch of organization", () => {
    saveDraft(draft, 'u1:t2')
    clearDraft('u1:t1')
    expect(loadDraft('u1:t2')).toEqual(draft)
  })

  it('clears what cannot be read', () => {
    sessionStorage.setItem(DRAFT_KEY, '{not json')
    clearDraft('u1')
    expect(sessionStorage.getItem(DRAFT_KEY)).toBeNull()
  })
})

describe('draftOwner', () => {
  it('is one person in one organization, so a switch hands over no draft', () => {
    expect(draftOwner({ id: 'u1', tenant_id: 't1' })).toBe('u1:t1')
    expect(draftOwner({ id: 'u1', tenant_id: 't2' })).not.toBe(draftOwner({ id: 'u1', tenant_id: 't1' }))
    expect(draftOwner(null)).toBe('')
  })

  it('keeps a number among the read settings, and the choices beside it', () => {
    const readOptions = { json_columns: 'payload', page_size: 250 }
    saveDraft({ ...draft, readOptions }, 'u1')
    expect(loadDraft('u1')?.readOptions).toEqual(readOptions)
  })

  it('leaves out a number box the browser could not read, and keeps the choices beside it', () => {
    saveDraft({ ...draft, readOptions: { json_columns: 'payload', page_size: Number.NaN } }, 'u1')
    expect(loadDraft('u1')?.readOptions).toEqual({ json_columns: 'payload' })
  })
})
