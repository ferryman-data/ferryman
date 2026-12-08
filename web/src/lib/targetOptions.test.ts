import { describe, expect, it } from 'vitest'
import type { TargetSchema } from '../api/client'
import {
  changedTargetOptions,
  describeTargetOptions,
  editableTargetSchema,
  namedAsWritten,
  shownTargetOptions,
  targetOptionFields,
} from './targetOptions'

// Snowflake's, as its catalog entry declares it.
const SNOWFLAKE: TargetSchema = {
  properties: {
    names: {
      type: 'string',
      title: 'Names',
      enum: ['upper_snake', 'as_source'],
      default: 'upper_snake',
      'x-enum-titles': { upper_snake: 'Upper snake case', as_source: 'As in the source' },
      'x-names': true,
    },
    namespace: { type: 'string', title: 'Schema' },
    table: { type: 'string', title: 'Table', 'x-default-from': 'source.stream' },
  },
}

// SQL Server's, as its catalog entry declares it.
const SQL_SERVER: TargetSchema = {
  properties: {
    namespace: { type: 'string', title: 'Schema' },
    table: { type: 'string', title: 'Table', 'x-default-from': 'source.stream' },
    lock: {
      type: 'string',
      title: 'Lock',
      enum: ['automatic', 'table'],
      default: 'automatic',
      'x-enum-titles': { automatic: 'Automatic', table: 'Whole table' },
      'x-editable': true,
    },
  },
}

describe('target options an existing pipeline may change', () => {
  it('are only those marked editable', () => {
    expect(targetOptionFields(editableTargetSchema(SQL_SERVER)).map(([k]) => k)).toEqual(['lock'])
    expect(targetOptionFields(editableTargetSchema(SNOWFLAKE))).toEqual([])
    expect(targetOptionFields(editableTargetSchema(undefined))).toEqual([])
  })

  it('are sent only when the user changed one from what the pipeline has', () => {
    expect(changedTargetOptions(SQL_SERVER, { table: 't', lock: 'automatic' }, {})).toBeNull()
    expect(
      changedTargetOptions(SQL_SERVER, { table: 't', lock: 'automatic' }, { lock: 'automatic' }),
    ).toBeNull()
    expect(changedTargetOptions(SQL_SERVER, { table: 't', lock: 'automatic' }, { lock: 'table' })).toEqual({
      lock: 'table',
    })
    // A pipeline made before the choice existed: untouched it sends nothing, chosen it sends it.
    expect(changedTargetOptions(SQL_SERVER, { table: 't' }, {})).toBeNull()
    expect(changedTargetOptions(SQL_SERVER, { table: 't' }, { lock: 'table' })).toEqual({ lock: 'table' })
    // Never a fixed choice, whatever the edits hold.
    expect(changedTargetOptions(SNOWFLAKE, { names: 'upper_snake' }, { names: 'as_source' })).toBeNull()
  })
})

describe('target options', () => {
  it('are the choices besides the place', () => {
    expect(targetOptionFields(SNOWFLAKE).map(([k]) => k)).toEqual(['names'])
    expect(targetOptionFields({ properties: { table: { type: 'string' } } })).toEqual([])
    expect(targetOptionFields(undefined)).toEqual([])
  })

  it('take the default until changed, and ignore a value the schema does not offer', () => {
    expect(shownTargetOptions(SNOWFLAKE, {})).toEqual({ names: 'upper_snake' })
    expect(shownTargetOptions(SNOWFLAKE, { names: 'as_source' })).toEqual({ names: 'as_source' })
    expect(shownTargetOptions(SNOWFLAKE, { names: 'shouting' })).toEqual({ names: 'upper_snake' })
  })

  it('are described in words, leaving out what the destination no longer declares', () => {
    expect(describeTargetOptions(SNOWFLAKE, { names: 'as_source', table: 'orders', gone: 'x' })).toEqual([
      { label: 'Names', value: 'As in the source' },
    ])
    expect(describeTargetOptions(SNOWFLAKE, { table: 'orders' })).toEqual([])
  })

  it('name the default table as the engine writes it', () => {
    expect(namedAsWritten(SNOWFLAKE, { names: 'upper_snake' }, 'orderLines')).toBe('ORDER_LINES')
    expect(namedAsWritten(SNOWFLAKE, { names: 'as_source' }, 'orderLines')).toBe('orderLines')
    // No upper snake form: as in the source, as default_table keeps it.
    expect(namedAsWritten(SNOWFLAKE, { names: 'upper_snake' }, 'prénom')).toBe('prénom')
    expect(namedAsWritten({ properties: { table: { type: 'string' } } }, {}, 'orderLines')).toBe('orderLines')
  })
})
