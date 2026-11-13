import { useEffect, useRef, type ReactNode } from 'react'

// Why a request failed: a page that didn't load, a save or a sign-in that was refused. An alert,
// so a screen reader hears it, and scrolled into view when it appears: a save's reason sits above
// the first field of a form taller than the window, where pressing Save at the bottom showed
// nothing happen. A dialog's refusal is its own (ConfirmDialog's `error`).
export default function ErrorText({ children }: { children: ReactNode }) {
  const ref = useRef<HTMLParagraphElement>(null)
  useEffect(() => {
    // Nearest: no scroll at all when it is already in view. Absent under jsdom.
    ref.current?.scrollIntoView?.({ block: 'nearest' })
  }, [children])
  return (
    <p ref={ref} className="error" role="alert">
      {children}
    </p>
  )
}
