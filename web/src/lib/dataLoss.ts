import type { DataLoss } from '../api/client'

// What a column loses at the destination (#264), in words: the server says which column, what
// kind of loss and the two types; the sentence is the SPA's. A key column says what the loss can
// do there: two source rows become one.
export function dataLossText(loss: DataLoss): string {
  const what =
    loss.kind === 'FRACTION_CUT'
      ? `${loss.from} is written as ${loss.to}: fractional seconds past what it keeps are cut.`
      : `${loss.from} is written as ${loss.to}: digits past its scale are rounded.`
  if (!loss.key) return what
  const where = loss.kind === 'FRACTION_CUT' ? 'in those fractional seconds' : 'past that scale'
  return `${what} It is in the key: two source rows that differ only ${where} become one row at the destination, and one of them is lost.`
}

export function dataLossKey(loss: DataLoss): string {
  return `${loss.column}\u0000${loss.kind}`
}
