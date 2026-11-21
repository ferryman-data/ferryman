import { describe, expect, it } from 'vitest'
import type { TargetSchema } from '../api/client'
import {
  defaultTargetTable,
  readConfigOf,
  sameNameIn,
  targetConfigOf,
  targetTableProblem,
  writerOf,
  type TargetContext,
} from './route'

const schema: TargetSchema = {
  properties: {
    namespace: { type: 'string', title: 'Schema' },
    table: { type: 'string', title: 'Table' },
  },
}

const written = (table: string, name = 'other pipeline') => ({
  namespace: 'dst',
  table,
  pipeline: { id: 'p1', name },
})

function ctx(over: Partial<TargetContext> = {}): TargetContext {
  return {
    schema,
    options: {},
    namespace: 'dst',
    sourceNamespace: 'src',
    ignoreCase: false,
    sameDatabase: false,
    written: [],
    limit: null,
    separator: '.',
    noun: 'schema',
    ...over,
  }
}

describe('sameNameIn', () => {
  it('folds case only where the destination does', () => {
    expect(sameNameIn(true)('Orders', 'orders')).toBe(true)
    expect(sameNameIn(false)('Orders', 'orders')).toBe(false)
  })
})

describe('defaultTargetTable', () => {
  it('is the table read when nothing holds that name', () => {
    expect(defaultTargetTable(ctx(), 'orders')).toBe('orders')
  })

  it('takes the source namespace in front when a pipeline writes the plain name', () => {
    expect(defaultTargetTable(ctx({ written: [written('orders')] }), 'orders')).toBe('src_orders')
  })

  it('stays the plain name when the fallback is held too', () => {
    const held = ctx({ written: [written('orders'), written('src_orders')] })
    expect(defaultTargetTable(held, 'orders')).toBe('orders')
  })

  it('stays the plain name when the source has no namespace to put in front', () => {
    expect(defaultTargetTable(ctx({ written: [written('orders')], sourceNamespace: '' }), 'orders')).toBe(
      'orders',
    )
  })

  it('is named as the destination writes names', () => {
    const snow: TargetSchema = {
      properties: {
        ...schema.properties,
        names: { type: 'string', enum: ['upper_snake', 'as_source'], 'x-names': true },
      },
    }
    expect(defaultTargetTable(ctx({ schema: snow, options: { names: 'upper_snake' } }), 'orderItems')).toBe(
      'ORDER_ITEMS',
    )
  })

  it('takes two names for one where the destination folds case', () => {
    const one = ctx({ written: [written('Orders')], ignoreCase: true })
    expect(defaultTargetTable(one, 'orders')).toBe('src_orders')
    const two = ctx({ written: [written('Orders')], ignoreCase: false })
    expect(defaultTargetTable(two, 'orders')).toBe('orders')
  })

  it('moves off the table it reads when both ends are one database', () => {
    const same = ctx({ sameDatabase: true, namespace: 'src' })
    expect(defaultTargetTable(same, 'orders')).toBe('src_orders')
    expect(defaultTargetTable(ctx({ sameDatabase: true }), 'orders')).toBe('orders')
  })

  it('moves off a name something else of the pass holds', () => {
    expect(defaultTargetTable(ctx(), 'orders', (t) => t === 'orders')).toBe('src_orders')
    expect(defaultTargetTable(ctx(), 'orders', () => true)).toBe('orders')
  })
})

describe('writerOf', () => {
  it('names the pipeline already writing the place', () => {
    expect(writerOf(ctx({ written: [written('orders', 'nightly')] }), 'orders')).toBe('nightly')
    expect(writerOf(ctx(), 'orders')).toBeNull()
  })
})

describe('targetTableProblem', () => {
  it('has none for a free name that fits', () => {
    expect(targetTableProblem(ctx(), 'orders', 'orders')).toBeNull()
  })

  it('asks for a name', () => {
    expect(targetTableProblem(ctx(), 'orders', '  ')).toBe('Give the destination table a name.')
  })

  it("says why the destination doesn't take a name", () => {
    const strict: TargetSchema = {
      properties: {
        table: { type: 'string', title: 'Folder', pattern: '^[a-z]+$', 'x-pattern-hint': 'use letters.' },
      },
    }
    expect(targetTableProblem(ctx({ schema: strict }), 'orders', 'a b')).toBe(
      "The folder name 'a b' can't be used: use letters.",
    )
  })

  it('says a name is too long for the destination', () => {
    const limit = { max: 3, unit: 'bytes' as const, size: (t: string) => t.length }
    expect(targetTableProblem(ctx({ limit }), 'orders', 'orders')).toBe(
      'The table name is 6 bytes; the destination allows 3. Name the destination table.',
    )
  })

  it('names the pipeline that already writes it', () => {
    expect(targetTableProblem(ctx({ written: [written('orders', 'nightly')] }), 'orders', 'orders')).toBe(
      'nightly already writes dst.orders.',
    )
  })

  it('refuses the table the pipeline reads', () => {
    const same = ctx({ sameDatabase: true, namespace: 'src' })
    expect(targetTableProblem(same, 'orders', 'orders')).toBe(
      'src.orders is the table this pipeline reads. Name another destination table or schema.',
    )
    expect(targetTableProblem({ ...same, noun: '' }, 'orders', 'orders')).toBe(
      'src.orders is the table this pipeline reads. Name another destination table.',
    )
  })
})

describe('readConfigOf', () => {
  const none = { readStrategy: 'FULL_LOAD', cursor: '', namespace: '', options: null, columns: undefined }

  it('is null when nothing is set', () => {
    expect(readConfigOf(none)).toBeNull()
    expect(readConfigOf({ ...none, cursor: 'updated_at', options: {} })).toBeNull()
  })

  it('carries the cursor only for an incremental read', () => {
    expect(readConfigOf({ ...none, readStrategy: 'INCREMENTAL', cursor: 'updated_at' })).toEqual({
      cursor_column: 'updated_at',
    })
  })

  it('carries a chosen namespace, read options and a column list', () => {
    expect(
      readConfigOf({ ...none, namespace: 'src', options: { file_format: 'csv' }, columns: ['id', 'name'] }),
    ).toEqual({ namespace: 'src', options: { file_format: 'csv' }, columns: ['id', 'name'] })
  })
})

describe('targetConfigOf', () => {
  it('is nothing for a destination that declares no target', () => {
    expect(targetConfigOf(ctx({ schema: undefined }), 'orders', false)).toBeUndefined()
  })

  it('names the namespace unless the connection fixes it', () => {
    const c = ctx({ options: { names: 'as_source' } })
    expect(targetConfigOf(c, ' orders ', false)).toEqual({
      names: 'as_source',
      namespace: 'dst',
      table: 'orders',
    })
    expect(targetConfigOf(c, 'orders', true)).toEqual({ names: 'as_source', table: 'orders' })
  })

  it('names no namespace for a destination without one', () => {
    expect(targetConfigOf(ctx({ noun: '', namespace: '' }), 'orders', false)).toEqual({ table: 'orders' })
  })
})
