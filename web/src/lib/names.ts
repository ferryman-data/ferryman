// A source name as Snowflake's own convention writes it (#423): upper snake case, queried without
// quotes. The engine's rule (engine/src/ferryman/connectors/names.py) is the same, kept in step by
// the cases in names.contract.json, which engine/tests/connectors/test_names.py writes.

// A lower-case letter or a digit before an upper-case one: orderId, address2Line.
const CASE = /(?<=[a-z0-9])(?=[A-Z])/g
// The end of an acronym: the last capital of a run before a lower-case letter, HTTPServer.
const ACRONYM = /(?<=[A-Z])(?=[A-Z][a-z])/g
// Any run of characters that aren't an ASCII letter or digit.
const OTHER = /[^A-Za-z0-9]+/g
// eslint-disable-next-line no-control-regex -- ASCII is exactly the range U+0000 to U+007F
const ASCII = /^[\x00-\x7f]*$/

// Null when the name has no such form: Snowflake's unquoted names are ASCII, and a name of
// nothing but separators has no words.
export function upperSnake(name: string): string | null {
  if (!ASCII.test(name)) return null
  const words = name
    .replace(CASE, '_')
    .replace(ACRONYM, '_')
    .replace(OTHER, '_')
    .replace(/^_+|_+$/g, '')
  if (!words) return null
  const out = words.toUpperCase()
  return /^[0-9]/.test(out) ? `_${out}` : out
}
