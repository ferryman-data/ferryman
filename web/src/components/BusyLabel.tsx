import type { ReactNode } from 'react'
import { SpinnerIcon } from './TestIcons'

// A button's words, or while its request is out the spinner beside what it is doing ("Saving…"),
// as the board's busy button showed.
export default function BusyLabel({
  busy,
  doing,
  children,
}: {
  busy: boolean
  doing: string
  children: ReactNode
}) {
  return busy ? (
    <>
      <SpinnerIcon />
      {doing}
    </>
  ) : (
    <>{children}</>
  )
}
