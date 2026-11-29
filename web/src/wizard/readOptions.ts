import type { JsonSchemaProp, ReadOptions, ReadSchema } from '../api/client'

// Whether a field with x-when is shown: while each named setting has that value, or one of
// those values.
const shownFor = (prop: JsonSchemaProp, values: ReadOptions) =>
  Object.entries(prop['x-when'] ?? {}).every(([other, value]) =>
    Array.isArray(value) ? value.some((v) => values[other] === v) : values[other] === value,
  )

// The settings shown, in schema order, with their values: what the user changed over what the
// server read the columns with, else the field's default. A field hidden by x-when is never sent
// (a CSV option for Parquet), nor is a blank text one, which is the same as leaving it unset.
export function shownReadOptions(schema: ReadSchema, values: ReadOptions): ReadOptions {
  const out: ReadOptions = {}
  for (const [key, prop] of Object.entries(schema.properties ?? {})) {
    if (!shownFor(prop, out)) continue
    const value = values[key] ?? prop.default
    if (value !== undefined && value !== '') out[key] = value
  }
  return out
}

export function readOptionFields(schema: ReadSchema, shown: ReadOptions): [string, JsonSchemaProp][] {
  return Object.entries(schema.properties ?? {}).filter(([, prop]) => shownFor(prop, shown))
}

// Whether what was typed into a whole number's field is one, within the field's bounds.
export function integerFits(prop: JsonSchemaProp, typed: string): boolean {
  const number = Number(typed)
  return (
    typed.trim() !== '' &&
    Number.isInteger(number) &&
    (prop.minimum === undefined || number >= prop.minimum) &&
    (prop.maximum === undefined || number <= prop.maximum)
  )
}

// What a shown setting still needs, as the wizard's blocker says it; null when they are complete.
export function readOptionProblem(schema: ReadSchema, shown: ReadOptions): string | null {
  for (const [key, prop] of readOptionFields(schema, shown)) {
    const name = (prop.title ?? key).toLowerCase()
    if (prop.enum && shown[key] === undefined) return `Pick a ${name}.`
    if (prop.minLength && !shown[key]) return `Enter a ${name}.`
    // Left blank it is the source's default, or what the pipeline already has.
    if (prop.type === 'integer' && shown[key] !== undefined && typeof shown[key] !== 'number') {
      const range =
        prop.minimum !== undefined && prop.maximum !== undefined
          ? ` from ${prop.minimum.toLocaleString('en-US')} to ${prop.maximum.toLocaleString('en-US')}`
          : ''
      return `Give ${name} a whole number${range}.`
    }
  }
  return null
}

// The settings an existing pipeline may change (x-editable: how new files are found), which the
// edit form offers; the rest decide its columns and are fixed.
export function editableReadSchema(schema: ReadSchema): ReadSchema {
  return {
    properties: Object.fromEntries(
      Object.entries(schema.properties ?? {}).filter(([, prop]) => prop['x-editable']),
    ),
  }
}

// A saved pipeline's settings in words. The edit form shows the fixed ones this way, beside
// fields for the ones it can change; the pipeline's page shows them all (`withEditable`).
export function describeReadOptions(schema: ReadSchema, options: ReadOptions, withEditable = false): string {
  return readOptionFields(schema, options)
    .filter(([key, prop]) => key in options && (withEditable || !prop['x-editable']))
    .map(([key, prop]) => {
      const value = options[key]
      const text =
        typeof value === 'boolean'
          ? value
            ? 'yes'
            : 'no'
          : typeof value === 'number'
            ? value.toLocaleString('en-US')
            : (prop['x-enum-titles']?.[value] ?? value)
      return `${prop.title ?? key}: ${text}`
    })
    .join(' · ')
}
