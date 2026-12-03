import { useLayoutEffect, useRef } from 'react'

// Puts a segmented control's one thumb (`.seg-thumb`) under its chosen segment (`.seg-option.on`),
// as `useMarkSlide` puts the menu's marker on the page's link. It moves by its CSS transition,
// which starts from wherever the thumb is drawn, so a choice made mid-slide carries on from
// there. The first placement and a resize are instant: arriving and a change of layout aren't
// moves. Where nothing can be measured (no chosen segment, a control not laid out) the thumb
// stays hidden and the chosen segment keeps its own fill (index.css).
function place(box: HTMLElement, instant: boolean) {
  const thumb = box.querySelector<HTMLElement>('.seg-thumb')
  if (!thumb) return
  const on = box.querySelector<HTMLElement>('.seg-option.on')
  if (!on || !on.offsetWidth) {
    thumb.hidden = true
    return
  }
  const arriving = thumb.hidden
  thumb.hidden = false
  if (instant || arriving) thumb.style.transition = 'none'
  thumb.style.width = `${on.offsetWidth}px`
  thumb.style.height = `${on.offsetHeight}px`
  thumb.style.transform = `translate(${on.offsetLeft}px, ${on.offsetTop}px)`
  if (instant || arriving) {
    // Read the layout so the jump is applied before the transition is given back.
    void thumb.offsetHeight
    thumb.style.transition = ''
  }
}

// Attach the ref to the control; pass what decides the chosen segment (its value).
export function useThumbSlide<T extends HTMLElement>(key: string) {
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
