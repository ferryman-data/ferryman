import type { KeyboardEvent } from 'react'

// Whether a key belongs to an input method's composition (Japanese, Chinese, Korean …): Enter
// there confirms a candidate and the arrows move among them, so a field that acts on its own keys
// leaves them alone. Most browsers say so in `isComposing`; Safari ends the composition before the
// Enter's keydown, which then reports `isComposing: false` and the composition key code, 229.
export function isComposing(e: KeyboardEvent): boolean {
  return e.nativeEvent.isComposing || e.keyCode === 229
}
