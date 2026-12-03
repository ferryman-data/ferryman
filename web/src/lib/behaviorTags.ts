// A pipeline's read strategy, write mode, delete strategy and type-change policy each get a tint
// per value, so a column of them can be scanned. Status colors and the lime accent are kept out.
// Hues repeat across the settings, which always sit under their own column or tile label; within
// one setting every value differs, except the two change reads, which behave alike and share one.
// Magenta marks the two that remove destination rows, and sand the plain choice of each setting.
const TONES: Record<string, 'blue' | 'violet' | 'magenta' | 'sand'> = {
  FULL_LOAD: 'sand',
  MERGE: 'sand',
  IGNORE: 'sand',
  STOP: 'sand',
  INCREMENTAL: 'blue',
  CDC: 'violet',
  CHANGE_TRACKING: 'violet',
  APPEND: 'blue',
  REPLACE: 'magenta',
  SOFT_DELETE: 'violet',
  HARD_DELETE: 'magenta',
  REBUILD: 'violet',
}

export function behaviorTagClass(value: string): string {
  const tone = Object.hasOwn(TONES, value) ? TONES[value] : undefined
  return tone ? `tag tone-${tone}` : 'tag'
}
