import { useLayoutEffect, type RefObject } from 'react'

const REDUCED = '(prefers-reduced-motion: reduce)'

// What is dismissed is gone at once: unmounted, its focus handed back, nothing of it left to
// press or to read out. What eases away is a picture of it: a copy of its last frame put where it
// was, inert and hidden from assistive tech, wearing `.leaving`, which index.css animates
// (`*-out`), and removed when that ends. So a close is as fast as it was, and "it is gone" stays
// true for the focus handling and the tests.
//
// No picture where it would only be in the way: with reduced motion (the stylesheet's reduce
// block can't stop a node from being added), where the browser can't say when an animation ends
// (jsdom), and under automation (`navigator.webdriver`), where a locator by text or label would
// find the picture's words beside the page's own for as long as it showed.
function still(): boolean {
  if (typeof Element.prototype.getAnimations !== 'function') return true
  if (navigator.webdriver) return true
  return typeof window.matchMedia === 'function' && window.matchMedia(REDUCED).matches
}

// An inline style reaches the copy through the DOM, never as its `style` attribute, which the
// content security policy may refuse on a node it didn't see parsed.
function sameStyle(from: Element, to: Element) {
  if (from instanceof HTMLElement && to instanceof HTMLElement && from.style.cssText)
    to.style.cssText = from.style.cssText
}

function picture(node: HTMLElement): HTMLElement {
  const copy = node.cloneNode(true) as HTMLElement
  const real = [node, ...node.querySelectorAll('*')]
  const drawn = [copy, ...copy.querySelectorAll('*')]
  drawn.forEach((el, i) => {
    sameStyle(real[i], el)
    // Nothing of the picture can be found by an id, a test id or a form's name, and a radio in
    // it shares no group with one on the page.
    el.removeAttribute('id')
    el.removeAttribute('data-testid')
    el.removeAttribute('name')
  })
  copy.inert = true
  copy.setAttribute('aria-hidden', 'true')
  copy.classList.add('leaving')
  return copy
}

interface Place {
  parent: Node
  // The node it stood before, or null for the end.
  next: Node | null
  // Out of its place, fixed where it was drawn: for what leaves a box that may go with it. Its
  // height and how it scrolled go with it too: its box may be what limited them (a long toast in
  // a stack scrolls inside itself).
  lifted?: { box: DOMRect; overflowY: string }
  // How far each part of it was scrolled, for what is already out of the page when it leaves and
  // can no longer say.
  scrolled?: Map<Element, number>
}

function leave(node: HTMLElement, place: Place) {
  if (still()) return
  const copy = picture(node)
  const scrolled = [node, ...node.querySelectorAll('*')].map((el) => place.scrolled?.get(el) ?? el.scrollTop)
  // After the commit that takes the node away: until then it may only be a rehearsal (React's
  // strict mode runs every cleanup once at mount), which leaves the node where it is.
  queueMicrotask(() => {
    const { parent, lifted } = place
    if (node.isConnected || !parent.isConnected) return
    if (lifted) {
      copy.style.left = `${lifted.box.left}px`
      copy.style.top = `${lifted.box.top}px`
      copy.style.width = `${lifted.box.width}px`
      copy.style.height = `${lifted.box.height}px`
      copy.style.overflowY = lifted.overflowY
    }
    parent.insertBefore(copy, place.next?.parentNode === parent ? place.next : null)
    ;[copy, ...copy.querySelectorAll('*')].forEach((el, i) => {
      if (scrolled[i]) el.scrollTop = scrolled[i]
    })
    const running = copy.getAnimations({ subtree: true })
    const out = running.filter((a) => a instanceof CSSAnimation && a.animationName.endsWith('-out'))
    // The copy would arrive all over again (a dialog's settle, a list's drop): it is drawn as
    // arrived. What loops (a spinner) keeps turning.
    for (const a of running) {
      if (out.includes(a) || a.effect?.getComputedTiming().iterations === Infinity) continue
      a.finish()
    }
    if (out.length === 0) {
      copy.remove()
      return
    }
    void Promise.allSettled(out.map((a) => a.finished)).then(() => copy.remove())
  })
}

// For something a component shows and hides itself (`shown && <ul ref={ref}>`): a Select's list,
// a menu, a picker; and for a dialog, shown for as long as it is mounted (pass `true`). Its place
// is taken when it is shown: by the time it is hidden, React has already taken it out, and out of
// the page nothing is scrolled, so how far each part was is noted as it scrolls.
export function useLeave(shown: boolean, ref: RefObject<HTMLElement | null>): void {
  useLayoutEffect(() => {
    const node = ref.current
    const parent = node?.parentNode
    if (!shown || !node || !parent) return
    const scrolled = new Map<Element, number>()
    const note = (e: Event) => {
      if (e.target instanceof Element) scrolled.set(e.target, e.target.scrollTop)
    }
    // A scroll doesn't bubble: caught on its way down, a part's is seen from the element itself.
    node.addEventListener('scroll', note, true)
    return () => {
      node.removeEventListener('scroll', note, true)
      leave(node, { parent, next: null, scrolled })
    }
  }, [shown, ref])
}

// For an element that is rendered or not where it stands (an opened row, an opened level of a
// tree): `<tr ref={leaving}>`. A ref callback of one identity, so React calls it only when the
// element arrives and when it goes; the picture takes the element's own place, so what is below
// moves up as it closes.
export function leaving(node: HTMLElement | null) {
  if (!node) return
  return () => {
    if (node.parentNode) leave(node, { parent: node.parentNode, next: node.nextSibling })
  }
}

// For an element whose box may go with it (the last toast takes the stack along): its picture is
// put on the page itself, fixed where the element was drawn.
export function leavingLifted(node: HTMLElement | null) {
  if (!node) return
  return () => {
    if (node.isConnected)
      leave(node, {
        parent: document.body,
        next: null,
        lifted: { box: node.getBoundingClientRect(), overflowY: getComputedStyle(node).overflowY },
      })
  }
}
