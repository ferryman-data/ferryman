import type { SchemaChange } from '../api/client'
import { VIEWER_CLOCK } from './clock'

// What a run changed in the destination table (Run.schema_changes), in words, short: what
// changed, from what, to what. A name (a column, a key's columns) is a part of its own, so the
// screen can set it apart from the words around it (components/SchemaChangeLine).
export type ChangePart = string | { name: string }

export function schemaChangeParts(c: SchemaChange): ChangePart[] {
  const column = { name: c.column }
  switch (c.change) {
    case 'added':
      return ['Column ', column, ` added (${c.to})`]
    case 'widened':
    case 'converted':
      return ['Column ', column, ` changed from ${c.from} to ${c.to}`]
    case 'kept_as':
      return [
        'Column ',
        column,
        ` changed from ${c.from} to ${c.to}, earlier values kept in `,
        { name: c.kept_as ?? '' },
      ]
    case 'no_longer_in_source':
      return ['Column ', column, ' no longer in the source']
    case 'not_null_set':
      return ['Column ', column, ' no longer allows nulls']
    case 'not_null_dropped':
      return ['Column ', column, ' now allows nulls']
    case 'key_replaced':
      // The table's primary key gave way to a unique key on the pipeline's: "key" is true of both.
      return ['Key changed from ', { name: c.from ?? '' }, ' to ', { name: c.to ?? '' }]
    default:
      return ['Column ', column, `: ${c.change}`]
  }
}

export function schemaChangeText(c: SchemaChange): string {
  return schemaChangeParts(c)
    .map((p) => (typeof p === 'string' ? p : p.name))
    .join('')
}

// When a change was made, with its year: a table's history outlives its runs.
export function changedWhen(iso: string): string {
  return new Date(iso).toLocaleString('en-US', { dateStyle: 'medium', timeStyle: 'short', ...VIEWER_CLOCK })
}
