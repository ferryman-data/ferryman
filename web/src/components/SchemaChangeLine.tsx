import type { SchemaChange } from '../api/client'
import { schemaChangeParts } from '../lib/schemaChanges'

// One schema change in words, its names set in bold: a column named in plain words ("order
// total") would otherwise be lost in the sentence.
export default function SchemaChangeLine({ change }: { change: SchemaChange }) {
  return (
    <>
      {schemaChangeParts(change).map((part, i) =>
        typeof part === 'string' ? part : <strong key={i}>{part.name}</strong>,
      )}
    </>
  )
}
