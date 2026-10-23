// A pipeline's read strategy, write mode and delete strategy each get a tint per value, so a
// column of them can be scanned. Status colours and the lime accent are kept out. Hues repeat
// across the three settings, which always sit under their own column or tile label; within one
// setting every value differs. Magenta marks the two that remove destination rows.
const TONES: Record<string, 'blue' | 'violet' | 'magenta'> = {
  INCREMENTAL: 'blue',
  CDC: 'violet',
  APPEND: 'blue',
  REPLACE: 'magenta',
  SOFT_DELETE: 'violet',
  HARD_DELETE: 'magenta',
}

export function behaviorTagClass(value: string): string {
  const tone = Object.hasOwn(TONES, value) ? TONES[value] : undefined
  return tone ? `tag tone-${tone}` : 'tag'
}
