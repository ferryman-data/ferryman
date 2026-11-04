import type { ReactNode } from 'react'

// A list's empty row, the same on every page: what isn't there, what that means, and for a list
// filtered to nothing, a way to clear the filter.
export default function EmptyRow({
  colSpan,
  title,
  children,
  clear,
}: {
  colSpan: number
  title: string
  children?: ReactNode
  clear?: { label: string; onClick: () => void }
}) {
  return (
    <tr>
      <td colSpan={colSpan} className="empty">
        <span className="empty-t">{title}</span>
        {children && <span className="muted small">{children}</span>}
        {clear && (
          <span className="empty-action">
            <button type="button" className="link" onClick={clear.onClick}>
              {clear.label}
            </button>
          </span>
        )}
      </td>
    </tr>
  )
}
