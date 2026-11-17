import { useLayoutEffect, useRef } from 'react'

// Puts the menu's one marker (`.nav-mark`) on the current page's link (`aria-current="page"`).
// It moves by its CSS transition, which starts from wherever the marker is drawn, so a page
// chosen mid-slide carries on from there. Measured from the link, which never moves, and inside
// the container's content, so a scroll isn't a move. The first placement, one after a page no
// link marks, and a resize (the rail, the drawer) are instant: arriving and a change of layout
// aren't moves.
function place(box: HTMLElement, instant: boolean) {
  const mark = box.querySelector<HTMLElement>('.nav-mark')
  if (!mark) return
  const link = box.querySelector<HTMLElement>('[aria-current="page"]')
  if (!link) {
    mark.hidden = true
    mark.style.transform = ''
    return
  }
  const top = link.getBoundingClientRect().top - box.getBoundingClientRect().top + box.scrollTop
  const to = `translateY(${top}px)`
  const arriving = mark.hidden || mark.style.transform === ''
  mark.hidden = false
  if (!instant && !arriving) {
    mark.style.transform = to
    return
  }
  mark.style.transition = 'none'
  mark.style.transform = to
  // Read the layout so the jump is applied before the transition is given back.
  void mark.offsetHeight
  mark.style.transition = ''
}

// Attach the ref to the element holding the links and the marker; pass what decides the current
// link (the path).
export function useMarkSlide<T extends HTMLElement>(key: string) {
  const box = useRef<T>(null)

  useLayoutEffect(() => {
    if (box.current) place(box.current, false)
  }, [key])

  useLayoutEffect(() => {
    const el = box.current
    if (!el || typeof ResizeObserver !== 'function') return
    const observer = new ResizeObserver(() => place(el, true))
    observer.observe(el)
    return () => observer.disconnect()
  }, [])

  return box
}
