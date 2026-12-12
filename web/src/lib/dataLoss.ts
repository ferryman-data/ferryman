import type { DataLoss } from '../api/client'

// What a column loses at the destination (#264), in a few words: the server says which column,
// what kind of loss and the two types; the words are the SPA's.
export function dataLossShort(loss: DataLoss): string {
  if (loss.kind === 'FRACTION_CUT') {
    const digits = /\((\d+)\)/.exec(loss.to)?.[1] ?? '6'
    return `seconds past ${digits} digits cut`
  }
  const scale = /\(\d+,\s*(\d+)\)/.exec(loss.to)?.[1]
  return scale ? `rounded past ${scale} places` : 'rounded'
}

// Said once under a list holding a key column: what a loss can do there.
export const KEY_LOSS_TEXT = 'A key column that loses data can make two source rows one at the destination.'

// Said under the losses a run stopped on: what happens next.
export const STOPPED_TEXT =
  'Runs stop before they write until this is accepted, or until the column is no longer copied. The next run after that writes.'

export function dataLossKey(loss: DataLoss): string {
  return `${loss.column}\u0000${loss.kind}`
}

export function columnsText(n: number): string {
  return `${n.toLocaleString('en-US')} ${n === 1 ? 'column' : 'columns'}`
}

// One loss as an acceptance covers it: the column, the kind, both types and whether it is in the
// key, as the engine's data_loss.py tells two apart.
const identity = (loss: DataLoss) => JSON.stringify([loss.column, loss.kind, loss.from, loss.to, loss.key])

// The losses nobody has accepted yet, in the order given.
export function unaccepted(losses: DataLoss[], accepted: DataLoss[]): DataLoss[] {
  const known = new Set(accepted.map(identity))
  return losses.filter((loss) => !known.has(identity(loss)))
}
