import { useState } from 'react'
import type { JsonSchemaProp, TargetSchema } from '../api/client'
import Select from '../components/Select'
import type { NameLimit } from '../lib/bytes'
import { nameMisfit } from '../lib/targetName'
import { useToast } from '../toast/ToastContext'
import BusyLabel from '../components/BusyLabel'
import { isComposing } from '../lib/keys'
import FieldHelp from '../components/FieldHelp'
import Segmented, { SEGMENTED_MAX } from '../components/Segmented'
import type { TargetOptions } from '../lib/targetOptions'

interface Props {
  // What the destination says a pipeline may set, in the order it should be shown.
  schema: TargetSchema | undefined
  // The destination's word for its namespace ("Schema"); empty when it has none.
  namespaceLabel: string
  namespace: string
  namespaceLocked: boolean
  namespaces: string[] | null
  // Asked for and not yet answered; false once the request failed.
  namespacesLoading?: boolean
  creatable: boolean
  // The longest a name may be, in UTF-8 bytes; null when the destination gives none.
  nameLimit: NameLimit | null
  // The wizard of several tables names no table: each takes its default, so neither the field
  // nor who already writes it is shown.
  noTable?: boolean
  table?: string
  // The pipeline already writing this place, if any.
  takenBy?: string | null
  // The chosen namespace is not on the destination.
  missing: boolean
  creating: boolean
  createError: string | null
  onNamespace: (n: string) => void
  onTable?: (t: string) => void
  // The destination connection's name, for the message that confirms a namespace was created.
  destinationName: string
  // Resolves true once the namespace exists; a failure arrives as createError.
  onCreateNamespace: (name: string) => Promise<boolean>
  // The destination's other choices (Snowflake's names) as they stand (lib/targetOptions).
  options: TargetOptions
  onOption: (key: string, value: string) => void
}

const CREATE = '__create__'

export default function TargetFields(p: Props) {
  const [adding, setAdding] = useState(false)
  const [newName, setNewName] = useState('')
  const toast = useToast()
  // The missing-namespace notice just disappears on success, which read as nothing happening.
  const create = async (name: string) => {
    if (await p.onCreateNamespace(name)) {
      // Closed here, by what happened. Hidden instead whenever the typed name equaled the
      // chosen one, the field vanished mid-word on the way from `public` to `public_staging`,
      // and "Create a schema…" did nothing the second time.
      setAdding(false)
      setNewName('')
      toast.success(`${p.namespaceLabel} '${name}' created on ${p.destinationName || 'the destination'}`)
    }
  }
  const noun = p.namespaceLabel.toLowerCase()
  // The destination's word for a table ("folder" for a Delta table).
  const tableNoun = (p.schema?.properties?.table?.title ?? 'table').toLowerCase()
  const props = p.schema?.properties ?? {}
  const showCreate = adding
  const over = (text: string) => p.nameLimit !== null && p.nameLimit.size(text) > p.nameLimit.max
  const tooLong = (what: string, text: string) =>
    `${what} name is ${p.nameLimit?.size(text)} ${p.nameLimit?.unit}; this destination allows ${p.nameLimit?.max}.`
  const namespaceTooLong = over(p.namespace)

  const namespaceField = (title: string) => {
    const existing = [...new Set([...(p.namespaces ?? []), p.namespace].filter(Boolean))]
    const choices = p.namespaceLocked ? [p.namespace] : existing
    return (
      <>
        <label key="namespace">
          {title}
          <Select
            value={showCreate ? CREATE : p.namespace}
            disabled={p.namespaceLocked}
            loading={
              p.namespacesLoading && !p.namespaceLocked && !p.namespace ? `Loading ${noun}s…` : undefined
            }
            placeholder={`Select a ${noun}…`}
            options={[
              ...choices.map((n) => ({ value: n, label: n })),
              ...(p.creatable && !p.namespaceLocked ? [{ value: CREATE, label: `Create a ${noun}…` }] : []),
            ]}
            onChange={(v) => {
              if (v === CREATE) setAdding(true)
              else {
                setAdding(false)
                p.onNamespace(v)
              }
            }}
          />
        </label>
        {showCreate && (
          <div className="field-pair">
            <label>
              New {noun} name
              <input
                value={newName}
                onChange={(e) => setNewName(e.target.value)}
                // Enter creates the namespace, as its button does, and never submits the wizard.
                onKeyDown={(e) => {
                  if (e.key !== 'Enter' || isComposing(e)) return
                  e.preventDefault()
                  if (!p.creating && newName.trim() && !over(newName)) void create(newName.trim())
                }}
              />
            </label>
            <button
              type="button"
              className="btn-ghost"
              disabled={p.creating || !newName.trim() || over(newName)}
              onClick={() => void create(newName.trim())}
            >
              <BusyLabel busy={p.creating} doing="Creating…">{`Create ${noun}`}</BusyLabel>
            </button>
          </div>
        )}
        {showCreate && over(newName) && (
          <p className="error small" role="status">
            {tooLong(p.namespaceLabel, newName)}
          </p>
        )}
        {!showCreate && namespaceTooLong && (
          <p className="error small" role="status">
            {tooLong(p.namespaceLabel, p.namespace)}
          </p>
        )}
        {p.missing && !showCreate && !namespaceTooLong && (
          <p className="error small" role="status">
            {p.namespaceLabel} '{p.namespace}' doesn't exist on the destination.{' '}
            {p.creatable && (
              <button
                type="button"
                className="btn-ghost"
                disabled={p.creating}
                onClick={() => void create(p.namespace)}
              >
                <BusyLabel busy={p.creating} doing="Creating…">
                  Create it
                </BusyLabel>
              </button>
            )}
          </p>
        )}
        {p.createError && (
          <p className="error small" role="alert">
            Could not create the {noun}: {p.createError}
          </p>
        )}
      </>
    )
  }

  return (
    <>
      {Object.entries(props).map(([key, prop]) => {
        const title = prop.title ?? key
        if (key === 'namespace') return p.namespaceLabel ? <div key={key}>{namespaceField(title)}</div> : null
        if (prop.enum && key in p.options) {
          return (
            <TargetOptionField
              key={key}
              name={key}
              prop={prop}
              value={p.options[key]}
              onChange={(v) => p.onOption(key, v)}
            />
          )
        }
        if (key === 'table') {
          if (p.noTable) return null
          const table = p.table ?? ''
          return (
            <div key={key}>
              <label>
                {title}
                <input
                  value={table}
                  placeholder={String(prop.examples?.[0] ?? '')}
                  onChange={(e) => p.onTable?.(e.target.value)}
                />
              </label>
              {over(table) && (
                <p className="error small" role="status">
                  {tooLong(title, table)}
                </p>
              )}
              {!over(table) && nameMisfit(prop, table.trim()) && (
                <p className="error small" role="status">
                  {title} {nameMisfit(prop, table.trim())}
                </p>
              )}
            </div>
          )
        }
        return null
      })}
      {!p.noTable && p.takenBy && (
        <p className="error small" role="status">
          {p.takenBy} already writes this {tableNoun}. Choose another {tableNoun}
          {noun ? ` or ${noun}` : ''}.
        </p>
      )}
    </>
  )
}

// One of a destination's choices beyond where it writes (Snowflake's names, SQL Server's lock),
// shown as a read setting's choice is (ReadOptionFields): two or three as segments. The wizard's
// target step and the edit form, for a choice an existing pipeline may change, both show it.
export function TargetOptionField({
  name,
  prop,
  value,
  onChange,
}: {
  name: string
  prop: JsonSchemaProp
  value: string
  onChange: (value: string) => void
}) {
  const title = prop.title ?? name
  const choices = prop.enum ?? []
  const helpId = `target-${name}-help`
  return (
    <fieldset
      className="enum-field"
      aria-label={title}
      aria-describedby={prop.description ? helpId : undefined}
    >
      <legend>
        <span className="field-name">{title}</span>
      </legend>
      {choices.length <= SEGMENTED_MAX ? (
        <Segmented
          name={`target-${name}`}
          value={value}
          options={choices.map((opt) => ({
            value: opt,
            label: prop['x-enum-titles']?.[opt] ?? opt,
          }))}
          onChange={onChange}
        />
      ) : (
        <div className="radio-row">
          {choices.map((opt) => (
            <label key={opt} className="radio-inline">
              <input
                type="radio"
                name={`target-${name}`}
                value={opt}
                checked={value === opt}
                onChange={() => onChange(opt)}
              />
              {prop['x-enum-titles']?.[opt] ?? opt}
            </label>
          ))}
        </div>
      )}
      {prop.description && <FieldHelp id={helpId} text={prop.description} />}
    </fieldset>
  )
}
