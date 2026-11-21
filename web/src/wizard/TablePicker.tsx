import { useState } from 'react'
import NameFilter from '../components/NameFilter'
import { SkeletonBlock } from '../components/Skeleton'
import { listStatus } from '../lib/listState'

interface Props {
  // null until the list for the chosen source (and namespace) has loaded.
  tables: string[] | null
  error: string | null
  // Tables that already have a pipeline, by name, with that pipeline's name.
  taken: Record<string, { id: string; name: string }>
  selected: string[]
  // The most tables one pass takes.
  max: number
  // What the tables are listed in ("schema", "connection"), for the empty line.
  where: string
  onChange: (selected: string[]) => void
}

// The tables a pass of the wizard of several makes pipelines for: ticked one at a time, or all
// that a name filter leaves. A table that already has a pipeline stays listed, disabled with
// whose it is, as in the wizard of one: hiding it would leave the user wondering where it went.
export default function TablePicker(p: Props) {
  const [filter, setFilter] = useState('')
  const status = listStatus(p.tables, p.error)
  const tables = p.tables ?? []
  const wanted = filter.trim().toLowerCase()
  const shown = wanted ? tables.filter((t) => t.toLowerCase().includes(wanted)) : tables
  const tickable = shown.filter((t) => !Object.hasOwn(p.taken, t))
  const chosen = new Set(p.selected)
  const shownChosen = tickable.filter((t) => chosen.has(t))
  const notShown = p.selected.filter((t) => !shown.includes(t)).length
  const all = tickable.length > 0 && shownChosen.length === tickable.length
  const room = Math.max(p.max - p.selected.length, 0)

  const toggle = (table: string) =>
    p.onChange(chosen.has(table) ? p.selected.filter((t) => t !== table) : [...p.selected, table])
  const toggleAll = () => {
    if (all) return p.onChange(p.selected.filter((t) => !tickable.includes(t)))
    p.onChange([...p.selected, ...tickable.filter((t) => !chosen.has(t)).slice(0, room)])
  }

  return (
    <fieldset className="option-group table-picker">
      <legend className="label">
        Tables<span aria-hidden="true"> *</span>
        <span className="visually-hidden"> (required)</span>
      </legend>
      {status === 'loading' && <SkeletonBlock label="Loading tables…" />}
      {status === 'empty' && <p className="muted">Nothing to read in this {p.where}.</p>}
      {tables.length > 0 && (
        <>
          <div className="table-picker-tools">
            <label className="perm">
              <input
                type="checkbox"
                checked={all}
                disabled={tickable.length === 0 || (!all && room === 0)}
                ref={(el) => {
                  if (el) el.indeterminate = shownChosen.length > 0 && !all
                }}
                onChange={toggleAll}
              />
              <span>Select all {tickable.length.toLocaleString('en-US')} shown</span>
            </label>
            <NameFilter ariaLabel="Table name contains" value={filter} onChange={setFilter} />
          </div>
          <p className="muted small table-picker-count" role="status">
            {p.selected.length.toLocaleString('en-US')} selected
            {notShown > 0 && `, ${notShown.toLocaleString('en-US')} not shown`}
          </p>
          {room === 0 && (
            <p className="muted small table-picker-count" role="status">
              Up to {p.max.toLocaleString('en-US')} tables at a time.
            </p>
          )}
          {shown.length === 0 ? (
            <p className="muted">No table name contains “{filter.trim()}”.</p>
          ) : (
            <ul className="table-picker-list">
              {shown.map((t) => {
                const pipeline = Object.hasOwn(p.taken, t) ? p.taken[t] : undefined
                return (
                  <li key={t}>
                    <label className="perm">
                      <input
                        type="checkbox"
                        checked={chosen.has(t)}
                        disabled={Boolean(pipeline) || (!chosen.has(t) && room === 0)}
                        onChange={() => toggle(t)}
                      />
                      <span className="mono">{t}</span>
                      {pipeline && (
                        <span className="muted small"> Pipeline already configured: {pipeline.name}</span>
                      )}
                    </label>
                  </li>
                )
              })}
            </ul>
          )}
        </>
      )}
    </fieldset>
  )
}
