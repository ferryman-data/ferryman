import { afterEach, describe, expect, it } from 'vitest'
import { DRAFT_KEY } from './draft'
import { clearManyDraft, loadManyDraft, MANY_DRAFT_KEY, saveManyDraft, type ManyDraft } from './manyDraft'

const draft: ManyDraft = {
  sourceConnId: 's1',
  namespace: 'sales',
  tables: ['orders', 'order_items'],
  destConnId: 'd1',
  destNamespace: 'warehouse',
  targetOptions: { names: 'as_source' },
  readStrategy: 'INCREMENTAL',
  cursorColumn: 'updated_at',
  writeMode: 'MERGE',
  deleteStrategy: 'IGNORE',
  typeChange: 'REBUILD',
  lineage: ['run_id'],
  scheduleType: 'FIXED_INTERVAL',
  intervalSeconds: 900,
  slaSeconds: 3600,
  minIntervalSeconds: 60,
  times: ['02:00', '14:30'],
  timeZone: 'America/Chicago',
  days: ['mon', 'fri'],
  runTimeoutSeconds: 7200,
  maxRowsPerRun: null,
  maxRetries: 5,
  retryDelaySeconds: 300,
}

afterEach(() => {
  sessionStorage.clear()
})

describe('many-tables wizard draft', () => {
  it('round-trips through sessionStorage', () => {
    saveManyDraft(draft, 'u1')
    expect(loadManyDraft('u1')).toEqual(draft)
  })

  it('is kept apart from the draft of the wizard of one table', () => {
    saveManyDraft(draft, 'u1')
    expect(MANY_DRAFT_KEY).not.toBe(DRAFT_KEY)
    expect(sessionStorage.getItem(DRAFT_KEY)).toBeNull()
  })

  it('is given back only to its maker', () => {
    saveManyDraft(draft, 'u1')
    expect(loadManyDraft('u2')).toEqual({})
  })

  it('drops a field of the wrong type and keeps the rest', () => {
    sessionStorage.setItem(MANY_DRAFT_KEY, JSON.stringify({ ...draft, owner: 'u1', intervalSeconds: 'soon' }))
    const loaded = loadManyDraft('u1')
    expect(loaded.intervalSeconds).toBeUndefined()
    expect(loaded.sourceConnId).toBe('s1')
  })

  it('drops a table list that holds anything but names', () => {
    sessionStorage.setItem(MANY_DRAFT_KEY, JSON.stringify({ ...draft, owner: 'u1', tables: ['orders', 7] }))
    expect(loadManyDraft('u1').tables).toBeUndefined()
  })

  it('is empty when what is stored cannot be read', () => {
    sessionStorage.setItem(MANY_DRAFT_KEY, '{not json')
    expect(loadManyDraft('u1')).toEqual({})
  })

  it('is cleared', () => {
    saveManyDraft(draft, 'u1')
    clearManyDraft('u1')
    expect(loadManyDraft('u1')).toEqual({})
  })

  it("leaves another owner's draft: a create answered after a switch of organization", () => {
    saveManyDraft(draft, 'u1:t2')
    clearManyDraft('u1:t1')
    expect(loadManyDraft('u1:t2')).toEqual(draft)
  })
})
