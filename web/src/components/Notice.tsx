import type { ReactNode } from 'react'

// An in-page notice, in the toasts' language (Toaster): a flat panel, outlined all round, its tone
// carried by a mark in a ring on the first line, never by a colored edge. The title is that first
// line, with the notice's one action beside it when it has one; anything more goes under it.
export default function Notice({
  tone,
  title,
  action,
  role = 'note',
  children,
}: {
  tone: 'warn' | 'info'
  title: ReactNode
  action?: ReactNode
  role?: 'note' | 'status' | 'alert'
  children?: ReactNode
}) {
  return (
    <div className={`notice ${tone}`} role={role}>
      <span className="notice-icon">{tone === 'warn' ? <WarnMark /> : <InfoMark />}</span>
      <div className="notice-body">
        <div className="notice-head">
          <span className="notice-title">{title}</span>
          {action}
        </div>
        {children}
      </div>
    </div>
  )
}

// The toast's mark in a ring, and an "i" in one.
const WarnMark = () => (
  <svg viewBox="0 0 24 24" aria-hidden="true">
    <path d="M3 12a9 9 0 1 0 18 0 9 9 0 1 0-18 0M12 7.5v5.5M12 16.5v.01" />
  </svg>
)

const InfoMark = () => (
  <svg viewBox="0 0 24 24" aria-hidden="true">
    <path d="M3 12a9 9 0 1 0 18 0 9 9 0 1 0-18 0M12 11v5.5M12 7.5v.01" />
  </svg>
)
