import { describe, expect, it } from 'vitest'
import { BLOB_READ_SCHEMA } from '../test/readSchema'
import {
  describeReadOptions,
  editableReadSchema,
  integerFits,
  readOptionFields,
  readOptionProblem,
  shownReadOptions,
} from './readOptions'

describe('read options', () => {
  it('shows CSV settings, with their defaults, only for CSV', () => {
    expect(shownReadOptions(BLOB_READ_SCHEMA, { file_format: 'csv' })).toEqual({
      file_format: 'csv',
      file_discovery: 'listing',
      csv_delimiter: 'comma',
      csv_header: true,
    })
    // A setting left over from CSV is not sent for Parquet.
    expect(
      shownReadOptions(BLOB_READ_SCHEMA, { file_format: 'parquet', csv_delimiter: 'semicolon' }),
    ).toEqual({
      file_format: 'parquet',
      file_discovery: 'listing',
    })
  })

  it('shows the custom delimiter only while the delimiter is custom, and asks for it', () => {
    const shown = shownReadOptions(BLOB_READ_SCHEMA, { file_format: 'csv', csv_delimiter: 'custom' })
    expect(readOptionFields(BLOB_READ_SCHEMA, shown).map(([k]) => k)).toContain('csv_custom_delimiter')
    expect(readOptionProblem(BLOB_READ_SCHEMA, shown)).toBe('Enter a custom delimiter.')
    expect(readOptionProblem(BLOB_READ_SCHEMA, { ...shown, csv_custom_delimiter: '~' })).toBeNull()
  })

  it('offers the file name filter for every file format but a Delta table, and sends it only when set', () => {
    const fields = (options: Record<string, string>) =>
      readOptionFields(BLOB_READ_SCHEMA, shownReadOptions(BLOB_READ_SCHEMA, options)).map(([k]) => k)
    expect(fields({ file_format: 'parquet' })).toEqual([
      'file_format',
      'file_name_contains',
      'file_discovery',
      'files_per_run',
    ])
    expect(fields({ file_format: 'delta' })).toEqual(['file_format'])
    expect(shownReadOptions(BLOB_READ_SCHEMA, { file_format: 'parquet', file_name_contains: '' })).toEqual({
      file_format: 'parquet',
      file_discovery: 'listing',
    })
    expect(
      shownReadOptions(BLOB_READ_SCHEMA, { file_format: 'delta', file_name_contains: '_Added_' }),
    ).toEqual({ file_format: 'delta' })
    expect(
      describeReadOptions(BLOB_READ_SCHEMA, { file_format: 'json', file_name_contains: '_Added_' }),
    ).toBe('File format: JSON · File names containing: _Added_')
  })

  it('offers JSON read whole for JSON and JSON Lines, one column per field by default', () => {
    expect(shownReadOptions(BLOB_READ_SCHEMA, { file_format: 'jsonl' })).toEqual({
      file_format: 'jsonl',
      file_discovery: 'listing',
      json_columns: 'fields',
    })
    expect(shownReadOptions(BLOB_READ_SCHEMA, { file_format: 'parquet', json_columns: 'payload' })).toEqual({
      file_format: 'parquet',
      file_discovery: 'listing',
    })
    expect(describeReadOptions(BLOB_READ_SCHEMA, { file_format: 'json', json_columns: 'payload' })).toBe(
      'File format: JSON · Columns: The whole object, as payload',
    )
  })

  it('asks for a format when the folder gave none', () => {
    expect(readOptionProblem(BLOB_READ_SCHEMA, shownReadOptions(BLOB_READ_SCHEMA, {}))).toBe(
      'Pick a file format.',
    )
  })

  it('says a saved pipeline’s settings in words', () => {
    expect(
      describeReadOptions(BLOB_READ_SCHEMA, {
        file_format: 'csv',
        csv_delimiter: 'semicolon',
        csv_header: false,
      }),
    ).toBe('File format: CSV · Delimiter: Semicolon (;) · First row names the columns: no')
  })

  // How new files are found, and how many a run takes, decide no columns, so an existing pipeline
  // may change them: the edit form offers each as a field, not in the fixed settings' words.
  it('sets apart the settings an existing pipeline may change', () => {
    expect(Object.keys(editableReadSchema(BLOB_READ_SCHEMA).properties ?? {})).toEqual([
      'file_discovery',
      'files_per_run',
    ])
    expect(
      describeReadOptions(BLOB_READ_SCHEMA, { file_format: 'parquet', file_discovery: 'change_feed' }),
    ).toBe('File format: Parquet')
  })

  // Cosmos DB's documents per request (AzureCosmosSource.read_schema).
  const PAGED = {
    properties: {
      page_size: {
        type: 'integer',
        title: 'Documents per request',
        minimum: 1,
        maximum: 1000,
        default: 1000,
        'x-editable': true,
      },
    },
  }

  it('takes a whole number within its bounds, its default when untouched', () => {
    const prop = PAGED.properties.page_size
    expect(['1', '250', '1000'].every((typed) => integerFits(prop, typed))).toBe(true)
    expect(['', ' ', '0', '1001', '2.5', 'ten'].some((typed) => integerFits(prop, typed))).toBe(false)
    expect(shownReadOptions(PAGED, {})).toEqual({ page_size: 1000 })
    expect(readOptionProblem(PAGED, { page_size: 250 })).toBeNull()
    // Blank is unset: the default, or what the pipeline already has.
    expect(shownReadOptions(PAGED, { page_size: '' })).toEqual({})
    expect(readOptionProblem(PAGED, {})).toBeNull()
  })

  it('refuses a number as typed while it does not fit, and says the bounds', () => {
    const said = 'Give documents per request a whole number from 1 to 1,000.'
    expect(readOptionProblem(PAGED, { page_size: '5000' })).toBe(said)
    // What the browser couldn't read at all ("1e").
    expect(readOptionProblem(PAGED, { page_size: Number.NaN })).toBe(said)
  })

  it('says a number among a saved pipeline’s settings', () => {
    expect(describeReadOptions(PAGED, { page_size: 250 }, true)).toBe('Documents per request: 250')
    expect(editableReadSchema(PAGED)).toEqual(PAGED)
  })
})
