// What a script animation (element.animate) takes from the stylesheet, so index.css stays the home
// of the motion tokens; and the reduced-motion check, which the stylesheet's reduce block can't
// make for a script animation.
export function enterMs(): number {
  const value = getComputedStyle(document.documentElement).getPropertyValue('--dur-enter').trim()
  const ms = parseFloat(value)
  return Number.isFinite(ms) ? (value.endsWith('s') && !value.endsWith('ms') ? ms * 1000 : ms) : 180
}

export function ease(): string {
  return getComputedStyle(document.documentElement).getPropertyValue('--ease').trim() || 'ease-out'
}

export function reducedMotion(): boolean {
  return (
    typeof window.matchMedia === 'function' && window.matchMedia('(prefers-reduced-motion: reduce)').matches
  )
}
