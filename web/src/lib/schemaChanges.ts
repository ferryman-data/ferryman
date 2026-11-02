import type { SchemaChange } from '../api/client'

// What a run changed in the destination table (Run.schema_changes), in words. The column and
// types are shown as the destination names them.
export function schemaChangeText(c: SchemaChange): string {
  switch (c.change) {
    case 'added':
      return `Added ${c.column} (${c.to})`
    case 'widened':
      return `Widened ${c.column} from ${c.from} to ${c.to}`
    case 'converted':
      return `Changed ${c.column} from ${c.from} to ${c.to}, converting its values`
    case 'kept_as':
      return `Changed ${c.column} from ${c.from} to ${c.to}: its earlier values are kept in ${c.kept_as}, and it is filled from the source`
    case 'no_longer_in_source':
      return `${c.column} is no longer in the source: kept, empty in new rows`
    case 'not_null_set':
      return `${c.column} no longer accepts empty values, as at the source`
    case 'not_null_dropped':
      return `${c.column} accepts empty values, as at the source`
    case 'key_replaced':
      return `Replaced the table's primary key (${c.from}) with a unique key on (${c.to}), the pipeline's key`
    default:
      return `${c.column}: ${c.change}`
  }
}
