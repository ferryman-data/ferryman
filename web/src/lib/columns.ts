// The columns a pipeline copies (#210): every one the source has but those left out, its key and
// cursor always, since every write dedups on the key and the cursor moves the watermark.
export function copiedColumns(names: string[], leftOut: string[], always: string[]): string[] {
  return names.filter((c) => !leftOut.includes(c) || always.includes(c))
}

// read_config.columns: the copied list when a column is left out. Without one it is left unsent,
// and the pipeline copies every column, any the source adds later too.
export function columnsChoice(names: string[], leftOut: string[], always: string[]): string[] | undefined {
  const copied = copiedColumns(names, leftOut, always)
  return copied.length < names.length ? copied : undefined
}

export function toggled(list: string[], col: string): string[] {
  return list.includes(col) ? list.filter((c) => c !== col) : [...list, col]
}
