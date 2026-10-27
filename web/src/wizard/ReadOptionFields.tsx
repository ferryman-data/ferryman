import type { ReadOptions, ReadSchema } from '../api/client'
import FieldTip from '../components/FieldTip'
import { readOptionFields } from './readOptions'

interface Props {
  schema: ReadSchema
  // The settings shown and their values (readOptions.shownReadOptions).
  values: ReadOptions
  onChange: (key: string, value: string | boolean) => void
}

const fieldId = (key: string) => `ro-${key}`
const tipId = (key: string) => `ro-${key}-tip`

// How the source reads the chosen stream (a folder's file format and CSV settings), rendered
// from the source's read_schema as the connection form renders its config_schema: a choice as a
// row of radios, a yes or no as a switch, text as an input, each with its help as a tip.
export default function ReadOptionFields({ schema, values, onChange }: Props) {
  return (
    <>
      {readOptionFields(schema, values).map(([key, prop]) => {
        const title = prop.title ?? key
        const tip = prop.description ? (
          <FieldTip id={tipId(key)} about={title} text={prop.description} />
        ) : null
        const describedBy = prop.description ? tipId(key) : undefined
        if (prop.type === 'boolean') {
          return (
            <div key={key} className="field toggle-field">
              <span className="field-name">
                <label htmlFor={fieldId(key)} className="field-label">
                  {title}
                </label>
                {tip}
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
                <span className="field-name">
                  {title}
                  {tip}
                </span>
              </legend>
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
            </fieldset>
          )
        }
        return (
          <div key={key} className="field">
            <span className="field-name">
              <label htmlFor={fieldId(key)} className="field-label">
                {title}
              </label>
              {tip}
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
          </div>
        )
      })}
    </>
  )
}
