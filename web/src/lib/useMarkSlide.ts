import { useLayoutEffect, useRef } from 'react'
import { ease, enterMs, reducedMotion } from './motion'

// Where the marker is, inside its container's content: a scroll of the container isn't a move.
function place(box: HTMLElement): number | null {
  const mark = box.querySelector<HTMLElement>('.nav-mark')
  if (!mark) return null
  return mark.getBoundingClientRect().top - box.getBoundingClientRect().top + box.scrollTop
}

// The menu's marker (`.nav-mark`, inside the current page's link) moves from the link it was on
// to the new one when the page changes, instead of jumping there. Attach the ref to the element
// holding the links and pass what decides the current link (the path). The first marker, and
// one after a page no link marks, arrives in place; with reduced motion nothing moves. A resize
// (the rail, the drawer) measures it again, so a change of layout doesn't read as a move.
export function useMarkSlide<T extends HTMLElement>(key: string) {
  const box = useRef<T>(null)
  const before = useRef<number | null>(null)

  useLayoutEffect(() => {
    const el = box.current
    if (!el) return
    const was = before.current
    const now = place(el)
    before.current = now
    if (was === null || now === null || Math.abs(was - now) < 1 || reducedMotion()) return
    const mark = el.querySelector<HTMLElement>('.nav-mark')
    if (typeof mark?.animate !== 'function') return
    mark.animate([{ transform: `translateY(${was - now}px)` }, { transform: 'none' }], {
      duration: enterMs(),
      easing: ease(),
    })
  }, [key])

  useLayoutEffect(() => {
    const el = box.current
    if (!el || typeof ResizeObserver !== 'function') return
    const observer = new ResizeObserver(() => {
      before.current = place(el)
    })
    observer.observe(el)
    return () => observer.disconnect()
  }, [])

  return box
}
