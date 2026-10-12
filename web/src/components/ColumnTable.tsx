interface Props {
  columns: Record<string, string>
  selectable?: boolean
  selected?: string[]
  onToggle?: (col: string) => void
}

export default function ColumnTable({ columns, selectable, selected = [], onToggle }: Props) {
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
              className={selectable ? 'clickable' : ''}
              onClick={selectable && onToggle ? () => onToggle(c) : undefined}
            >
              {selectable && (
                <td className="check">
                  <input
                    type="checkbox"
                    checked={selected.includes(c)}
                    aria-label={`use ${c} in primary key`}
                    onChange={() => onToggle?.(c)}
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
