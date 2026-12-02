import { useState } from 'react'
import { parameterTypeName, type NamedValues } from '../lib/jobs'
import ConfirmDialog from './ConfirmDialog'

// What a SQL step's text can name, behind a button under its SQL: the run's values, the job's
// parameters and each earlier step's, every one as it is typed. A list this long has no room in
// a line of help.
export default function JobValuesHelp({ n, groups }: { n: number; groups: NamedValues[] }) {
  const [open, setOpen] = useState(false)
  return (
    <>
      <button
        type="button"
        className="btn-ghost"
        aria-haspopup="dialog"
        aria-label={`Values step ${n} can name`}
        onClick={() => setOpen(true)}
      >
        Values it can name
      </button>
      {open && (
        <ConfirmDialog title={`Values step ${n} can name`} info onCancel={() => setOpen(false)}>
          <p className="muted small">
            Write one bare in the SQL, never inside quotes. It is handed to the database as a value, apart
            from the text.
          </p>
          <div className="named-values">
            {groups.map((group) => (
              <section key={group.heading}>
                <h3 className="kv-heading">{group.heading}</h3>
                {group.none && <p className="muted small">{group.none}</p>}
                {group.values.length > 0 && (
                  <ul>
                    {group.values.map((value) => (
                      <li key={value.reference}>
                        <code className="mono">{value.reference}</code>
                        <span className="muted small">
                          {parameterTypeName(value.type)}: {value.what}
                        </span>
                      </li>
                    ))}
                  </ul>
                )}
              </section>
            ))}
          </div>
        </ConfirmDialog>
      )}
    </>
  )
}
