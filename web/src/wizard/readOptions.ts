import type { JsonSchemaProp, ReadOptions, ReadSchema } from '../api/client'

// The settings shown, in schema order, with their values: what the user changed over what the
// server read the columns with, else the field's default. A field with x-when is shown only
// while each named setting has that value, so a CSV option is never sent for Parquet.
export function shownReadOptions(schema: ReadSchema, values: ReadOptions): ReadOptions {
  const out: ReadOptions = {}
  for (const [key, prop] of Object.entries(schema.properties ?? {})) {
    const when = prop['x-when'] ?? {}
    if (!Object.entries(when).every(([other, value]) => out[other] === value)) continue
    const value = values[key] ?? prop.default
    if (value !== undefined) out[key] = value
  }
  return out
}

export function readOptionFields(schema: ReadSchema, shown: ReadOptions): [string, JsonSchemaProp][] {
  return Object.entries(schema.properties ?? {}).filter(([, prop]) =>
    Object.entries(prop['x-when'] ?? {}).every(([other, value]) => shown[other] === value),
  )
}

// What a shown setting still needs, as the wizard's blocker says it; null when they are complete.
export function readOptionProblem(schema: ReadSchema, shown: ReadOptions): string | null {
  for (const [key, prop] of readOptionFields(schema, shown)) {
    const name = (prop.title ?? key).toLowerCase()
    if (prop.enum && shown[key] === undefined) return `Pick a ${name}.`
    if (prop.minLength && !shown[key]) return `Enter a ${name}.`
  }
  return null
}

// A saved pipeline's settings in words, for the edit form, which shows them but can't change them.
export function describeReadOptions(schema: ReadSchema, options: ReadOptions): string {
  return readOptionFields(schema, options)
    .filter(([key]) => key in options)
    .map(([key, prop]) => {
      const value = options[key]
      const text =
        typeof value === 'boolean' ? (value ? 'yes' : 'no') : (prop['x-enum-titles']?.[value] ?? value)
      return `${prop.title ?? key}: ${text}`
    })
    .join(' · ')
}
