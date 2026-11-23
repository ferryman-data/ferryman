import { describe, expect, it } from 'vitest'
import type { TargetSchema } from '../api/client'
import {
  connectionChoice,
  createBody,
  defaultTargetTable,
  pipelineSpec,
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

describe('defaultTargetTable, as the name is sent', () => {
  it('is the name without a space at its end, and is judged as that', () => {
    expect(defaultTargetTable(ctx(), 'orders ')).toBe('orders')
    expect(defaultTargetTable(ctx({ written: [written('orders')] }), 'orders ')).toBe('src_orders')
    expect(defaultTargetTable(ctx(), 'orders ', (t) => t === 'orders')).toBe('src_orders')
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

describe('targetTableProblem, a name as it is sent', () => {
  it('measures a name without the spaces around it', () => {
    const limit = { max: 6, unit: 'bytes' as const, size: (t: string) => t.length }
    expect(targetTableProblem(ctx({ limit }), 'customers', ' orders ')).toBeNull()
  })

  it('names the pipeline that writes the table a padded name is sent as', () => {
    expect(targetTableProblem(ctx({ written: [written('orders', 'nightly')] }), 'customers', 'orders ')).toBe(
      'nightly already writes dst.orders.',
    )
  })

  it('refuses the table the pipeline reads, typed with a space after it', () => {
    const same = ctx({ sameDatabase: true, namespace: 'src' })
    expect(targetTableProblem(same, 'orders', 'orders ')).toBe(
      'src.orders is the table this pipeline reads. Name another destination table or schema.',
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

describe('pipelineSpec and createBody', () => {
  const parts = {
    sourceConnId: 's1',
    destConnId: 'd1',
    stream: 'orders',
    readStrategy: 'INCREMENTAL',
    writeMode: 'MERGE',
    deleteStrategy: 'IGNORE',
    primaryKey: ['id'],
    readConfig: { cursor_column: 'updated_at' },
    targetConfig: { table: 'orders' },
    lineage: ['run_id'],
    rowCap: null as number | null,
  }
  const spec = {
    source_connection_id: 's1',
    destination_connection_id: 'd1',
    read_strategy: 'INCREMENTAL',
    write_mode: 'MERGE',
    delete_strategy: 'IGNORE',
    primary_key_columns: ['id'],
    stream: 'orders',
    read_config: { cursor_column: 'updated_at' },
    target_config: { table: 'orders' },
    lineage_columns: ['run_id'],
  }
  const rest = {
    name: ' orders → dwh ',
    typeChange: 'STOP',
    scheduleType: 'FIXED_INTERVAL',
    scheduleConfig: { interval_seconds: 900 },
    runTimeoutSeconds: null as number | null,
    maxRetries: 3,
    retryDelaySeconds: 60,
    dataLoss: [],
  }

  it('is what pre-flight is asked about, with a row cap only when there is one', () => {
    expect(pipelineSpec(parts)).toEqual(spec)
    expect(pipelineSpec({ ...parts, rowCap: 5000 })).toEqual({ ...spec, max_rows_per_run: 5000 })
  })

  it('adds to it what only a create carries', () => {
    expect(createBody(pipelineSpec(parts), rest)).toEqual({
      ...spec,
      name: 'orders → dwh',
      type_change: 'STOP',
      schedule_type: 'FIXED_INTERVAL',
      schedule_config: { interval_seconds: 900 },
      max_retries: 3,
      retry_delay_seconds: 60,
    })
  })

  it('carries a time limit and the data loss accepted only when there is any', () => {
    const loss = { column: 'at', kind: 'FRACTION_CUT' as const, from: 'a', to: 'b', key: false }
    const body = createBody(pipelineSpec(parts), { ...rest, runTimeoutSeconds: 7200, dataLoss: [loss] })
    expect(body.run_timeout_seconds).toBe(7200)
    expect(body.acknowledged_data_loss).toEqual([loss])
  })
})

describe('whether a connection can be chosen for a new pipeline', () => {
  const conn = (over: object) => ({ usable: true, status: 'ACTIVE', ...over }) as never

  it('can, when it is usable and active', () => {
    expect(connectionChoice(conn({}))).toEqual({})
  })

  it('cannot when the user may not use it', () => {
    expect(connectionChoice(conn({ usable: false }))).toEqual({
      disabled: true,
      note: 'No access: restricted to other roles',
    })
  })

  it('cannot when it is disabled: no pipeline is created on one', () => {
    expect(connectionChoice(conn({ status: 'DISABLED' }))).toEqual({
      disabled: true,
      note: 'Disabled: no pipeline can be created on it',
    })
  })

  it('can when it is paused, saying its pipelines wait', () => {
    expect(connectionChoice(conn({ status: 'PAUSED' }))).toEqual({
      note: 'Paused: its pipelines wait until it is resumed',
    })
  })

  it('says the lack of access first', () => {
    expect(connectionChoice(conn({ usable: false, status: 'DISABLED' })).note).toBe(
      'No access: restricted to other roles',
    )
  })
})
