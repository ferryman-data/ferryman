import { useEffect, useRef, useState, type ReactNode } from 'react'

// The frame every table sits in: a tray that pans sideways when its table is wider than it.
// While it does, it says so (`pans`), and only then are a row's pinned actions filled, so the row
// slides under them; on a table that fits they sit on the row's own background.
export default function TableScroll({ children }: { children: ReactNode }) {
  const frame = useRef<HTMLDivElement>(null)
  const [pans, setPans] = useState(false)
  useEffect(() => {
    const el = frame.current
    if (!el || typeof ResizeObserver !== 'function') return
    const measure = () => setPans(el.scrollWidth > el.clientWidth)
    // The frame for a window that changes, its table for rows and columns that do.
    const observer = new ResizeObserver(measure)
    observer.observe(el)
    if (el.firstElementChild) observer.observe(el.firstElementChild)
    measure()
    return () => observer.disconnect()
  }, [])
  return (
    <div ref={frame} className={pans ? 'table-scroll pans' : 'table-scroll'}>
      {children}
    </div>
  )
}
