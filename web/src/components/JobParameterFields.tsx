import { useId } from 'react'
import type { JobParameter } from '../api/client'
import { parameterExample, parameterTypeName } from '../lib/jobs'
import FieldHelp from './FieldHelp'
import Segmented from './Segmented'

// A parameter's value as its box holds it: its text, empty for NULL. True or false is a choice
// of three, NULL among them; every other type is typed, with how it is written as the box's hint.
export function ParameterValueInput({
  id,
  type,
  value,
  onChange,
  label,
  describedBy,
}: {
  id: string
  type: string
  value: string
  onChange: (value: string) => void
  // The box's name where no label points at it (a choice of three has no one control to label).
  label: string
  describedBy?: string
}) {
  if (type === 'BOOLEAN')
    return (
      <Segmented
        name={id}
        ariaLabel={label}
        value={value}
        options={[
          { value: 'true', label: 'True' },
          { value: 'false', label: 'False' },
          { value: '', label: 'NULL' },
        ]}
        onChange={onChange}
      />
    )
  return (
    <input
      id={id}
      value={value}
      onChange={(e) => onChange(e.target.value)}
      placeholder={parameterExample(type)}
      spellCheck={false}
      aria-describedby={describedBy}
    />
  )
}

// The values one run is given, a box per parameter of the job, each starting at its default.
export default function JobRunValues({
  parameters,
  texts,
  onChange,
}: {
  parameters: JobParameter[]
  texts: Record<string, string>
  onChange: (name: string, text: string) => void
}) {
  const id = useId()
  return (
    <>
      {parameters.map((parameter) => {
        const label = `${parameter.name} (${parameterTypeName(parameter.type).toLowerCase()})`
        return (
          <div key={parameter.name} className="modal-typed">
            {parameter.type === 'BOOLEAN' ? (
              <span>{label}</span>
            ) : (
              <label htmlFor={`${id}-${parameter.name}`}>{label}</label>
            )}
            <ParameterValueInput
              id={`${id}-${parameter.name}`}
              type={parameter.type}
              value={texts[parameter.name] ?? ''}
              onChange={(text) => onChange(parameter.name, text)}
              label={label}
              describedBy={`${id}-help`}
            />
          </div>
        )
      })}
      <FieldHelp
        id={`${id}-help`}
        text="For this run alone: the job keeps its defaults. An empty box is NULL. The run's page shows the values it ran with."
      />
    </>
  )
}
