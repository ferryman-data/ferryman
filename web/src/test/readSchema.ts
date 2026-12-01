import type { ReadSchema } from '../api/client'

// The shape of Blob Storage's read_schema.
export const BLOB_READ_SCHEMA: ReadSchema = {
  properties: {
    file_format: {
      type: 'string',
      title: 'File format',
      enum: ['csv', 'parquet', 'jsonl', 'json', 'delta'],
      'x-enum-titles': {
        csv: 'CSV',
        parquet: 'Parquet',
        jsonl: 'JSON Lines',
        json: 'JSON',
        delta: 'Delta table',
      },
    },
    file_name_contains: {
      type: 'string',
      title: 'File names containing',
      'x-when': { file_format: ['csv', 'parquet', 'jsonl', 'json'] },
    },
    file_discovery: {
      type: 'string',
      title: 'Find new files by',
      enum: ['listing', 'change_feed'],
      default: 'listing',
      'x-editable': true,
      'x-when': { file_format: ['csv', 'parquet', 'jsonl', 'json'] },
      'x-enum-titles': { listing: 'Listing the folder', change_feed: "The account's change feed" },
    },
    files_per_run: {
      type: 'integer',
      title: 'Files per run',
      minimum: 0,
      maximum: 100000,
      'x-editable': true,
      'x-when': { file_format: ['csv', 'parquet', 'jsonl', 'json'] },
    },
    json_columns: {
      type: 'string',
      title: 'Columns',
      enum: ['fields', 'payload'],
      default: 'fields',
      'x-when': { file_format: ['jsonl', 'json'] },
      'x-enum-titles': { fields: 'One per field', payload: 'The whole object, as payload' },
    },
    csv_delimiter: {
      type: 'string',
      title: 'Delimiter',
      enum: ['comma', 'semicolon', 'custom'],
      default: 'comma',
      'x-when': { file_format: 'csv' },
      'x-enum-titles': { comma: 'Comma (,)', semicolon: 'Semicolon (;)', custom: 'Another character' },
    },
    csv_custom_delimiter: {
      type: 'string',
      title: 'Custom delimiter',
      minLength: 1,
      maxLength: 1,
      'x-when': { csv_delimiter: 'custom' },
    },
    csv_header: {
      type: 'boolean',
      title: 'First row names the columns',
      default: true,
      'x-when': { file_format: 'csv' },
    },
  },
}
