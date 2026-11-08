import { afterEach, describe, expect, it, vi } from 'vitest'
import { clearDraft, DRAFT_KEY, loadDraft, saveDraft, type WizardDraft } from './draft'

const draft: WizardDraft = {
  sourceConnId: 's1',
  namespace: 'sales',
  stream: 'orders',
  destConnId: 'd1',
  destNamespace: 'warehouse',
  destTable: 'orders_copy',
  readOptions: { file_format: 'csv', csv_header: false },
  readStrategy: 'INCREMENTAL',
  cursorColumn: 'updated_at',
  writeMode: 'MERGE',
  deleteStrategy: 'IGNORE',
  typeChange: 'REBUILD',
  primaryKey: ['id'],
  leftOut: ['secret'],
  scheduleType: 'FIXED_INTERVAL',
  intervalSeconds: 900,
  slaSeconds: 3600,
  minIntervalSeconds: 60,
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
    saveDraft(draft)
    expect(loadDraft()).toEqual(draft)
  })

  it('keeps the chosen namespace, and drops one of the wrong type', () => {
    sessionStorage.setItem(DRAFT_KEY, JSON.stringify({ namespace: 'sales' }))
    expect(loadDraft()).toEqual({ namespace: 'sales' })
    sessionStorage.setItem(DRAFT_KEY, JSON.stringify({ namespace: ['sales'] }))
    expect(loadDraft()).toEqual({})
  })

  it('keeps an unset time limit as null, and drops one of the wrong type', () => {
    sessionStorage.setItem(DRAFT_KEY, JSON.stringify({ runTimeoutSeconds: null }))
    expect(loadDraft()).toEqual({ runTimeoutSeconds: null })
    sessionStorage.setItem(DRAFT_KEY, JSON.stringify({ runTimeoutSeconds: '3600' }))
    expect(loadDraft()).toEqual({})
  })

  it('keeps an unset row cap as null, and drops one of the wrong type', () => {
    sessionStorage.setItem(DRAFT_KEY, JSON.stringify({ maxRowsPerRun: null }))
    expect(loadDraft()).toEqual({ maxRowsPerRun: null })
    sessionStorage.setItem(DRAFT_KEY, JSON.stringify({ maxRowsPerRun: '1000' }))
    expect(loadDraft()).toEqual({})
  })

  it('is empty when nothing was saved', () => {
    expect(loadDraft()).toEqual({})
  })

  it('drops fields of the wrong type instead of trusting them', () => {
    sessionStorage.setItem(DRAFT_KEY, JSON.stringify({ stream: 7, primaryKey: 'id', name: 'ok' }))
    expect(loadDraft()).toEqual({ name: 'ok' })
  })

  it('ignores a corrupt entry', () => {
    sessionStorage.setItem(DRAFT_KEY, '{not json')
    expect(loadDraft()).toEqual({})
  })

  it('survives storage that throws', () => {
    vi.spyOn(Storage.prototype, 'getItem').mockImplementation(() => {
      throw new Error('blocked')
    })
    vi.spyOn(Storage.prototype, 'setItem').mockImplementation(() => {
      throw new Error('blocked')
    })
    expect(() => saveDraft(draft)).not.toThrow()
    expect(loadDraft()).toEqual({})
  })

  it('clears', () => {
    saveDraft(draft)
    clearDraft()
    expect(loadDraft()).toEqual({})
  })
})
