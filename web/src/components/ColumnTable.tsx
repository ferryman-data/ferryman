interface Props {
  columns: Record<string, string>
  selectable?: boolean
  selected?: string[]
  // The selection is shown but can't be changed (a key the source defines).
  locked?: boolean
  onToggle?: (col: string) => void
}

export default function ColumnTable({ columns, selectable, selected = [], locked, onToggle }: Props) {
  const names = Object.keys(columns)
  if (names.length === 0) return null
  return (
    <div className="table-scroll">
      <table className="grid col-table">
        <thead>
          <tr>
            {selectable && <th className="check" />}
            <th>Column</th>
            <th>Type</th>
          </tr>
        </thead>
        <tbody>
          {names.map((c) => (
            <tr
              key={c}
              className={selectable && !locked ? 'clickable' : ''}
              onClick={selectable && !locked && onToggle ? () => onToggle(c) : undefined}
            >
              {selectable && (
                <td className="check">
                  <input
                    type="checkbox"
                    checked={selected.includes(c)}
                    disabled={locked}
                    aria-label={`use ${c} in primary key`}
                    onChange={() => !locked && onToggle?.(c)}
                    onClick={(e) => e.stopPropagation()}
                  />
                </td>
              )}
              <td className="mono">{c}</td>
              <td className="mono muted">{columns[c]}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  )
}
