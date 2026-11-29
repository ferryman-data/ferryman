import type { ReadOptions, ReadSchema } from '../api/client'
import FieldHelp from '../components/FieldHelp'
import Segmented, { SEGMENTED_MAX } from '../components/Segmented'
import { integerFits, readOptionFields } from './readOptions'

interface Props {
  schema: ReadSchema
  // The settings shown and their values (readOptions.shownReadOptions).
  values: ReadOptions
  onChange: (key: string, value: string | boolean | number) => void
}

const fieldId = (key: string) => `ro-${key}`
const helpId = (key: string) => `ro-${key}-help`

// How the source reads the chosen stream (a folder's file format and CSV settings), rendered
// from the source's read_schema as the connection form renders its config_schema: a choice as a
// row of radios (two or three, a segmented control), a yes or no as a switch row, a whole number
// and text as an input, each with its help under it.
export default function ReadOptionFields({ schema, values, onChange }: Props) {
  return (
    <>
      {readOptionFields(schema, values).map(([key, prop]) => {
        const title = prop.title ?? key
        const help = prop.description ? <FieldHelp id={helpId(key)} text={prop.description} /> : null
        const describedBy = prop.description ? helpId(key) : undefined
        if (prop.type === 'boolean') {
          return (
            <div key={key} className="field toggle-field">
              <span className="toggle-text">
                <label htmlFor={fieldId(key)} className="field-label">
                  {title}
                </label>
                {help}
              </span>
              <span className="switch">
                <input
                  id={fieldId(key)}
                  type="checkbox"
                  role="switch"
                  aria-describedby={describedBy}
                  checked={values[key] === true}
                  onChange={(e) => onChange(key, e.target.checked)}
                />
                <span className="track" aria-hidden>
                  <span className="knob" />
                </span>
              </span>
            </div>
          )
        }
        if (prop.enum) {
          return (
            <fieldset key={key} className="enum-field" aria-label={title} aria-describedby={describedBy}>
              <legend>
                <span className="field-name">{title}</span>
              </legend>
              {prop.enum.length <= SEGMENTED_MAX ? (
                <Segmented
                  name={fieldId(key)}
                  value={typeof values[key] === 'string' ? (values[key] as string) : ''}
                  options={prop.enum.map((opt) => ({
                    value: opt,
                    label: prop['x-enum-titles']?.[opt] ?? opt,
                  }))}
                  onChange={(v) => onChange(key, v)}
                />
              ) : (
                <div className="radio-row">
                  {prop.enum.map((opt) => (
                    <label key={opt} className="radio-inline">
                      <input
                        type="radio"
                        name={fieldId(key)}
                        value={opt}
                        checked={values[key] === opt}
                        onChange={() => onChange(key, opt)}
                      />
                      {prop['x-enum-titles']?.[opt] ?? opt}
                    </label>
                  ))}
                </div>
              )}
              {help}
            </fieldset>
          )
        }
        if (prop.type === 'integer') {
          const typed = values[key] === undefined ? '' : String(values[key])
          return (
            <div key={key} className="field">
              <span className="field-name">
                <label htmlFor={fieldId(key)} className="field-label">
                  {title}
                </label>
              </span>
              <input
                id={fieldId(key)}
                aria-describedby={describedBy}
                aria-invalid={(typed !== '' && !integerFits(prop, typed)) || undefined}
                className="short"
                type="number"
                inputMode="numeric"
                min={prop.minimum}
                max={prop.maximum}
                step={1}
                value={typed}
                // What doesn't fit is kept as typed, which readOptionProblem refuses: the setting
                // never keeps a number the box no longer shows.
                onChange={(e) =>
                  onChange(key, integerFits(prop, e.target.value) ? Number(e.target.value) : e.target.value)
                }
              />
              {help}
            </div>
          )
        }
        return (
          <div key={key} className="field">
            <span className="field-name">
              <label htmlFor={fieldId(key)} className="field-label">
                {title}
              </label>
            </span>
            <input
              id={fieldId(key)}
              aria-describedby={describedBy}
              className={prop.maxLength !== undefined && prop.maxLength <= 3 ? 'mono short' : 'mono'}
              value={typeof values[key] === 'string' ? (values[key] as string) : ''}
              maxLength={prop.maxLength}
              placeholder={prop.examples?.length ? String(prop.examples[0]) : undefined}
              spellCheck={false}
              onChange={(e) => onChange(key, e.target.value)}
            />
            {help}
          </div>
        )
      })}
    </>
  )
}
