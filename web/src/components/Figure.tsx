import type { ReactNode } from 'react'

// One figure of a `.figure-strip`: what it is, its value, and a note under it.
export default function Figure({
  name,
  children,
  note,
}: {
  name: string
  children: ReactNode
  note?: ReactNode
}) {
  return (
    <div>
      <div className="k">{name}</div>
      <div className="v">{children}</div>
      {note && <div className="note">{note}</div>}
    </div>
  )
}
