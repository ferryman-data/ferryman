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

// The same values in words, as a schedule type is (lib/schedule.ts:scheduleTypeName): what a tag,
// an option card and a sentence about one say. The API, a pipeline file and the guide's examples
// keep the enum's own names.
const NAMES: Record<string, string> = {
  FULL_LOAD: 'Full load',
  INCREMENTAL: 'Incremental',
  CDC: 'CDC',
  CHANGE_TRACKING: 'Change tracking',
  APPEND: 'Append',
  MERGE: 'Merge',
  REPLACE: 'Replace',
  IGNORE: 'Ignore',
  SOFT_DELETE: 'Soft delete',
  HARD_DELETE: 'Hard delete',
  STOP: 'Stop',
  REBUILD: 'Rebuild',
}
export const behaviorName = (value: string): string => (Object.hasOwn(NAMES, value) ? NAMES[value] : value)

export function behaviorTagClass(value: string): string {
  const tone = Object.hasOwn(TONES, value) ? TONES[value] : undefined
  return tone ? `tag tone-${tone}` : 'tag'
}
