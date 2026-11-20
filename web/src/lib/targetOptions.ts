import type { JsonSchemaProp, TargetSchema } from '../api/client'
import { upperSnake } from './names'

// A destination's target settings besides where it writes (Snowflake's names), from its
// target_schema: each a choice, with the schema's default. Sent in target_config beside the
// namespace and table, and fixed once the pipeline is created.
export type TargetOptions = Record<string, string>

const PLACE = new Set(['namespace', 'table'])

export function targetOptionFields(schema: TargetSchema | undefined): [string, JsonSchemaProp][] {
  return Object.entries(schema?.properties ?? {}).filter(([key, prop]) => !PLACE.has(key) && prop.enum)
}

// The choices as they stand: what the user changed, else the default (else the first choice).
export function shownTargetOptions(schema: TargetSchema | undefined, edits: TargetOptions): TargetOptions {
  const out: TargetOptions = {}
  for (const [key, prop] of targetOptionFields(schema)) {
    const edit = edits[key]
    out[key] =
      edit !== undefined && prop.enum?.includes(edit)
        ? edit
        : typeof prop.default === 'string'
          ? prop.default
          : (prop.enum?.[0] ?? '')
  }
  return out
}

// Each setting as words, "Names: Upper snake case", for the review step and the pipeline's page.
// A saved setting the destination no longer declares is left out.
export function describeTargetOptions(
  schema: TargetSchema | undefined,
  options: Record<string, unknown>,
): { label: string; value: string }[] {
  return targetOptionFields(schema)
    .filter(([key]) => typeof options[key] === 'string')
    .map(([key, prop]) => {
      const value = options[key] as string
      return { label: prop.title ?? key, value: prop['x-enum-titles']?.[value] ?? value }
    })
}

// A name from the source as the destination will write it, by the setting marked x-names: upper
// snake case where it says so and the name has that form, else as in the source. The engine's
// default_table does the same.
export function namedAsWritten(
  schema: TargetSchema | undefined,
  options: TargetOptions,
  name: string,
): string {
  const setting = targetOptionFields(schema).find(([, prop]) => prop['x-names'])
  if (!setting || options[setting[0]] !== 'upper_snake') return name
  return upperSnake(name) ?? name
}
