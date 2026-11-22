import { describe, expect, it } from 'vitest'
import type { Pipeline, PipelineCreate, StreamSchema, TargetSchema } from '../api/client'
import { cursorChoices, cursorLabel, fitTables, sameAsSent, type Fit, type Schemas, type Setup } from './many'
import type { TargetContext } from './route'

const targetSchema: TargetSchema = {
  properties: {
    namespace: { type: 'string', title: 'Schema' },
    table: { type: 'string', title: 'Table' },
  },
}

function schema(over: Partial<StreamSchema> = {}): StreamSchema {
  return {
    stream: 't',
    columns: { id: 'integer', name: 'text', updated_at: 'timestamp with time zone' },
    not_null: ['id'],
    primary_key: ['id'],
    sampled: false,
    cdc: true,
    ...over,
  }
}

const ok = (over: Partial<StreamSchema> = {}) => ({ ok: true as const, schema: schema(over) })

function target(over: Partial<TargetContext> = {}): TargetContext {
  return {
    schema: targetSchema,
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

function setup(over: Partial<Setup> = {}): Setup {
  return {
    sourceConnId: 's1',
    destConnId: 'd1',
    sourcePlaceOf: (table) => `src.${table}`,
    destName: 'dwh',
    sourceNamespaceSent: '',
    destNamespaceFixed: false,
    target: target(),
    readStrategy: 'FULL_LOAD',
    cursor: '',
    writeMode: 'MERGE',
    deleteStrategy: 'IGNORE',
    lineage: [],
    rowCap: null,
    existingNames: [],
    listed: [],
    refused: () => null,
    ...over,
  }
}

const reasonOf = (fit: Fit) => (fit.state === 'out' ? fit.reason : fit.state)
const fitsOf = (fit: Fit) => {
  if (fit.state !== 'fits') throw new Error(`${fit.table} is ${fit.state}`)
  return fit
}

describe('fitTables', () => {
  it('gives a fitting table its name, its target and what to send', () => {
    const [fit] = fitTables(['orders'], { orders: ok() }, setup())
    expect(fit).toEqual({
      table: 'orders',
      state: 'fits',
      name: 'src.orders → dwh',
      targetTable: 'orders',
      writesTo: 'dst.orders',
      spec: {
        source_connection_id: 's1',
        destination_connection_id: 'd1',
        read_strategy: 'FULL_LOAD',
        write_mode: 'MERGE',
        delete_strategy: 'IGNORE',
        primary_key_columns: ['id'],
        stream: 'orders',
        read_config: null,
        target_config: { namespace: 'dst', table: 'orders' },
        lineage_columns: [],
      },
    })
  })

  it('sends the cursor, a chosen source namespace, the lineage columns and a row cap', () => {
    const [fit] = fitTables(
      ['orders'],
      { orders: ok() },
      setup({
        readStrategy: 'INCREMENTAL',
        cursor: 'updated_at',
        sourceNamespaceSent: 'src',
        destNamespaceFixed: true,
        lineage: ['run_id'],
        rowCap: 5000,
      }),
    )
    expect(fitsOf(fit).spec).toEqual({
      source_connection_id: 's1',
      destination_connection_id: 'd1',
      read_strategy: 'INCREMENTAL',
      write_mode: 'MERGE',
      delete_strategy: 'IGNORE',
      primary_key_columns: ['id'],
      stream: 'orders',
      read_config: { cursor_column: 'updated_at', namespace: 'src' },
      target_config: { table: 'orders' },
      lineage_columns: ['run_id'],
      max_rows_per_run: 5000,
    })
  })

  it('waits for a table whose columns have not been read, and judges the rest', () => {
    const fits = fitTables(['orders', 'regions'], { regions: ok() }, setup())
    expect(fits.map((f) => f.state)).toEqual(['waiting', 'fits'])
  })

  it('leaves out a table whose columns could not be read, to be tried again', () => {
    const schemas: Schemas = { gone: { ok: false, error: 'relation "gone" does not exist' }, orders: ok() }
    const fits = fitTables(['gone', 'orders'], schemas, setup())
    expect(fits[0]).toEqual({
      table: 'gone',
      state: 'out',
      reason: 'Couldn\'t read its columns: relation "gone" does not exist',
      retry: 'schema',
    })
    expect(fits[1].state).toBe('fits')
  })

  it('leaves out a table with no columns', () => {
    const fits = fitTables(['empty', 'orders'], { empty: ok({ columns: {} }), orders: ok() }, setup())
    expect(fits.map(reasonOf)).toEqual(['It has no columns to copy', 'fits'])
  })

  it('leaves out a table with no primary key', () => {
    const fits = fitTables(['log', 'orders'], { log: ok({ primary_key: [] }), orders: ok() }, setup())
    expect(fits.map(reasonOf)).toEqual(['It has no primary key', 'fits'])
  })

  it('leaves out a table without the cursor column', () => {
    const incremental = setup({ readStrategy: 'INCREMENTAL', cursor: 'updated_at' })
    const schemas: Schemas = {
      regions: ok({ columns: { id: 'integer' } }),
      files: ok({ cursor_columns: ['_file_modified_at'] }),
      frozen: ok({ cursor_columns: [] }),
      orders: ok(),
      listed: ok({ cursor_columns: ['updated_at'] }),
    }
    const fits = fitTables(['regions', 'files', 'frozen', 'orders', 'listed'], schemas, incremental)
    const reason = 'It has no column updated_at to read incrementally by'
    expect(fits.map(reasonOf)).toEqual([reason, reason, reason, 'fits', 'fits'])
  })

  it('never asks for a cursor outside an incremental read', () => {
    const [fit] = fitTables(['regions'], { regions: ok({ columns: { id: 'integer' } }) }, setup())
    expect(fit.state).toBe('fits')
  })

  it('leaves out a table with no change feed under CDC', () => {
    const fits = fitTables(
      ['files', 'orders'],
      { files: ok({ cdc: false }), orders: ok() },
      setup({ readStrategy: 'CDC' }),
    )
    expect(fits.map(reasonOf)).toEqual(['It has no change feed to read', 'fits'])
    expect(fitTables(['files'], { files: ok({ cdc: false }) }, setup())[0].state).toBe('fits')
  })

  it('moves a table off a name a pipeline already writes', () => {
    const taken = target({
      written: [{ namespace: 'dst', table: 'orders', pipeline: { id: 'p', name: 'nightly' } }],
    })
    const [fit] = fitTables(['orders'], { orders: ok() }, setup({ target: taken }))
    expect(fitsOf(fit).targetTable).toBe('src_orders')
    expect(fitsOf(fit).writesTo).toBe('dst.src_orders')
  })

  it('leaves out a table with no free name, saying who writes it', () => {
    const taken = target({
      written: [
        { namespace: 'dst', table: 'orders', pipeline: { id: 'p', name: 'nightly' } },
        { namespace: 'dst', table: 'src_orders', pipeline: { id: 'q', name: 'hourly' } },
      ],
    })
    const fits = fitTables(['orders', 'regions'], { orders: ok(), regions: ok() }, setup({ target: taken }))
    expect(fits.map(reasonOf)).toEqual(['nightly already writes dst.orders.', 'fits'])
  })

  it("leaves out a table whose name the destination doesn't take", () => {
    const limit = { max: 5, unit: 'bytes' as const, size: (t: string) => t.length }
    const fits = fitTables(
      ['order_items', 'users'],
      { order_items: ok(), users: ok() },
      setup({ target: target({ limit }) }),
    )
    expect(fits.map(reasonOf)).toEqual([
      'The table name is 11 bytes; the destination allows 5. Name the destination table.',
      'fits',
    ])
  })

  it('gives two tables the destination folds to one name different names, in list order', () => {
    const folding = setup({ target: target({ ignoreCase: true }) })
    const fits = fitTables(['Orders', 'orders'], { Orders: ok(), orders: ok() }, folding)
    expect(fits.map((f) => fitsOf(f).targetTable)).toEqual(['Orders', 'src_orders'])
  })

  it('leaves out the later of two tables when no name is left for it', () => {
    const folding = setup({
      target: target({
        ignoreCase: true,
        written: [{ namespace: 'dst', table: 'SRC_ORDERS', pipeline: { id: 'p', name: 'nightly' } }],
      }),
    })
    const fits = fitTables(['Orders', 'orders'], { Orders: ok(), orders: ok() }, folding)
    expect(fits.map(reasonOf)).toEqual(['fits', 'Orders in this list would write dst.orders too'])
  })

  it('checks no target for a destination that declares none', () => {
    const [fit] = fitTables(['orders'], { orders: ok() }, setup({ target: target({ schema: undefined }) }))
    expect(fitsOf(fit).writesTo).toBeNull()
    expect(fitsOf(fit).spec.target_config).toBeUndefined()
  })

  it('leaves out a table whose pipeline name already exists', () => {
    const fits = fitTables(
      ['orders', 'regions'],
      { orders: ok(), regions: ok() },
      setup({ existingNames: ['src.orders → dwh'] }),
    )
    expect(fits.map(reasonOf)).toEqual([
      'A pipeline named src.orders → dwh already exists: create this one on its own to name it',
      'fits',
    ])
  })

  it('leaves out the second of two tables that would get one pipeline name', () => {
    const oneName = setup({ sourcePlaceOf: () => 'src.same', existingNames: null })
    const fits = fitTables(['a', 'b'], { a: ok(), b: ok() }, oneName)
    expect(fits.map(reasonOf)).toEqual([
      'fits',
      'A pipeline named src.same → dwh already exists: create this one on its own to name it',
    ])
  })

  it('checks no existing names when they are not known', () => {
    const [fit] = fitTables(['orders'], { orders: ok() }, setup({ existingNames: null }))
    expect(fit.state).toBe('fits')
  })

  it('gives a table left out no name for a later table to trip on', () => {
    const fits = fitTables(
      ['Orders', 'orders'],
      { Orders: ok({ primary_key: [] }), orders: ok() },
      setup({ target: target({ ignoreCase: true }) }),
    )
    expect(fits.map(reasonOf)).toEqual(['It has no primary key', 'fits'])
    expect(fitsOf(fits[1]).targetTable).toBe('orders')
  })
})

describe('fitTables, from the review of the branch', () => {
  it('leaves out a table pre-flight refused, in its words', () => {
    const refused = (spec: Record<string, unknown>) =>
      spec.stream === 'orders' ? 'wal_level is replica' : null
    const fits = fitTables(['orders', 'regions'], { orders: ok(), regions: ok() }, setup({ refused }))
    expect(fits.map(reasonOf)).toEqual(['wal_level is replica', 'fits'])
  })

  it('gives the names of a table pre-flight refused to the next table that wants them', () => {
    const folding = setup({
      target: target({ ignoreCase: true }),
      refused: (spec) => (spec.stream === 'Orders' ? 'refused' : null),
    })
    const fits = fitTables(['Orders', 'orders'], { Orders: ok(), orders: ok() }, folding)
    expect(fits.map(reasonOf)).toEqual(['refused', 'fits'])
    expect(fitsOf(fits[1]).targetTable).toBe('orders')
  })

  it('leaves out a table whose pipeline name would be longer than a name may be', () => {
    const long = 'x'.repeat(250)
    const fits = fitTables([long, 'orders'], { [long]: ok(), orders: ok() }, setup())
    expect(fits.map(reasonOf)).toEqual([
      'Its pipeline name would be 260 characters, and the most is 255: create this one on its own to name it',
      'fits',
    ])
  })
})

describe('fitTables, from the review of the pull request', () => {
  it("never moves a table onto another ticked table when both ends are one database's schema", () => {
    const same = setup({ target: target({ sameDatabase: true, namespace: 'src' }) })
    const fits = fitTables(['orders', 'src_orders'], { orders: ok(), src_orders: ok() }, same)
    expect(fits.map(reasonOf)).toEqual([
      'src.orders is the table this pipeline reads. Name another destination table or schema.',
      'fits',
    ])
    expect(fitsOf(fits[1]).targetTable).toBe('src_src_orders')
  })

  it('keeps a ticked table reserved though it is itself left out', () => {
    const same = setup({ target: target({ sameDatabase: true, namespace: 'src' }) })
    const fits = fitTables(
      ['orders', 'src_orders'],
      { orders: ok(), src_orders: ok({ primary_key: [] }) },
      same,
    )
    expect(fits.map((f) => f.state)).toEqual(['out', 'out'])
  })

  it('reserves nothing when the ends are different databases', () => {
    const fits = fitTables(['orders', 'src_orders'], { orders: ok(), src_orders: ok() }, setup())
    expect(fits.map((f) => fitsOf(f).targetTable)).toEqual(['orders', 'src_orders'])
  })
})

describe('fitTables, from the third review of the pull request', () => {
  it('gives out a target as it is sent, without the space a table name ends in', () => {
    const fits = fitTables(['orders ', 'orders'], { 'orders ': ok(), orders: ok() }, setup())
    expect(fits.map((f) => fitsOf(f).targetTable)).toEqual(['orders', 'src_orders'])
  })

  it('never lands a table on another ticked table through the space its own name ends in', () => {
    const same = setup({ target: target({ sameDatabase: true, namespace: 'src' }) })
    const fits = fitTables(['orders ', 'orders'], { 'orders ': ok(), orders: ok() }, same)
    expect(fitsOf(fits[0]).targetTable).toBe('src_orders')
    expect(reasonOf(fits[1])).toBe(
      'src.orders is the table this pipeline reads. Name another destination table or schema.',
    )
  })
})

describe('fitTables, a target that still lands on a ticked table', () => {
  it('leaves the table out when neither its name nor its fallback is free of the tables this pass reads', () => {
    const same = setup({ target: target({ sameDatabase: true, namespace: 'src' }) })
    const tables = ['orders ', 'orders', 'src_orders']
    const fits = fitTables(tables, { 'orders ': ok(), orders: ok(), src_orders: ok() }, same)
    expect(reasonOf(fits[0])).toBe(
      'src.orders is another table of the source: create this one on its own to name its table',
    )
    // And it holds no name for the tables after it.
    expect(fitsOf(fits[2]).targetTable).toBe('src_src_orders')
  })
})

describe('fitTables, a table of the source that is not ticked', () => {
  const same = (listed: string[]) =>
    setup({ listed, target: target({ sameDatabase: true, namespace: 'src' }) })

  it('never moves a table onto one the source lists, ticked or not', () => {
    // `orders` is its own source, and its fallback is a table nobody ticked.
    const [fit] = fitTables(['orders'], { orders: ok() }, same(['orders', 'src_orders']))
    expect(reasonOf(fit)).toBe(
      'src.orders is the table this pipeline reads. Name another destination table or schema.',
    )
  })

  it('leaves out a table whose name, as it is sent, is another table the source lists', () => {
    const [fit] = fitTables(['orders '], { 'orders ': ok() }, same(['orders ', 'orders', 'src_orders']))
    expect(reasonOf(fit)).toBe(
      'src.orders is another table of the source: create this one on its own to name its table',
    )
  })

  it('takes the fallback when the source lists no such table', () => {
    const [fit] = fitTables(['orders'], { orders: ok() }, same(['orders', 'customers']))
    expect(fitsOf(fit).targetTable).toBe('src_orders')
  })

  it("minds the source's tables only where both ends are one database's schema", () => {
    const [fit] = fitTables(['orders'], { orders: ok() }, setup({ listed: ['orders', 'src_orders'] }))
    expect(fitsOf(fit).targetTable).toBe('orders')
  })
})

describe('fitTables, a pipeline name as the API takes it', () => {
  it('counts a name in characters, as the API does, not in UTF-16 units', () => {
    // 125 characters outside the basic plane: 131 characters with the rest, 256 units.
    const place = '\u{1F600}'.repeat(125)
    const [fit] = fitTables(['orders'], { orders: ok() }, setup({ sourcePlaceOf: () => place }))
    expect(fitsOf(fit).name).toBe(`${place} → dwh`)
  })

  it('says how many characters a name too long has', () => {
    const place = '\u{1F600}'.repeat(250)
    const [fit] = fitTables(['orders'], { orders: ok() }, setup({ sourcePlaceOf: () => place }))
    expect(reasonOf(fit)).toBe(
      'Its pipeline name would be 256 characters, and the most is 255: create this one on its own to name it',
    )
  })

  it('judges a name as it is sent, without the spaces around it', () => {
    const padded = setup({ sourcePlaceOf: (table) => ` ${table}`, existingNames: ['orders → dwh'] })
    const fits = fitTables(['orders', 'regions'], { orders: ok(), regions: ok() }, padded)
    expect(reasonOf(fits[0])).toBe(
      'A pipeline named orders → dwh already exists: create this one on its own to name it',
    )
    expect(fitsOf(fits[1]).name).toBe('regions → dwh')
  })

  it('measures a name without the spaces around it', () => {
    const place = `${' '.repeat(10)}${'a'.repeat(249)}`
    const [fit] = fitTables(['orders'], { orders: ok() }, setup({ sourcePlaceOf: () => place }))
    expect(fitsOf(fit).name).toHaveLength(255)
  })
})

describe('cursorChoices', () => {
  it('counts each column over the tables that can follow it, most common first, then by name', () => {
    const schemas: Schemas = {
      a: ok(),
      b: ok({ columns: { id: 'integer', updated_at: 'timestamp' } }),
      c: ok({ cursor_columns: ['updated_at'] }),
      d: { ok: false, error: 'boom' },
    }
    expect(cursorChoices(['a', 'b', 'c', 'd', 'e'], schemas)).toEqual([
      { column: 'updated_at', count: 3 },
      { column: 'id', count: 2 },
      { column: 'name', count: 1 },
    ])
  })

  it('counts only the tables ticked', () => {
    expect(cursorChoices(['a'], { a: ok({ columns: { id: 'integer' } }), b: ok() })).toEqual([
      { column: 'id', count: 1 },
    ])
  })
})

describe('cursorLabel', () => {
  it('says how many of the tables have the column', () => {
    expect(cursorLabel('updated_at', 31, 40)).toBe('updated_at: 31 of 40 tables')
    expect(cursorLabel('id', 1, 1)).toBe('id: 1 of 1 table')
    expect(cursorLabel('id', 1200, 2000)).toBe('id: 1,200 of 2,000 tables')
  })
})

describe('sameAsSent', () => {
  const sent: PipelineCreate = {
    name: 'src.orders → dwh',
    source_connection_id: 's1',
    destination_connection_id: 'd1',
    stream: 'orders',
    read_strategy: 'INCREMENTAL',
    write_mode: 'MERGE',
    delete_strategy: 'IGNORE',
    primary_key_columns: ['id'],
    read_config: { cursor_column: 'updated_at', namespace: 'src' },
    target_config: { namespace: 'dst', table: 'orders' },
    type_change: 'STOP',
    lineage_columns: ['run_id'],
    schedule_type: 'FIXED_INTERVAL',
    schedule_config: { interval_seconds: 900 },
    max_rows_per_run: 5000,
    max_retries: 3,
    retry_delay_seconds: 60,
  }
  // The pipeline as the API lists it after that create.
  const stored = (over: Partial<Pipeline> = {}) =>
    ({
      id: 'p1',
      ...sent,
      // Stored with its keys in another order, and what was not sent as null.
      read_config: { namespace: 'src', cursor_column: 'updated_at' },
      run_timeout_seconds: null,
      ...over,
    }) as Pipeline

  it('knows the pipeline it sent', () => {
    expect(sameAsSent(stored(), sent)).toBe(true)
  })

  it('knows it with both lineage columns, which the API stores in its own order', () => {
    const both = { ...sent, lineage_columns: ['run_id', 'first_seen_at'] }
    expect(sameAsSent(stored({ lineage_columns: ['first_seen_at', 'run_id'] }), both)).toBe(true)
    expect(sameAsSent(stored({ lineage_columns: ['first_seen_at'] }), both)).toBe(false)
  })

  it("knows it with the destination's default options, which the API stores though they were not sent", () => {
    const stored_ = stored({ target_config: { names: 'upper_snake', namespace: 'dst', table: 'orders' } })
    expect(sameAsSent(stored_, sent)).toBe(true)
    // An option that was sent is held to what was sent.
    const chosen = { ...sent, target_config: { names: 'as_source', namespace: 'dst', table: 'orders' } }
    expect(sameAsSent(stored_, chosen)).toBe(false)
    // And where it writes is compared both ways: a schema stored that was not sent is another place.
    const noSchema = { ...sent, target_config: { table: 'orders' } }
    expect(sameAsSent(stored_, noSchema)).toBe(false)
  })

  it('holds the data loss accepted to what was sent, whoever accepted it and when', () => {
    const loss = { column: 'at', kind: 'FRACTION_CUT' as const, from: 'a', to: 'b', key: false }
    const other = { ...loss, column: 'paid_at' }
    const accepting = { ...sent, acknowledged_data_loss: [loss, other] }
    const by = { by: 'admin@ferryman.dev', at: '2026-11-21T00:00:00Z' }
    expect(
      sameAsSent(
        stored({
          data_loss_acknowledged: [
            { ...other, ...by },
            { ...loss, ...by },
          ],
        }),
        accepting,
      ),
    ).toBe(true)
    expect(sameAsSent(stored({ data_loss_acknowledged: [{ ...loss, ...by }] }), accepting)).toBe(false)
    expect(sameAsSent(stored({ data_loss_acknowledged: [{ ...loss, ...by }] }), sent)).toBe(false)
    expect(sameAsSent(stored({ data_loss_acknowledged: [] }), sent)).toBe(true)
  })

  it('still tells a key in another order apart', () => {
    const two = { ...sent, primary_key_columns: ['id', 'region'] }
    expect(sameAsSent(stored({ primary_key_columns: ['region', 'id'] }), two)).toBe(false)
  })

  it('takes nothing sent, null and no settings for one', () => {
    const bare = { ...sent, read_strategy: 'FULL_LOAD', read_config: null, target_config: undefined }
    expect(
      sameAsSent(stored({ read_strategy: 'FULL_LOAD', read_config: {}, target_config: null }), bare),
    ).toBe(true)
  })

  it.each<[string, Partial<Pipeline>]>([
    ['another name', { name: 'other' }],
    ['another source', { source_connection_id: 's9' }],
    ['another destination', { destination_connection_id: 'd9' }],
    ['another table', { stream: 'customers' }],
    ['another read strategy', { read_strategy: 'FULL_LOAD' }],
    ['another write mode', { write_mode: 'APPEND' }],
    ['another delete handling', { delete_strategy: 'SOFT_DELETE' }],
    ['another key', { primary_key_columns: ['id', 'region'] }],
    ['another source schema', { read_config: { cursor_column: 'updated_at', namespace: 'sales' } }],
    ['another cursor', { read_config: { cursor_column: 'created_at', namespace: 'src' } }],
    ['a column list it did not send', { read_config: { ...sent.read_config, columns: ['id'] } }],
    ['another destination table', { target_config: { namespace: 'dst', table: 'orders_v2' } }],
    ['another destination schema', { target_config: { namespace: 'raw', table: 'orders' } }],
    ['another type-change policy', { type_change: 'REBUILD' }],
    ['other lineage columns', { lineage_columns: [] }],
    ['another schedule type', { schedule_type: 'MANUAL' }],
    ['another interval', { schedule_config: { interval_seconds: 3600 } }],
    ['another row cap', { max_rows_per_run: null }],
    ['other retries', { max_retries: 5 }],
    ['another retry delay', { retry_delay_seconds: 300 }],
    ['a time limit it did not send', { run_timeout_seconds: 7200 }],
  ])('does not take a pipeline with %s for it', (_what, over) => {
    expect(sameAsSent(stored(over), sent)).toBe(false)
  })
})
