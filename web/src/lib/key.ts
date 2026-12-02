import type { UniqueKey } from '../api/client'

// A pipeline's key against the keys its source vouches for (#580), as the engine's
// connectors/validation.py judges it at pre-flight and on every run: change one, change the other.

// How a key the source can't prove unique is accepted: on a table or view that declares no key, or
// in place of a key the table declares, which needs `pipelines:override_key`.
export type UnverifiedKey = 'NO_SOURCE_KEY' | 'REPLACES_SOURCE_KEY'
export const OVERRIDE_KEY = 'pipelines:override_key'

// null: the key needs nobody's acceptance. Either the source declares no keys at all (a folder of
// files: `uniqueKeys` null), or the key holds one of its declared keys whole, which proves it, and
// every column of it is NOT NULL (`notNull`): a column beside the declared key that can be empty
// makes a key no destination can store, so it is accepted like any other the table can't vouch for.
export function unverifiedKey(
  key: string[],
  uniqueKeys: UniqueKey[] | null,
  notNull: string[],
): UnverifiedKey | null {
  if (uniqueKeys === null || key.length === 0) return null
  const proven = uniqueKeys.some((k) => k.columns.every((c) => key.includes(c)))
  if (proven && key.every((c) => notNull.includes(c))) return null
  return uniqueKeys.length > 0 ? 'REPLACES_SOURCE_KEY' : 'NO_SOURCE_KEY'
}

// An acceptance is for one key of one table: the mark it is held under names both, so a key
// accepted on one table isn't accepted on the next one chosen, where the same columns are ticked.
export const keyMarkOf = (kind: UnverifiedKey | null, key: string[], table: string[]) =>
  JSON.stringify([kind, [...key].sort(), table])

// The same columns, in any order: the order of a key's columns changes nothing it dedups on.
export const sameKey = (a: string[], b: string[]) =>
  [...a].sort().join('\u0000') === [...b].sort().join('\u0000')

export const keyName = (k: UniqueKey) => (k.primary ? 'Primary key' : 'Unique key')

// What accepting an unverified key takes on, said before the wizard moves on and beside the
// record of who accepted it. The first sentence is the point: nothing fails.
export const MERGE_WARNING =
  'If two rows have the same values in these columns, the destination keeps only one of them, and nothing fails.'
export const SAME_RUN_NOTE =
  'A run stops with an error when it reads two rows with the same key. Rows that arrive in different runs replace each other silently.'

export function unverifiedTitle(kind: UnverifiedKey, view: boolean): string {
  if (view) return "Ferryman can't check this key: a view declares no key"
  return kind === 'REPLACES_SOURCE_KEY'
    ? "Ferryman can't check this key: it replaces the key the table declares"
    : "Ferryman can't check this key: no unique key of the table covers it"
}

// What an accepted key is, on the wizard's summary and the pipeline's page.
export function unverifiedReason(kind: UnverifiedKey): string {
  return kind === 'REPLACES_SOURCE_KEY'
    ? "Used in place of the table's declared key"
    : 'The source declares no key that covers it'
}

// Why a change read isn't offered with such a key (validation.validate_key_acceptance), nor Rows
// per run: a capped read goes on after the last key it read, and would pass over a second row
// that shares it.
export const CHANGE_READ_NEEDS_KEY = 'it needs a key the source table declares'
export const ROW_CAP_NEEDS_KEY = 'Rows per run is not offered here: it needs a key the source table declares.'
